from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone
from sqlalchemy import DateTime, Enum, Float, ForeignKey, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class UserRole(str, enum.Enum):
    SUPER_ADMIN = "super_admin"
    ADMIN = "admin"
    STAFF = "staff"


class OrderStatus(str, enum.Enum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


def _uuid_str() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=_uuid_str
    )
    username: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, native_enum=False, length=32),
        nullable=False,
    )
    shopify_config_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("shopify_configs.id"), nullable=True
    )
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    shopify_config: Mapped[ShopifyConfig | None] = relationship(
        back_populates="users",
        foreign_keys=[shopify_config_id],
    )
    creator: Mapped[User | None] = relationship(
        remote_side=[id],
        foreign_keys=[created_by],
        back_populates="created_users",
    )
    created_users: Mapped[list[User]] = relationship(
        foreign_keys=[created_by],
        back_populates="creator",
    )
    shopify_configs_created: Mapped[list[ShopifyConfig]] = relationship(
        back_populates="creator_user",
        foreign_keys="[ShopifyConfig.created_by]",
    )
    orders_created: Mapped[list[Order]] = relationship(
        back_populates="creator_user",
        foreign_keys="[Order.created_by]",
    )


class ShopifyConfig(Base):
    __tablename__ = "shopify_configs"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=_uuid_str
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    store_url: Mapped[str] = mapped_column(String(512), nullable=False)
    storefront_token: Mapped[str] = mapped_column(Text, nullable=False)
    admin_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    variant_gid: Mapped[str] = mapped_column(String(255), nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )

    creator_user: Mapped[User] = relationship(
        back_populates="shopify_configs_created",
        foreign_keys=[created_by],
    )
    users: Mapped[list[User]] = relationship(
        back_populates="shopify_config",
        foreign_keys=[User.shopify_config_id],
    )
    orders: Mapped[list[Order]] = relationship(back_populates="shopify_config")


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

    shopify_config: Mapped[ShopifyConfig] = relationship(
        back_populates="orders",
        foreign_keys=[shopify_config_id],
    )
    creator_user: Mapped[User] = relationship(
        back_populates="orders_created",
        foreign_keys=[created_by],
    )
