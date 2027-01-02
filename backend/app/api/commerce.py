from datetime import datetime
import logging
from email import policy
from email.parser import BytesParser
from decimal import Decimal
from typing import Literal
import secrets
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..db import get_db
from ..config import settings
from ..models import Product, ProductVariant, ProductColourOption, ProductColourMedia
from ..models_platform import (
    Cart, CartItem, Customer, CustomerAddress, CustomerActivity,
    Coupon, CouponRedemption, Order, OrderItem, Payment, User, WishlistItem, InventoryReservation, Shipment, ShipmentEvent, OutboundEmail, SiteSetting,
)
from ..security import get_current_user
from ..services.pricing import quote_product_prices
from ..services.email import send_order_email, decrypt_message

router = APIRouter(tags=["customer-commerce"])
logger = logging.getLogger(__name__)
CENT = Decimal("0.01")


def _gst_amount(taxable_amount: Decimal, gst_percentage: Decimal | None) -> Decimal:
    """Calculate per-line GST on the discounted product amount; blank rates add no tax."""
    rate = Decimal(str(gst_percentage)) if gst_percentage is not None else Decimal("0.00")
    if rate <= 0 or taxable_amount <= 0:
        return Decimal("0.00")
    return (taxable_amount * rate / Decimal("100")).quantize(CENT)



def _variant_adjusted_quote(product: Product, quote, extra: Decimal):
    """Apply percentage discounts to the full selected price, including variant extra."""
    original = (quote.base_price + extra).quantize(CENT)
    bulk = Decimal("0.00")
    if quote.bulk_discount_amount > 0:
        value = Decimal(str(product.bulk_discount_value or 0))
        bulk = ((original * value / Decimal("100")) if product.bulk_discount_type == "percentage" else value).quantize(CENT)
        bulk = min(max(bulk, Decimal("0.00")), original)
    campaign = Decimal("0.00")
    if quote.campaign_discount_type == "percentage" and quote.campaign_discount_value is not None:
        campaign = (original * quote.campaign_discount_value / Decimal("100")).quantize(CENT)
    elif quote.campaign_discount_type == "fixed" and quote.campaign_discount_value is not None:
        campaign = quote.campaign_discount_value.quantize(CENT)
    if quote.campaign_max_discount_amount is not None:
        campaign = min(campaign, quote.campaign_max_discount_amount)
    campaign = min(max(campaign, Decimal("0.00")), max(Decimal("0.00"), original - bulk))
    return original, campaign, bulk, (original - bulk - campaign).quantize(CENT)


def _delivery_fee_per_product(db: Session) -> Decimal:
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "delivery_fee_per_product"))
    try:
        fee = Decimal(str(setting.value if setting and setting.value is not None else "0"))
    except Exception:
        fee = Decimal("0.00")
    return max(Decimal("0.00"), fee).quantize(CENT)


def _require_razorpay_checkout_ready() -> None:
    # Do not reserve stock unless the complete payment + capture-webhook path is configured.
    if not settings.razorpay_enabled:
        raise HTTPException(status_code=503, detail="Online payments are not enabled.")
    if not settings.razorpay_key_id or not settings.razorpay_key_secret or not settings.razorpay_webhook_secret:
        raise HTTPException(status_code=503, detail="Online payments are not fully configured.")


def _customer(db: Session, user: User) -> Customer:
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer profile not found")
    return customer


def _cart(db: Session, customer: Customer) -> Cart:
    cart = db.scalar(select(Cart).where(Cart.customer_id == customer.id))
    if cart is None:
        cart = Cart(customer_id=customer.id)
        db.add(cart)
        db.flush()
    return cart


class AddressIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    phone: str = Field(min_length=7, max_length=30)
    address_line1: str = Field(min_length=3, max_length=250)
    address_line2: str = Field(default="", max_length=250)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    postal_code: str = Field(min_length=4, max_length=20)
    country: str = Field(default="India", max_length=80)
    is_default: bool = False


class CartItemIn(BaseModel):
    product_id: int
    variant_id: int | None = None
    selected_colour: str = Field(default="", max_length=100)
    selected_variant_label: str = Field(default="", max_length=180)
    quantity: int = Field(default=1, ge=1, le=100000)
    pricing_mode: Literal["retail", "wholesale"] = "retail"


class QuantityIn(BaseModel):
    quantity: int = Field(ge=1, le=100000)


class CheckoutIn(BaseModel):
    address_id: int | None = None
    shipping_address: AddressIn | None = None
    customer_notes: str = Field(default="", max_length=1000)
    coupon_code: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def require_one_address_source(self):
        if (self.address_id is None) == (self.shipping_address is None):
            raise ValueError("Provide either a saved address_id or a new shipping_address.")
        return self


def _coupon_quote(db: Session, customer_id: int, code: str | None, subtotal: Decimal, eligible_total: Decimal, lock: bool = True):
    if not code or not code.strip():
        return None, Decimal("0.00")
    statement = select(Coupon).where(Coupon.code == code.strip().upper())
    if lock:
        statement = statement.with_for_update()
    coupon = db.scalar(statement)
    now = datetime.utcnow()
    if coupon is None or not coupon.is_active:
        raise HTTPException(status_code=422, detail="This coupon code is invalid or inactive.")
    if now < coupon.starts_at or now > coupon.ends_at:
        raise HTTPException(status_code=422, detail="This coupon is not currently valid.")
    if subtotal < coupon.minimum_order_amount:
        raise HTTPException(status_code=422, detail=f"Minimum order value for this coupon is ₹{coupon.minimum_order_amount}.")
    if coupon.usage_limit is not None and coupon.used_count >= coupon.usage_limit:
        raise HTTPException(status_code=409, detail="This coupon has reached its usage limit.")
    customer_uses = db.scalar(select(func.count(CouponRedemption.id)).where(
        CouponRedemption.coupon_id == coupon.id, CouponRedemption.customer_id == customer_id
    )) or 0
    if customer_uses >= coupon.per_customer_limit:
        raise HTTPException(status_code=409, detail="You have already used this coupon the maximum number of times.")
    if coupon.discount_type == "percentage":
        discount = (eligible_total * coupon.discount_value / Decimal("100")).quantize(Decimal("0.01"))
    else:
        discount = coupon.discount_value
    if coupon.max_discount_amount is not None:
        discount = min(discount, coupon.max_discount_amount)
    discount = min(discount, eligible_total).quantize(Decimal("0.01"))
    if discount <= 0:
        raise HTTPException(status_code=422, detail="This coupon does not apply to the current cart.")
    return coupon, discount


def _address_dict(address: CustomerAddress) -> dict:
    return {
        "id": address.id, "full_name": address.full_name, "phone": address.phone,
        "address_line1": address.address_line1, "address_line2": address.address_line2,
        "city": address.city, "state": address.state, "postal_code": address.postal_code,
        "country": address.country, "is_default": address.is_default,
    }




class AccountProfileIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    phone: str = Field(default="", max_length=30)


@router.get("/api/v1/account/profile")
def get_account_profile(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    return {"id": user.id, "full_name": customer.full_name or user.full_name,
            "email": user.email, "phone": customer.phone or ""}


@router.put("/api/v1/account/profile")
def update_account_profile(payload: AccountProfileIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    name = payload.full_name.strip()
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Enter your full name.")
    user.full_name = name
    customer.full_name = name
    customer.phone = payload.phone.strip()
    db.add(CustomerActivity(customer_id=customer.id, activity_type="profile_updated",
                            details={"fields": ["full_name", "phone"]}))
    db.commit()
    return {"id": user.id, "full_name": name, "email": user.email, "phone": customer.phone or ""}

@router.get("/api/v1/account/addresses")
def list_addresses(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    rows = db.scalars(select(CustomerAddress).where(
        CustomerAddress.customer_id == customer.id
    ).order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc())).all()
    return [_address_dict(row) for row in rows]


@router.post("/api/v1/account/addresses", status_code=201)
def add_address(payload: AddressIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    if payload.is_default:
        db.query(CustomerAddress).filter(CustomerAddress.customer_id == customer.id).update({"is_default": False})
    address = CustomerAddress(customer_id=customer.id, **payload.model_dump())
    db.add(address)
    db.commit()
    db.refresh(address)
    return _address_dict(address)


@router.put("/api/v1/account/addresses/{address_id}")
def update_address(address_id: int, payload: AddressIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    address = db.scalar(select(CustomerAddress).where(
        CustomerAddress.id == address_id, CustomerAddress.customer_id == customer.id
    ))
    if address is None:
        raise HTTPException(status_code=404, detail="Address not found")
    if payload.is_default:
        db.query(CustomerAddress).filter(CustomerAddress.customer_id == customer.id).update({"is_default": False})
    for key, value in payload.model_dump().items():
        setattr(address, key, value)
    db.commit()
    db.refresh(address)
    return _address_dict(address)


@router.delete("/api/v1/account/addresses/{address_id}", status_code=204)
def delete_address(address_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    address = db.scalar(select(CustomerAddress).where(
        CustomerAddress.id == address_id, CustomerAddress.customer_id == customer.id
    ))
    if address is None:
        raise HTTPException(status_code=404, detail="Address not found")
    db.delete(address)
    db.commit()
    return None


@router.get("/api/v1/cart")
def get_cart(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    cart = _cart(db, customer)
    db.commit()
    rows = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
    products = [db.get(Product, row.product_id) for row in rows]
    # A product may have been unpublished or deleted after it was added to a
    # customer's cart. Do not block the entire cart: remove only stale lines,
    # record the cleanup, and continue pricing the remaining valid products.
    valid_rows = []
    valid_products = []
    for row, product in zip(rows, products):
        if product is None or not product.is_active:
            db.add(CustomerActivity(
                customer_id=customer.id,
                activity_type="cart_removed",
                reference_type="product",
                reference_id=row.product_id,
                details={"reason": "product_unavailable", "cart_item_id": row.id},
            ))
            db.delete(row)
            continue
        valid_rows.append(row)
        valid_products.append(product)
    if len(valid_rows) != len(rows):
        db.commit()
    rows = valid_rows
    products = valid_products
    if not rows:
        return {"items": [], "subtotal": Decimal("0.00"), "discount_total": Decimal("0.00"),
                "tax_total": Decimal("0.00"), "shipping_fee": Decimal("0.00"),
                "grand_total": Decimal("0.00")}
    quotes = quote_product_prices(db, products, quantities={row.product_id: row.quantity for row in rows}, pricing_modes={row.product_id: row.pricing_mode for row in rows})
    items = []
    subtotal = Decimal("0.00")
    discounts = Decimal("0.00")
    total = Decimal("0.00")
    tax_total = Decimal("0.00")
    for row, product in zip(rows, products):
        variant = db.get(ProductVariant, row.variant_id) if row.variant_id else None
        if row.variant_id and (variant is None or variant.product_id != product.id):
            raise HTTPException(status_code=409, detail="A selected product variant is no longer available.")
        colour_option = db.scalar(select(ProductColourOption).where(
            ProductColourOption.product_id == product.id,
            func.lower(ProductColourOption.colour) == row.selected_colour.strip().lower(),
        )) if row.selected_colour else None
        if row.selected_colour and (colour_option is None or not colour_option.is_available):
            raise HTTPException(status_code=409, detail="The selected colour is no longer available.")
        variant_extra = Decimal(str(variant.additional_price)) if variant else Decimal("0.00")
        colour_extra = Decimal(str(colour_option.additional_price)) if colour_option else Decimal("0.00")
        extra = variant_extra + colour_extra
        colour_image = None
        if row.selected_colour:
            media = db.scalars(select(ProductColourMedia).where(
                ProductColourMedia.product_id == product.id,
                func.lower(ProductColourMedia.colour) == row.selected_colour.strip().lower(),
                ProductColourMedia.media_type == "image",
            ).order_by(ProductColourMedia.is_primary.desc(), ProductColourMedia.sort_order.asc(), ProductColourMedia.id.asc())).first()
            colour_image = media.media_path if media else None
        quote = quotes[product.id]
        base_unit, campaign_discount, bulk_discount, final_unit = _variant_adjusted_quote(product, quote, extra)
        line_base = base_unit * row.quantity
        line_discount = (campaign_discount + bulk_discount) * row.quantity
        line_total = final_unit * row.quantity
        gst_percentage = Decimal(str(product.gst_percentage)) if product.gst_percentage is not None else Decimal("0.00")
        gst_amount = _gst_amount(line_total, gst_percentage)
        tax_total += gst_amount
        subtotal += line_base
        discounts += (campaign_discount + bulk_discount) * row.quantity
        total += line_total
        items.append({
            "id": row.id, "product_id": product.id, "name": product.name,
            "sku": product.sku, "image": next((i.image_path for i in product.images if i.is_primary), None) if hasattr(product, "images") else None,
            "variant_id": variant.id if variant else None,
            "variant": f"{variant.variant_type}: {variant.variant_value}" if variant else None,
            "selected_colour": row.selected_colour or "",
            "selected_variant_label": row.selected_variant_label or (f"{variant.variant_type}: {variant.variant_value}" if variant else ""),
            "selected_variant_image": (getattr(variant, "image_path", None) or getattr(variant, "image_url", None)) if variant else None,
            "selected_colour_extra_price": colour_extra,
            "selected_colour_image": colour_image,
            "quantity": row.quantity, "pricing_mode": row.pricing_mode, "unit_price": base_unit,
            "delivery_fee": Decimal(str(product.delivery_fee or 0)).quantize(CENT),
            "base_product_price": quote.base_price, "variant_extra_price": variant_extra, "selected_colour_extra_price": colour_extra,
            "campaign_discount": campaign_discount, "bulk_discount_amount": bulk_discount,
            "final_unit_price": final_unit,
            "line_total": line_total, "gst_percentage": product.gst_percentage, "gst_amount": gst_amount,
            "campaign_name": quote.campaign_name,
        })
    delivery_fee = sum((Decimal(str(item["delivery_fee"])) * int(item["quantity"]) for item in items), Decimal("0.00")).quantize(CENT)
    return {"items": items, "subtotal": subtotal, "discount_total": discounts, "tax_total": tax_total,
            "shipping_fee": delivery_fee, "grand_total": (total + tax_total + delivery_fee).quantize(CENT)}


@router.post("/api/v1/cart/items", status_code=201)
def add_cart_item(payload: CartItemIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    product = db.get(Product, payload.product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=404, detail="Product not found or unavailable")
    variant = db.get(ProductVariant, payload.variant_id) if payload.variant_id else None
    if payload.variant_id and (variant is None or variant.product_id != product.id):
        raise HTTPException(status_code=422, detail="Selected variant does not belong to this product.")
    selected_colour = payload.selected_colour.strip()
    if variant:
        variant_type = str(variant.variant_type or "").strip()
        variant_value = str(variant.variant_value or "").strip()
        if selected_colour and variant_type.lower() == selected_colour.lower():
            selected_variant_label = f"Size: {variant_value}"
        elif variant_type.lower() in {"colour", "color"}:
            selected_variant_label = "" if selected_colour else f"Colour: {variant_value}"
        else:
            selected_variant_label = f"{variant_type or 'Size'}: {variant_value}"
    else:
        selected_variant_label = payload.selected_variant_label.strip()
    colour_option = db.scalar(select(ProductColourOption).where(
        ProductColourOption.product_id == product.id,
        func.lower(ProductColourOption.colour) == selected_colour.lower(),
    )) if selected_colour else None
    if selected_colour and (colour_option is None or not colour_option.is_available or colour_option.stock_quantity <= 0):
        raise HTTPException(status_code=409, detail="The selected colour is unavailable or out of stock.")
    available = variant.stock_quantity if variant else product.stock_quantity
    if colour_option:
        available = min(available, colour_option.stock_quantity)
    minimum = product.wholesale_min_order_qty if payload.pricing_mode == "wholesale" else product.retail_min_order_qty
    if payload.quantity < minimum:
        raise HTTPException(status_code=422, detail=f"Minimum {payload.pricing_mode} order quantity for this product is {minimum}.")
    if available < payload.quantity:
        raise HTTPException(status_code=409, detail="Requested quantity is not available in stock.")
    cart = _cart(db, customer)
    stmt = select(CartItem).where(
        CartItem.cart_id == cart.id,
        CartItem.product_id == product.id,
        CartItem.selected_colour == selected_colour,
    )
    stmt = stmt.where(CartItem.variant_id == variant.id) if variant else stmt.where(CartItem.variant_id.is_(None))
    item = db.scalar(stmt)
    if item:
        if selected_variant_label:
            item.selected_variant_label = selected_variant_label
        if item.pricing_mode != payload.pricing_mode:
            raise HTTPException(status_code=409, detail="Remove this cart line and add it again to change between retail and wholesale pricing.")
        if available < item.quantity + payload.quantity:
            raise HTTPException(status_code=409, detail="Requested quantity exceeds available stock.")
        item.quantity += payload.quantity
    else:
        item = CartItem(cart_id=cart.id, product_id=product.id, variant_id=variant.id if variant else None, selected_colour=selected_colour, selected_variant_label=selected_variant_label, quantity=payload.quantity, pricing_mode=payload.pricing_mode)
        db.add(item)
    db.add(CustomerActivity(customer_id=customer.id, activity_type="cart_added", reference_type="product", reference_id=product.id, details={"product_name": product.name, "quantity": payload.quantity}))
    db.commit()
    return {"id": item.id, "quantity": item.quantity}


@router.patch("/api/v1/cart/items/{item_id}")
def update_cart_item(item_id: int, payload: QuantityIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    cart = _cart(db, customer)
    item = db.scalar(select(CartItem).where(CartItem.id == item_id, CartItem.cart_id == cart.id))
    if item is None:
        raise HTTPException(status_code=404, detail="Cart item not found")
    variant = db.get(ProductVariant, item.variant_id) if item.variant_id else None
    product = db.get(Product, item.product_id)
    if product is None or (item.variant_id and variant is None):
        raise HTTPException(status_code=409, detail="This cart item is no longer available.")
    stock = variant.stock_quantity if variant else product.stock_quantity
    minimum = product.wholesale_min_order_qty if item.pricing_mode == "wholesale" else product.retail_min_order_qty
    if payload.quantity < minimum:
        raise HTTPException(status_code=422, detail=f"Minimum {item.pricing_mode} order quantity for this product is {minimum}.")
    if payload.quantity > stock:
        raise HTTPException(status_code=409, detail="Requested quantity exceeds available stock.")
    item.quantity = payload.quantity
    db.add(CustomerActivity(customer_id=customer.id, activity_type="cart_updated", reference_type="product", reference_id=product.id, details={"product_name": product.name, "quantity": payload.quantity}))
    db.commit()
    return {"id": item.id, "quantity": item.quantity}


@router.delete("/api/v1/cart/items/{item_id}", status_code=204)
def remove_cart_item(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    cart = _cart(db, customer)
    item = db.scalar(select(CartItem).where(CartItem.id == item_id, CartItem.cart_id == cart.id))
    if item is None:
        raise HTTPException(status_code=404, detail="Cart item not found")
    product = db.get(Product, item.product_id)
    db.add(CustomerActivity(customer_id=customer.id, activity_type="cart_removed", reference_type="product", reference_id=item.product_id, details={"product_name": product.name if product else "", "quantity": item.quantity}))
    db.delete(item)
    db.commit()
    return None


@router.post("/api/v1/coupons/validate")
def validate_coupon(payload: dict, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    cart = _cart(db, customer)
    rows = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
    if not rows:
        raise HTTPException(status_code=422, detail="Your cart is empty.")
    products = [db.get(Product, row.product_id) for row in rows]
    if any(product is None or not product.is_active for product in products):
        raise HTTPException(status_code=409, detail="Your cart contains an unavailable product.")
    quotes = quote_product_prices(db, products, quantities={row.product_id: row.quantity for row in rows}, pricing_modes={row.product_id: row.pricing_mode for row in rows})
    subtotal = Decimal("0.00")
    eligible_total = Decimal("0.00")
    tax_total = Decimal("0.00")
    for row, product in zip(rows, products):
        variant = db.get(ProductVariant, row.variant_id) if row.variant_id else None
        if row.variant_id and (variant is None or variant.product_id != product.id):
            raise HTTPException(status_code=409, detail="A selected product variant is no longer available.")
        extra = Decimal(str(variant.additional_price)) if variant else Decimal("0.00")
        quote = quotes[product.id]
        original_unit, campaign_discount, bulk_discount, final_unit = _variant_adjusted_quote(product, quote, extra)
        subtotal += original_unit * row.quantity
        eligible_line = final_unit * row.quantity
        eligible_total += eligible_line
        gst_percentage = Decimal(str(product.gst_percentage)) if product.gst_percentage is not None else Decimal("0.00")
        tax_total += _gst_amount(eligible_line, gst_percentage)
    coupon, discount = _coupon_quote(db, customer.id, str(payload.get("code") or ""), subtotal, eligible_total, lock=False)
    shipping = sum((Decimal(str(product.delivery_fee or 0)) * row.quantity for row, product in zip(rows, products)), Decimal("0.00")).quantize(CENT)
    return {"code": coupon.code, "description": coupon.description, "discount_amount": discount,
            "shipping_fee": shipping,
            "tax_total": tax_total, "grand_total": (eligible_total - discount + tax_total + shipping).quantize(CENT)}


@router.post("/api/v1/checkout/cod", status_code=201)
def checkout_cod(payload: CheckoutIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    if payload.shipping_address is not None:
        # Checkout-only address: snapshot it on the order without adding it to the address book.
        address_snapshot = payload.shipping_address.model_dump(exclude={"is_default"})
    else:
        address = db.scalar(select(CustomerAddress).where(
            CustomerAddress.id == payload.address_id, CustomerAddress.customer_id == customer.id
        ))
        if address is None:
            raise HTTPException(status_code=404, detail="Shipping address not found")
        address_snapshot = _address_dict(address)
    cart = _cart(db, customer)
    cart = db.scalar(select(Cart).where(Cart.id == cart.id).with_for_update()) or cart
    rows = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).with_for_update()).all()
    if not rows:
        raise HTTPException(status_code=422, detail="Your cart is empty.")
    products = [db.scalar(select(Product).where(Product.id == row.product_id).with_for_update()) for row in rows]
    if any(product is None or not product.is_active for product in products):
        raise HTTPException(status_code=409, detail="One or more cart products are unavailable.")
    quotes = quote_product_prices(db, products, quantities={row.product_id: row.quantity for row in rows}, pricing_modes={row.product_id: row.pricing_mode for row in rows})
    order_items = []
    subtotal = Decimal("0.00")
    discount_total = Decimal("0.00")
    grand_total = Decimal("0.00")
    tax_total = Decimal("0.00")
    for row, product in zip(rows, products):
        variant = db.scalar(select(ProductVariant).where(ProductVariant.id == row.variant_id).with_for_update()) if row.variant_id else None
        if row.variant_id and (variant is None or variant.product_id != product.id):
            raise HTTPException(status_code=409, detail="A selected variant is no longer available.")
        available = variant.stock_quantity if variant else product.stock_quantity
        minimum = product.wholesale_min_order_qty if row.pricing_mode == "wholesale" else product.retail_min_order_qty
        if row.quantity < minimum:
            raise HTTPException(status_code=422, detail=f"Minimum {row.pricing_mode} order quantity for {product.name} is {minimum}.")
        if available < row.quantity:
            raise HTTPException(status_code=409, detail=f"Insufficient stock for {product.name}.")
        extra = Decimal(str(variant.additional_price)) if variant else Decimal("0.00")
        quote = quotes[product.id]
        unit_base, campaign_discount, bulk_discount, unit_final = _variant_adjusted_quote(product, quote, extra)
        discount = (campaign_discount + bulk_discount) * row.quantity
        line_total = unit_final * row.quantity
        gst_percentage = Decimal(str(product.gst_percentage)) if product.gst_percentage is not None else Decimal("0.00")
        gst_amount = _gst_amount(line_total, gst_percentage)
        tax_total += gst_amount
        subtotal += unit_base * row.quantity
        discount_total += discount
        grand_total += line_total + gst_amount
        order_items.append({
            "row": row, "product": product, "variant": variant, "pricing_mode": row.pricing_mode,
            "unit_base": unit_base, "discount": quote.discount_amount + quote.bulk_discount_amount,
            "bulk_discount": bulk_discount, "variant_extra_price": extra, "line_total": line_total, "gst_percentage": product.gst_percentage,
            "gst_amount": gst_amount, "campaign_id": quote.campaign_id,
        })

    coupon, coupon_discount = _coupon_quote(db, customer.id, payload.coupon_code, subtotal, grand_total - tax_total)
    grand_total = (grand_total - coupon_discount).quantize(Decimal("0.01"))
    discount_total += coupon_discount
    shipping = sum((Decimal(str(product.delivery_fee or 0)) * row.quantity for row, product in zip(rows, products)), Decimal("0.00")).quantize(CENT)
    grand_total = (grand_total + shipping).quantize(CENT)
    order = Order(
        order_number=f"VKT-{datetime.utcnow():%y%m%d}-{secrets.token_hex(3).upper()}",
        customer_id=customer.id,
        shipping_address_snapshot=address_snapshot,
        status="placed", payment_method="cod", payment_status="pending",
        subtotal=subtotal, discount_total=discount_total,
        coupon_code=coupon.code if coupon else None, coupon_discount=coupon_discount,
        shipping_fee=shipping, tax_total=tax_total, grand_total=grand_total,
        customer_notes=payload.customer_notes,
    )
    db.add(order)
    db.flush()
    if coupon and coupon_discount > 0:
        db.add(CouponRedemption(coupon_id=coupon.id, order_id=order.id, customer_id=customer.id, discount_amount=coupon_discount))
        coupon.used_count += 1
    for data in order_items:
        row, product, variant = data["row"], data["product"], data["variant"]
        selected_options = []
        if row.selected_colour:
            selected_options.append(f"Colour: {row.selected_colour.strip()}")
        if variant:
            variant_type = str(variant.variant_type or "").strip()
            variant_value = str(variant.variant_value or "").strip()
            if row.selected_colour and variant_type.lower() == row.selected_colour.strip().lower():
                selected_options.append(f"Size: {variant_value}")
            elif variant_type.lower() in {"colour", "color"}:
                if not row.selected_colour:
                    selected_options.append(f"Colour: {variant_value}")
            else:
                selected_options.append(f"{variant_type or 'Size'}: {variant_value}")
        variant_snapshot = " | ".join(selected_options)
        db.add(OrderItem(
            order_id=order.id, product_id=product.id,
            variant_id=variant.id if variant else None,
            product_name_snapshot=product.name, sku_snapshot=product.sku,
            variant_snapshot=variant_snapshot, variant_extra_price=data["variant_extra_price"], quantity=row.quantity,
            unit_price=data["unit_base"], unit_cost_snapshot=product.cost_price, campaign_id=data["campaign_id"], pricing_mode=data["pricing_mode"],
            discount_amount=data["discount"], bulk_discount_amount=data["bulk_discount"],
            gst_percentage=data["gst_percentage"], gst_amount=data["gst_amount"], line_total=data["line_total"],
        ))
        if variant:
            variant.stock_quantity -= row.quantity
        else:
            product.stock_quantity -= row.quantity
        db.delete(row)
    db.add(Payment(
        order_id=order.id, gateway="cod", amount=grand_total,
        currency="INR", status="pending", signature_verified=False,
    ))
    db.add(CustomerActivity(
        customer_id=customer.id, activity_type="order_placed",
        reference_type="order", reference_id=order.id,
        details={"order_number": order.order_number, "grand_total": str(grand_total)},
    ))
    db.commit()
    try:
        send_order_email(db, order.id, invoice=False)
    except Exception:
        logger.exception("COD order confirmation email failed for order_id=%s", order.id)
    return {"order_id": order.id, "order_number": order.order_number, "status": order.status,
            "payment_method": "cod", "payment_status": order.payment_status,
            "subtotal": subtotal, "discount_total": discount_total, "tax_total": tax_total,
            "shipping_fee": shipping, "grand_total": grand_total}


@router.post("/api/v1/checkout/razorpay", status_code=201)
def checkout_razorpay(payload: CheckoutIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_razorpay_checkout_ready()
    customer = _customer(db, user)
    if payload.shipping_address is not None:
        # Checkout-only address: snapshot it on the order without adding it to the address book.
        address_snapshot = payload.shipping_address.model_dump(exclude={"is_default"})
    else:
        address = db.scalar(select(CustomerAddress).where(
            CustomerAddress.id == payload.address_id, CustomerAddress.customer_id == customer.id
        ))
        if address is None:
            raise HTTPException(status_code=404, detail="Shipping address not found")
        address_snapshot = _address_dict(address)
    cart = _cart(db, customer)
    cart = db.scalar(select(Cart).where(Cart.id == cart.id).with_for_update()) or cart
    rows = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).with_for_update()).all()
    if not rows:
        raise HTTPException(status_code=422, detail="Your cart is empty.")
    products = [db.scalar(select(Product).where(Product.id == row.product_id).with_for_update()) for row in rows]
    if any(product is None or not product.is_active for product in products):
        raise HTTPException(status_code=409, detail="One or more cart products are unavailable.")
    quotes = quote_product_prices(db, products, quantities={row.product_id: row.quantity for row in rows}, pricing_modes={row.product_id: row.pricing_mode for row in rows})
    order_items = []
    subtotal = Decimal("0.00")
    discount_total = Decimal("0.00")
    grand_total = Decimal("0.00")
    tax_total = Decimal("0.00")
    for row, product in zip(rows, products):
        variant = db.scalar(select(ProductVariant).where(ProductVariant.id == row.variant_id).with_for_update()) if row.variant_id else None
        if row.variant_id and (variant is None or variant.product_id != product.id):
            raise HTTPException(status_code=409, detail="A selected variant is no longer available.")
        available = variant.stock_quantity if variant else product.stock_quantity
        minimum = product.wholesale_min_order_qty if row.pricing_mode == "wholesale" else product.retail_min_order_qty
        if row.quantity < minimum:
            raise HTTPException(status_code=422, detail=f"Minimum {row.pricing_mode} order quantity for {product.name} is {minimum}.")
        if available < row.quantity:
            raise HTTPException(status_code=409, detail=f"Insufficient stock for {product.name}.")
        extra = Decimal(str(variant.additional_price)) if variant else Decimal("0.00")
        quote = quotes[product.id]
        unit_base = quote.base_price + extra
        unit_final = quote.final_price + extra
        discount = (quote.discount_amount + quote.bulk_discount_amount) * row.quantity
        line_total = unit_final * row.quantity
        gst_percentage = Decimal(str(product.gst_percentage)) if product.gst_percentage is not None else Decimal("0.00")
        gst_amount = _gst_amount(line_total, gst_percentage)
        tax_total += gst_amount
        subtotal += unit_base * row.quantity
        discount_total += discount
        grand_total += line_total + gst_amount
        order_items.append({
            "row": row, "product": product, "variant": variant, "pricing_mode": row.pricing_mode,
            "unit_base": unit_base, "discount": quote.discount_amount + quote.bulk_discount_amount,
            "bulk_discount": quote.bulk_discount_amount, "line_total": line_total, "gst_percentage": product.gst_percentage,
            "gst_amount": gst_amount, "campaign_id": quote.campaign_id,
        })

    coupon, coupon_discount = _coupon_quote(db, customer.id, payload.coupon_code, subtotal, grand_total - tax_total)
    grand_total = (grand_total - coupon_discount).quantize(Decimal("0.01"))
    discount_total += coupon_discount
    shipping = sum((Decimal(str(product.delivery_fee or 0)) * row.quantity for row, product in zip(rows, products)), Decimal("0.00")).quantize(CENT)
    grand_total = (grand_total + shipping).quantize(CENT)
    order = Order(
        order_number=f"VKT-{datetime.utcnow():%y%m%d}-{secrets.token_hex(3).upper()}",
        customer_id=customer.id,
        shipping_address_snapshot=address_snapshot,
        status="pending_payment", payment_method="razorpay", payment_status="pending",
        subtotal=subtotal, discount_total=discount_total,
        coupon_code=coupon.code if coupon else None, coupon_discount=coupon_discount,
        shipping_fee=shipping, tax_total=tax_total, grand_total=grand_total,
        customer_notes=payload.customer_notes,
    )
    db.add(order)
    db.flush()
    if coupon and coupon_discount > 0:
        db.add(CouponRedemption(coupon_id=coupon.id, order_id=order.id, customer_id=customer.id, discount_amount=coupon_discount))
        coupon.used_count += 1
    for data in order_items:
        row, product, variant = data["row"], data["product"], data["variant"]
        selected_options = []
        if row.selected_colour:
            selected_options.append(f"Colour: {row.selected_colour.strip()}")
        if variant:
            variant_type = str(variant.variant_type or "").strip()
            variant_value = str(variant.variant_value or "").strip()
            if row.selected_colour and variant_type.lower() == row.selected_colour.strip().lower():
                selected_options.append(f"Size: {variant_value}")
            elif variant_type.lower() in {"colour", "color"}:
                if not row.selected_colour:
                    selected_options.append(f"Colour: {variant_value}")
            else:
                selected_options.append(f"{variant_type or 'Size'}: {variant_value}")
        variant_snapshot = " | ".join(selected_options)
        db.add(OrderItem(
            order_id=order.id, product_id=product.id,
            variant_id=variant.id if variant else None,
            product_name_snapshot=product.name, sku_snapshot=product.sku,
            variant_snapshot=variant_snapshot, quantity=row.quantity,
            unit_price=data["unit_base"], unit_cost_snapshot=product.cost_price, campaign_id=data["campaign_id"], pricing_mode=data["pricing_mode"],
            discount_amount=data["discount"], bulk_discount_amount=data["bulk_discount"],
            gst_percentage=data["gst_percentage"], gst_amount=data["gst_amount"], line_total=data["line_total"],
        ))
        if variant:
            variant.stock_quantity -= row.quantity
        else:
            product.stock_quantity -= row.quantity
        # Keep the customer's cart intact until Razorpay confirms capture.
    db.add(Payment(
        order_id=order.id, gateway="razorpay", amount=grand_total,
        currency="INR", status="pending", signature_verified=False,
    ))
    expires_at = datetime.utcnow() + __import__("datetime").timedelta(minutes=15)
    for data in order_items:
        row, product, variant = data["row"], data["product"], data["variant"]
        db.add(InventoryReservation(
            order_id=order.id, product_id=product.id,
            variant_id=variant.id if variant else None,
            quantity=row.quantity, status="reserved", expires_at=expires_at,
        ))
    db.add(CustomerActivity(
        customer_id=customer.id, activity_type="order_placed",
        reference_type="order", reference_id=order.id,
        details={"order_number": order.order_number, "grand_total": str(grand_total)},
    ))
    db.commit()
    return {"order_id": order.id, "order_number": order.order_number, "status": order.status,
            "payment_method": "razorpay", "payment_status": order.payment_status,
            "subtotal": subtotal, "discount_total": discount_total, "tax_total": tax_total,
            "shipping_fee": shipping, "grand_total": grand_total}


@router.get("/api/v1/orders")
def list_customer_orders(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    rows = db.scalars(select(Order).where(Order.customer_id == customer.id).order_by(Order.created_at.desc())).all()
    return [{
        "id": order.id, "order_number": order.order_number, "status": order.status,
        "payment_method": order.payment_method, "payment_status": order.payment_status,
        "grand_total": order.grand_total, "created_at": order.created_at,
    } for order in rows]


@router.get("/api/v1/orders/{order_id}")
def get_customer_order(order_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    order = db.scalar(select(Order).where(Order.id == order_id, Order.customer_id == customer.id))
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id))
    shipment_events = []
    if shipment is not None:
        shipment_events = db.scalars(select(ShipmentEvent).where(
            ShipmentEvent.shipment_id == shipment.id
        ).order_by(ShipmentEvent.event_time.asc(), ShipmentEvent.id.asc())).all()
    return {
        "id": order.id, "order_number": order.order_number, "status": order.status,
        "payment_method": order.payment_method, "payment_status": order.payment_status,
        "shipping_address": order.shipping_address_snapshot, "subtotal": order.subtotal,
        "discount_total": order.discount_total, "tax_total": order.tax_total, "shipping_fee": order.shipping_fee,
        "grand_total": order.grand_total, "created_at": order.created_at,
        "shipment": ({
            "courier_name": shipment.courier_name, "awb_number": shipment.awb_number,
            "tracking_url": shipment.tracking_url, "status": shipment.status,
            "shipped_at": shipment.shipped_at, "delivered_at": shipment.delivered_at,
            "events": [{
                "status": event.status, "description": event.description,
                "location": event.location, "event_time": event.event_time,
            } for event in shipment_events],
        } if shipment else None),
        "items": [{
            "product_name": item.product_name_snapshot, "sku": item.sku_snapshot,
            "variant": item.variant_snapshot, "quantity": item.quantity,
            "unit_price": item.unit_price, "discount_amount": item.discount_amount,
            "gst_percentage": item.gst_percentage, "gst_amount": item.gst_amount,
            "line_total": item.line_total,
        } for item in items],
    }


class WishlistAddIn(BaseModel):
    product_id: int


@router.get("/api/v1/wishlist")
def get_wishlist(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    rows = db.scalars(select(WishlistItem).where(
        WishlistItem.customer_id == customer.id
    ).order_by(WishlistItem.created_at.desc())).all()
    result = []
    for row in rows:
        product = db.get(Product, row.product_id)
        if product is None or not product.is_active:
            continue
        result.append({
            "product_id": product.id, "name": product.name, "slug": product.slug,
            "price": product.sale_price if product.sale_price is not None else product.price,
            "image_path": next((image.image_path for image in sorted(product.images, key=lambda image: (not image.is_primary, image.sort_order, image.id))), None),
            "created_at": row.created_at,
        })
    return result


@router.post("/api/v1/wishlist", status_code=201)
def add_wishlist_item(payload: WishlistAddIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    product = db.get(Product, payload.product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=404, detail="Product not found or unavailable")
    existing = db.scalar(select(WishlistItem).where(
        WishlistItem.customer_id == customer.id,
        WishlistItem.product_id == product.id,
    ))
    if existing is None:
        db.add(WishlistItem(customer_id=customer.id, product_id=product.id))
        db.add(CustomerActivity(
            customer_id=customer.id, activity_type="wishlist_added",
            reference_type="product", reference_id=product.id,
            details={"product_name": product.name},
        ))
        db.commit()
    return {"product_id": product.id, "saved": True}


@router.delete("/api/v1/wishlist/{product_id}", status_code=204)
def remove_wishlist_item(product_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    item = db.scalar(select(WishlistItem).where(
        WishlistItem.customer_id == customer.id,
        WishlistItem.product_id == product_id,
    ))
    if item is not None:
        db.delete(item)
        db.add(CustomerActivity(
            customer_id=customer.id, activity_type="wishlist_removed",
            reference_type="product", reference_id=product_id,
        ))
        db.commit()
    return None


class CustomerIssueIn(BaseModel):
    subject: str = Field(min_length=4, max_length=160)
    message: str = Field(min_length=10, max_length=5000)


@router.get("/api/v1/account/payments")
def list_customer_payment_history(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    rows = db.execute(
        select(Payment, Order).join(Order, Order.id == Payment.order_id)
        .where(Order.customer_id == customer.id)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .limit(100)
    ).all()
    return [{
        "id": payment.id, "order_id": order.id, "order_number": order.order_number,
        "gateway": payment.gateway, "amount": payment.amount, "currency": payment.currency,
        "status": payment.status, "payment_id": payment.gateway_payment_id,
        "created_at": payment.created_at, "order_status": order.status,
    } for payment, order in rows]


@router.get("/api/v1/account/payments/page")
def list_customer_payment_history(from_date: str | None = None, to_date: str | None = None, page: int = 1, limit: int = 10, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    if page < 1:
        raise HTTPException(status_code=422, detail="Page must be at least 1.")
    limit = min(max(limit, 1), 50)
    filters = [Order.customer_id == customer.id]
    try:
        if from_date:
            filters.append(Payment.created_at >= datetime.fromisoformat(from_date).replace(hour=0, minute=0, second=0, microsecond=0))
        if to_date:
            filters.append(Payment.created_at <= datetime.fromisoformat(to_date).replace(hour=23, minute=59, second=59, microsecond=999999))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Dates must use YYYY-MM-DD format.") from exc
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=422, detail="From date cannot be after To date.")
    query = select(Payment, Order).join(Order, Order.id == Payment.order_id).where(*filters)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(query.order_by(Payment.created_at.desc(), Payment.id.desc()).offset((page - 1) * limit).limit(limit)).all()
    return {"items": [{"id": payment.id, "order_id": order.id, "order_number": order.order_number, "gateway": payment.gateway, "amount": payment.amount, "currency": payment.currency, "status": payment.status, "payment_id": payment.gateway_payment_id, "created_at": payment.created_at, "order_status": order.status} for payment, order in rows], "page": page, "limit": limit, "total": total, "total_pages": max(1, (total + limit - 1) // limit)}


@router.get("/api/v1/account/notifications")
def list_customer_notifications(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    activities = db.scalars(
        select(CustomerActivity).where(CustomerActivity.customer_id == customer.id)
        .order_by(CustomerActivity.occurred_at.desc(), CustomerActivity.id.desc()).limit(100)
    ).all()
    messages = db.scalars(
        select(OutboundEmail).where(OutboundEmail.related_customer_id == customer.id)
        .order_by(OutboundEmail.created_at.desc(), OutboundEmail.id.desc()).limit(50)
    ).all()
    return {
        "notifications": [{
            "id": row.id, "type": row.activity_type, "details": row.details or {},
            "created_at": row.occurred_at,
        } for row in activities],
        "messages": [{
            "id": row.id, "subject": row.subject, "category": row.category,
            "status": row.status, "created_at": row.created_at,
            "sent_at": row.sent_at,
        } for row in messages if row.category not in {"otp", "password_reset"}],
    }


@router.post("/api/v1/account/issues", status_code=201)
def raise_customer_issue(payload: CustomerIssueIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    subject = payload.subject.strip()
    message = payload.message.strip()
    if len(subject) < 4 or len(message) < 10:
        raise HTTPException(status_code=422, detail="Please enter a subject and a message with at least 10 characters.")
    issue = CustomerActivity(
        customer_id=customer.id, activity_type="support_issue_raised",
        reference_type="support_ticket",
        details={"subject": subject, "message": message, "status": "received"},
    )
    db.add(issue)
    db.commit()
    db.refresh(issue)
    try:
        send_email(
            db, recipient="contact@vktsilksandsarees.in",
            subject=f"VKT Customer Support #{issue.id}: {subject}",
            text_body=(
                f"Customer support request #{issue.id}\\n"
                f"Customer: {customer.full_name}\\nEmail: {user.email}\\n"
                f"Phone: {customer.phone or 'Not provided'}\\n\\n{message}"
            ),
            category="customer_support", related_customer_id=customer.id,
            dedupe_key=f"customer-support-{issue.id}",
        )
    except Exception:
        pass
    return {"id": issue.id, "subject": subject, "status": "received", "created_at": issue.occurred_at}


@router.get("/api/v1/account/messages/{message_id}")
def read_customer_message(message_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = _customer(db, user)
    row = db.scalar(select(OutboundEmail).where(
        OutboundEmail.id == message_id,
        OutboundEmail.related_customer_id == customer.id,
    ))
    if row is None:
        raise HTTPException(status_code=404, detail="Message not found")
    try:
        parsed = BytesParser(policy=policy.default).parsebytes(decrypt_message(row))
        plain = parsed.get_body(preferencelist=("plain",))
        body = plain.get_content() if plain else "Message content is unavailable in text format."
    except Exception as exc:
        raise HTTPException(status_code=503, detail="This message could not be opened right now.") from exc
    return {"id": row.id, "subject": row.subject, "body": body, "created_at": row.created_at, "sent_at": row.sent_at}
