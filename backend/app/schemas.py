from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict

class ProductImageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    image_path: str
    alt_text: str
    is_primary: bool

class ProductColourMediaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    colour: str
    media_type: str
    media_path: str
    sort_order: int
    is_primary: bool

class ProductColourOptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    colour: str
    stock_quantity: int
    is_available: bool
    additional_price: Decimal

class ProductVariantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    variant_type: str
    variant_value: str
    sku: str | None
    stock_quantity: int
    additional_price: Decimal

class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    sku: str
    slug: str
    name: str
    category: str
    description: str
    price: Decimal
    delivery_fee: Decimal = Decimal("0.00")
    gst_percentage: Decimal | None = None
    sale_price: Decimal | None
    retail_price: Decimal | None = None
    wholesale_price: Decimal | None = None
    retail_min_order_qty: int = 1
    wholesale_min_order_qty: int = 1
    bulk_min_quantity: int = 0
    bulk_discount_type: str | None = None
    bulk_discount_value: Decimal | None = None
    stock_quantity: int
    is_new_arrival: bool = False
    stock_status: str = "out_of_stock"
    images: list[ProductImageOut] = []
    variants: list[ProductVariantOut] = []
    colour_media: list[ProductColourMediaOut] = []
    colour_options: list[ProductColourOptionOut] = []
    campaign_base_price: Decimal | None = None
    campaign_price: Decimal | None = None
    discount_amount: Decimal = Decimal("0.00")
    campaign_id: int | None = None
    campaign_name: str | None = None
    campaign_discount_type: str | None = None
    campaign_discount_value: Decimal | None = None

class TryOnJobOut(BaseModel):
    id: int
    product_id: int
    status: str
    created_at: datetime

