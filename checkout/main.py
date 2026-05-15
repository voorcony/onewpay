from __future__ import annotations

import enum
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import DateTime, Enum, Float, ForeignKey, String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

logger = logging.getLogger(__name__)

DATABASE_URL = "sqlite+aiosqlite:////opt/onewpay/onewpay.db"

engine = create_async_engine(DATABASE_URL, echo=False)
async_session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")


class Base(DeclarativeBase):
    pass


class OrderStatus(str, enum.Enum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


def _uuid_str() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=_uuid_str
    )
    order_id: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False
    )
    product_name: Mapped[str] = mapped_column(String(512), nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, native_enum=False, length=32),
        nullable=False,
    )
    checkout_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    shopify_config_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("shopify_configs.id"), nullable=False
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )


app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _order_not_found_response() -> HTMLResponse:
    return HTMLResponse(
        content=(
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\"/>"
            "<title>Not found</title></head><body>"
            "<h1>Order not found</h1>"
            "<p>We could not find that checkout link.</p>"
            "</body></html>"
        ),
        status_code=status.HTTP_404_NOT_FOUND,
    )


@app.get("/")
async def root() -> RedirectResponse:
    return RedirectResponse(
        url="https://onewpay.com",
        status_code=status.HTTP_302_FOUND,
    )


@app.get("/{order_id}")
async def checkout_page(request: Request, order_id: str):
    async with async_session_maker() as session:
        result = await session.execute(
            select(Order).where(Order.order_id == order_id)
        )
        order = result.scalar_one_or_none()

    if order is None:
        return _order_not_found_response()

    client = request.client
    client_host = client.host if client else None
    logger.info(
        "checkout visit order_id=%s path=%s client_host=%s",
        order_id,
        request.url.path,
        client_host,
    )

    return templates.TemplateResponse(
        "checkout.html",
        {
            "request": request,
            "product_name": order.product_name,
            "amount": order.amount,
            "order_id": order.order_id,
            "checkout_url": order.checkout_url,
        },
    )


@app.post("/{order_id}/pay")
async def pay(order_id: str):
    async with async_session_maker() as session:
        result = await session.execute(
            select(Order).where(Order.order_id == order_id)
        )
        order = result.scalar_one_or_none()

    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )
    if not order.checkout_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Checkout URL is not available for this order",
        )

    return RedirectResponse(
        url=order.checkout_url,
        status_code=status.HTTP_302_FOUND,
    )
