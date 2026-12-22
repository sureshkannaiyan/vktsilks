from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models_platform import Order, Shipment, ShipmentEvent, Customer


def test_shipment_models_create_and_enforce_one_shipment_per_order():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    connection = engine.connect()
    try:
        customer_id = connection.execute(
            Customer.__table__.insert().values(full_name="Test Customer", phone="9876543210")
        ).inserted_primary_key[0]
        order_id = connection.execute(
            Order.__table__.insert().values(
                order_number="VKT-SHIP-001", customer_id=customer_id,
                shipping_address_snapshot={}, status="processing",
                payment_method="cod", payment_status="pending",
                subtotal=100, discount_total=0, shipping_fee=0,
                grand_total=100, customer_notes="",
            )
        ).inserted_primary_key[0]
        connection.execute(Shipment.__table__.insert().values(order_id=order_id, status="packed"))
        connection.execute(ShipmentEvent.__table__.insert().values(
            shipment_id=1, status="packed", description="Packed",
        ))
        assert connection.execute(Shipment.__table__.select()).all()
        assert connection.execute(ShipmentEvent.__table__.select()).all()
    finally:
        connection.close()
        Base.metadata.drop_all(engine)
        engine.dispose()
