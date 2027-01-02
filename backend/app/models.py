from datetime import datetime
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base

class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    slug: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(220), index=True)
    category: Mapped[str] = mapped_column(String(100), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    price: Mapped[float] = mapped_column(Numeric(12, 2))
    delivery_fee: Mapped[float] = mapped_column(Numeric(12, 2), default=0, server_default="0")
    gst_percentage: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False, default=0, server_default="0")
    sale_price: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    retail_price: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    wholesale_price: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    retail_min_order_qty: Mapped[int] = mapped_column(Integer, default=1)
    wholesale_min_order_qty: Mapped[int] = mapped_column(Integer, default=1)
    bulk_min_quantity: Mapped[int] = mapped_column(Integer, default=0)
    bulk_discount_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    bulk_discount_value: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    cost_price: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    stock_quantity: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_new_arrival: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    images: Mapped[list["ProductImage"]] = relationship(back_populates="product", cascade="all, delete-orphan")
    variants: Mapped[list["ProductVariant"]] = relationship(back_populates="product", cascade="all, delete-orphan")
    colour_media: Mapped[list["ProductColourMedia"]] = relationship(cascade="all, delete-orphan")
    colour_options: Mapped[list["ProductColourOption"]] = relationship(cascade="all, delete-orphan")

class ProductImage(Base):
    __tablename__ = "product_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    image_path: Mapped[str] = mapped_column(String(500))
    alt_text: Mapped[str] = mapped_column(String(220), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    product: Mapped[Product] = relationship(back_populates="images")

class ProductVariant(Base):
    __tablename__ = "product_variants"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    variant_type: Mapped[str] = mapped_column(String(40))  # colour, size, length, etc.
    variant_value: Mapped[str] = mapped_column(String(100))
    sku: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    stock_quantity: Mapped[int] = mapped_column(Integer, default=0)
    additional_price: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    product: Mapped[Product] = relationship(back_populates="variants")

class TryOnJob(Base):
    __tablename__ = "tryon_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    garment_image_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    garment_name: Mapped[str | None] = mapped_column(String(180), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="queued", index=True)
    input_image_path: Mapped[str] = mapped_column(String(500))
    result_image_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    consent_recorded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ProductCategory(Base):
    __tablename__ = "product_categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ProductColourMedia(Base):
    __tablename__ = "product_colour_media"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    colour: Mapped[str] = mapped_column(String(100), index=True)
    media_type: Mapped[str] = mapped_column(String(10), default="image")
    media_path: Mapped[str] = mapped_column(String(500))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)


class ProductColourOption(Base):
    __tablename__ = "product_colour_options"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    colour: Mapped[str] = mapped_column(String(100), index=True)
    stock_quantity: Mapped[int] = mapped_column(Integer, default=0)
    is_available: Mapped[bool] = mapped_column(Boolean, default=True)
    additional_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"))
