from __future__ import annotations

import secrets
import string
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from starlette.responses import FileResponse

from .auth import (
    admin_only,
    create_access_token,
    get_async_session,
    get_current_user,
    hash_password,
    staff_only,
    super_admin_only,
    verify_password,
)
from .config import settings
from .models import Base, Order, OrderStatus, ShopifyConfig, User, UserRole
from .shopify import create_checkout, get_tier_variants, format_tier_summary


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str


class RegisterBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str
    role: str
    shopify_config_id: str | None = None


class RoleUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str


class UserUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shopify_config_id: str | None = Field(default=None)


class ShopifyConfigCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    store_url: str
    storefront_token: str
    admin_token: str
    variant_gid: str
    unit_price: float


class ShopifyConfigUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    store_url: str | None = None
    storefront_token: str | None = None
    admin_token: str | None = None
    variant_gid: str | None = None
    unit_price: float | None = None


class OrderGenerateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_name: str
    amount: float
    shopify_config_id: str | None = None


class PublicCheckoutBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str
    product_name: str
    amount: float


def _role_value(role: UserRole | str) -> str:
    return role.value if isinstance(role, UserRole) else str(role)


def _shopify_config_public(c: ShopifyConfig) -> dict[str, Any]:
    return {
        "id": c.id,
        "name": c.name,
        "store_url": c.store_url,
        "storefront_token": c.storefront_token,
        "admin_token": c.admin_token,
        "variant_gid": c.variant_gid,
        "unit_price": c.unit_price,
        "created_by": c.created_by,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


def _user_public(
    u: User,
    *,
    include_shopify: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": u.id,
        "username": u.username,
        "role": _role_value(u.role),
        "shopify_config_id": u.shopify_config_id,
        "created_by": u.created_by,
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }
    if include_shopify and u.shopify_config is not None:
        out["shopify_config"] = _shopify_config_public(u.shopify_config)
    return out


def _order_public(o: Order) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": o.id,
        "order_id": o.order_id,
        "product_name": o.product_name,
        "amount": o.amount,
        "status": o.status.value if isinstance(o.status, OrderStatus) else str(o.status),
        "checkout_url": o.checkout_url,
        "shopify_config_id": o.shopify_config_id,
        "created_by": o.created_by,
        "created_at": o.created_at.isoformat() if o.created_at else None,
    }
    if o.shopify_config is not None:
        d["shopify_config"] = _shopify_config_public(o.shopify_config)
    return d


def _parse_user_role(role: str) -> UserRole:
    try:
        return UserRole(role)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid role",
        ) from None


async def _get_shopify_config_or_404(
    session: AsyncSession,
    config_id: str,
) -> ShopifyConfig:
    cfg = await session.get(ShopifyConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shopify config not found")
    return cfg


async def _assert_admin_owns_config(
    admin: User,
    cfg: ShopifyConfig,
) -> None:
    if _role_value(admin.role) == "super_admin":
        return
    if cfg.created_by != admin.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not allowed to use this Shopify config",
        )


async def _generate_unique_order_id(session: AsyncSession) -> str:
    alphabet = string.ascii_uppercase + string.digits
    for _ in range(50):
        suffix = "".join(secrets.choice(alphabet) for _ in range(5))
        candidate = f"ORD-{suffix}"
        res = await session.execute(select(Order.id).where(Order.order_id == candidate))
        if res.scalar_one_or_none() is None:
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not allocate unique order id",
    )


async def _orders_visible_to_user(session: AsyncSession, user: User) -> list[str]:
    """Return list of user ids whose orders the current user may view."""
    rv = _role_value(user.role)
    if rv == "super_admin":
        return []
    if rv == "staff":
        return [user.id]
    if rv == "admin":
        res = await session.execute(select(User.id).where(User.created_by == user.id))
        staff_ids = [row[0] for row in res.all()]
        return [user.id, *staff_ids]
    return [user.id]


async def _user_can_view_order(session: AsyncSession, user: User, order: Order) -> bool:
    rv = _role_value(user.role)
    if rv == "super_admin":
        return True
    ids = await _orders_visible_to_user(session, user)
    return order.created_by in ids


async def _user_can_manage_shopify_config(user: User, cfg: ShopifyConfig) -> bool:
    if _role_value(user.role) == "super_admin":
        return True
    return cfg.created_by == user.id


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = create_async_engine(settings.DATABASE_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with SessionLocal() as session:
        res = await session.execute(
            select(User).where(User.username == settings.DEFAULT_ADMIN_USERNAME)
        )
        if res.scalar_one_or_none() is None:
            session.add(
                User(
                    username=settings.DEFAULT_ADMIN_USERNAME,
                    password_hash=hash_password(settings.DEFAULT_ADMIN_PASSWORD),
                    role=UserRole.SUPER_ADMIN,
                    shopify_config_id=None,
                    created_by=None,
                )
            )
            await session.commit()

        # Create public API system user if not exists (safe for multi-worker)
        res_pub = await session.execute(
            select(User).where(User.username == "__public_api__")
        )
        if res_pub.scalar_one_or_none() is None:
            try:
                session.add(User(
                    username="__public_api__",
                    password_hash=hash_password(secrets.token_hex(16)),
                    role=UserRole.STAFF,
                    shopify_config_id=settings.PUBLIC_SHOPIFY_CONFIG_ID or None,
                    created_by=None,
                ))
                await session.commit()
            except IntegrityError:
                await session.rollback()

    await engine.dispose()
    yield


app = FastAPI(title="onewpay", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.post("/api/auth/login")
async def auth_login(
    body: LoginBody,
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    res = await session.execute(select(User).where(User.username == body.username))
    user = res.scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )
    token = create_access_token({"sub": user.id})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "role": _role_value(user.role),
        },
    }


@app.post("/api/auth/register")
async def auth_register(
    body: RegisterBody,
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    new_role = _parse_user_role(body.role)
    cur_role = _role_value(current.role)

    if cur_role == "admin":
        if new_role != UserRole.STAFF:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admins may only create staff users",
            )
    elif cur_role == "super_admin":
        if new_role not in (UserRole.ADMIN, UserRole.STAFF):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Super admins may only create admin or staff users",
            )
    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    exists = await session.execute(select(User.id).where(User.username == body.username))
    if exists.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username already taken")

    shopify_id = body.shopify_config_id
    if shopify_id is not None:
        cfg = await _get_shopify_config_or_404(session, shopify_id)
        await _assert_admin_owns_config(current, cfg)

    user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        role=new_role,
        shopify_config_id=shopify_id,
        created_by=current.id,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return _user_public(user)


@app.get("/api/users/me")
async def users_me(
    current: User = Depends(staff_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    res = await session.execute(
        select(User)
        .options(selectinload(User.shopify_config))
        .where(User.id == current.id)
    )
    user = res.scalar_one()
    return _user_public(user, include_shopify=True)


@app.get("/api/users")
async def users_list(
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> list[dict[str, Any]]:
    q = select(User).options(selectinload(User.shopify_config))
    if _role_value(current.role) == "admin":
        q = q.where(User.created_by == current.id)
    res = await session.execute(q)
    users = res.scalars().unique().all()
    return [_user_public(u, include_shopify=True) for u in users]


@app.put("/api/users/{user_id}/role")
async def users_update_role(
    user_id: str,
    body: RoleUpdateBody,
    current: User = Depends(super_admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    new_role = _parse_user_role(body.role)
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user.role = new_role
    await session.commit()
    res = await session.execute(
        select(User)
        .options(selectinload(User.shopify_config))
        .where(User.id == user.id)
    )
    updated = res.scalar_one()
    return _user_public(updated, include_shopify=True)


@app.put("/api/users/{user_id}")
async def users_update(
    user_id: str,
    body: UserUpdateBody,
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    cur_role = _role_value(current.role)
    if cur_role == "admin":
        if user.created_by != current.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed")
    elif cur_role != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    data = body.model_dump(exclude_unset=True)
    if "shopify_config_id" in data:
        sid = data["shopify_config_id"]
        if sid is not None:
            cfg = await _get_shopify_config_or_404(session, sid)
            await _assert_admin_owns_config(current, cfg)
        user.shopify_config_id = sid

    await session.commit()
    await session.refresh(user, attribute_names=["shopify_config"])
    res = await session.execute(
        select(User)
        .options(selectinload(User.shopify_config))
        .where(User.id == user.id)
    )
    updated = res.scalar_one()
    return _user_public(updated, include_shopify=True)


@app.delete("/api/users/{user_id}", status_code=status.HTTP_200_OK)
async def users_delete(
    user_id: str,
    current: User = Depends(super_admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    await session.delete(user)
    await session.commit()
    return {"ok": True}


@app.get("/api/shopify/configs")
async def shopify_configs_list(
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> list[dict[str, Any]]:
    q = select(ShopifyConfig)
    if _role_value(current.role) == "admin":
        q = q.where(ShopifyConfig.created_by == current.id)
    res = await session.execute(q)
    return [_shopify_config_public(c) for c in res.scalars().all()]


@app.post("/api/shopify/configs")
async def shopify_configs_create(
    body: ShopifyConfigCreateBody,
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    cfg = ShopifyConfig(
        name=body.name,
        store_url=body.store_url,
        storefront_token=body.storefront_token,
        admin_token=body.admin_token,
        variant_gid=body.variant_gid,
        unit_price=body.unit_price,
        created_by=current.id,
    )
    session.add(cfg)
    await session.commit()
    await session.refresh(cfg)
    return _shopify_config_public(cfg)


@app.put("/api/shopify/configs/{config_id}")
async def shopify_configs_update(
    config_id: str,
    body: ShopifyConfigUpdateBody,
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    cfg = await session.get(ShopifyConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shopify config not found")
    if not await _user_can_manage_shopify_config(current, cfg):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owner may edit this config")

    data = body.model_dump(exclude_unset=True)
    for field in (
        "name",
        "store_url",
        "storefront_token",
        "admin_token",
        "variant_gid",
        "unit_price",
    ):
        if field in data:
            setattr(cfg, field, data[field])

    await session.commit()
    await session.refresh(cfg)
    return _shopify_config_public(cfg)


@app.delete("/api/shopify/configs/{config_id}", status_code=status.HTTP_200_OK)
async def shopify_configs_delete(
    config_id: str,
    current: User = Depends(admin_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    cfg = await session.get(ShopifyConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shopify config not found")
    if not await _user_can_manage_shopify_config(current, cfg):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only owner may delete this config")
    await session.delete(cfg)
    await session.commit()
    return {"ok": True}


@app.post("/api/orders/generate")
async def orders_generate(
    body: OrderGenerateBody,
    current: User = Depends(staff_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    cfg_id = body.shopify_config_id or current.shopify_config_id
    if cfg_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="shopify_config_id is required when user has no assigned config",
        )

    cfg = await _get_shopify_config_or_404(session, cfg_id)
    if _role_value(current.role) == "staff":
        if current.shopify_config_id is not None and body.shopify_config_id is not None:
            if body.shopify_config_id != current.shopify_config_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff may only use their assigned Shopify config",
                )
        if current.shopify_config_id is None and body.shopify_config_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="shopify_config_id is required",
            )

    order_id = await _generate_unique_order_id(session)
    
    try:
        tiers = await get_tier_variants(cfg.variant_gid)
        checkout_url = await create_checkout(
            cfg.variant_gid,
            body.amount,
            note=body.product_name,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Shopify checkout error: {e!s}",
        ) from e

    order = Order(
        order_id=order_id,
        product_name=body.product_name,
        amount=body.amount,
        status=OrderStatus.PENDING,
        checkout_url=checkout_url,
        shopify_config_id=cfg.id,
        created_by=current.id,
    )
    session.add(order)
    await session.commit()
    await session.refresh(order)
    res = await session.execute(
        select(Order)
        .options(selectinload(Order.shopify_config))
        .where(Order.id == order.id)
    )
    full = res.scalar_one()
    return _order_public(full)


@app.get("/api/orders")
async def orders_list(
    current: User = Depends(staff_only),
    session: AsyncSession = Depends(get_async_session),
) -> list[dict[str, Any]]:
    q = select(Order).options(selectinload(Order.shopify_config))
    rv = _role_value(current.role)
    if rv == "super_admin":
        pass
    elif rv == "admin":
        visible = await _orders_visible_to_user(session, current)
        q = q.where(Order.created_by.in_(visible))
    else:
        q = q.where(Order.created_by == current.id)

    res = await session.execute(q)
    return [_order_public(o) for o in res.scalars().unique().all()]


@app.get("/api/orders/{order_id}")
async def orders_get(
    order_id: str,
    current: User = Depends(staff_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    res = await session.execute(
        select(Order)
        .options(selectinload(Order.shopify_config))
        .where(Order.order_id == order_id)
    )
    order = res.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if not await _user_can_view_order(session, current, order):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed")
    return _order_public(order)


@app.put("/api/orders/{order_id}/cancel")
async def orders_cancel(
    order_id: str,
    current: User = Depends(staff_only),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    res = await session.execute(
        select(Order)
        .options(selectinload(Order.shopify_config))
        .where(Order.order_id == order_id)
    )
    order = res.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    is_creator = order.created_by == current.id
    is_adminish = _role_value(current.role) in ("admin", "super_admin")
    can_cancel = is_creator or (is_adminish and await _user_can_view_order(session, current, order))
    if not can_cancel:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed to cancel this order")

    if order.status != OrderStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only pending orders can be cancelled",
        )

    order.status = OrderStatus.CANCELLED
    await session.commit()
    await session.refresh(order)
    res2 = await session.execute(
        select(Order)
        .options(selectinload(Order.shopify_config))
        .where(Order.id == order.id)
    )
    updated = res2.scalar_one()
    return _order_public(updated)


@app.post("/api/public/checkout")
async def public_checkout(
    body: PublicCheckoutBody,
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Public endpoint for third-party sites to generate checkout links via API key."""
    if not settings.SITE_API_KEY:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Public API not configured")
    if body.api_key != settings.SITE_API_KEY:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid API key")

    res = await session.execute(select(User).where(User.username == "__public_api__"))
    public_user = res.scalar_one_or_none()
    if public_user is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Public API user not found")

    cfg_id = settings.PUBLIC_SHOPIFY_CONFIG_ID or public_user.shopify_config_id
    if cfg_id is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Shopify config not configured for public API")

    cfg = await _get_shopify_config_or_404(session, cfg_id)
    order_id = await _generate_unique_order_id(session)

    try:
        checkout_url = await create_checkout(cfg.variant_gid, body.amount, note=body.product_name)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Shopify checkout error: {e!s}") from e

    order = Order(
        order_id=order_id, product_name=body.product_name, amount=body.amount,
        status=OrderStatus.PENDING, checkout_url=checkout_url,
        shopify_config_id=cfg.id, created_by=public_user.id,
    )
    session.add(order)
    await session.commit()
    await session.refresh(order)

    return {"checkout_url": checkout_url, "order_id": order_id}


@app.get("/")
async def root_index() -> FileResponse:
    index_path = Path(__file__).resolve().parent / "static" / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="index.html not found")
    return FileResponse(index_path)


static_dir = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
