"""Expire unpaid online orders and release reserved stock exactly once.

Run periodically with the application's backend virtualenv:
    python -m app.scripts.expire_inventory_reservations
"""
from datetime import datetime
from sqlalchemy import select
from app.db import SessionLocal
from app.models import Product, ProductVariant
from app.models_platform import InventoryReservation, Order, Payment


def expire_reservations(now=None, batch_size=100):
    now = now or datetime.utcnow()
    released_orders = 0
    with SessionLocal() as db:
        order_ids = db.scalars(
            select(InventoryReservation.order_id)
            .where(InventoryReservation.status == "reserved", InventoryReservation.expires_at <= now)
            .distinct().limit(batch_size)
        ).all()
        for order_id in order_ids:
            order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
            if order is None:
                continue
            payment = db.scalar(
                select(Payment).where(Payment.order_id == order_id)
                .order_by(Payment.id.desc()).with_for_update()
            )
            reservations = db.scalars(
                select(InventoryReservation).where(
                    InventoryReservation.order_id == order_id,
                    InventoryReservation.status == "reserved",
                ).with_for_update()
            ).all()
            if not reservations:
                continue
            # A captured payment wins the race; never release its inventory.
            if payment and payment.status == "captured":
                for reservation in reservations:
                    reservation.status = "committed"
                    reservation.committed_at = now
                db.commit()
                continue
            for reservation in reservations:
                if reservation.variant_id:
                    item = db.scalar(select(ProductVariant).where(
                        ProductVariant.id == reservation.variant_id
                    ).with_for_update())
                else:
                    item = db.scalar(select(Product).where(
                        Product.id == reservation.product_id
                    ).with_for_update())
                if item is not None:
                    item.stock_quantity += reservation.quantity
                reservation.status = "released"
                reservation.released_at = now
            if payment and payment.status not in {"captured", "refunded"}:
                payment.status = "expired"
            order.payment_status = "expired"
            order.status = "payment_expired"
            db.commit()
            released_orders += 1
    return released_orders


if __name__ == "__main__":
    print(f"Expired online orders: {expire_reservations()}")
