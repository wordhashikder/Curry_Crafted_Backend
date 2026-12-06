"""Demo customer data, so the account dashboard can be explored straight away (demo data only: nothing is billed)."""

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.security import hash_password
from app.models import Address, Customer, GroupOrder, GroupOrderLine, GroupOrderMember, MealPlan, Order, OrderItem, Product, Referral, RewardTransaction
from app.services import notifications
from app.services.account_features import next_friday
from app.services.settings import SiteSettings, load_store_config
from app.utils.dates import add_months, london_long_day

# Photos on the two demo meal plans (uploaded to Cloudinary with the catalogue; see app/services/image_map.py).
PLAN_IMAGES = ("/images/bundle-feast.jpg", "/images/hero-bowl.jpg")
DEMO_EMAIL = "demo@currycrafted.test"
INITIAL_UNREAD = 3  # the newest few notifications start unread


async def seed_demo(s: AsyncSession, password: str) -> int:
    if await s.scalar(select(Customer.id).where(Customer.email == DEMO_EMAIL)):
        return 0
    config = await load_store_config(s)
    now = datetime.now(UTC)
    ctx = Ctx(session=s, settings=SiteSettings(), config=config, now=now)
    day = timedelta(days=1)

    demo = Customer(
        name="Demo Customer", email=DEMO_EMAIL, phone="07700 900123", password_hash=hash_password(password), referral_code="DEMO-CURRY", marketing_email=True, marketing_sms=False
    )
    s.add(demo)
    await s.flush()

    async def tx(customer_id: int, order_id: int | None, kind: str, points: int, description: str, expires: datetime | None, at: datetime) -> None:
        row = RewardTransaction(customer_id=customer_id, order_id=order_id, kind=kind, points=points, description=description, expires_at=expires, created_at=at)
        s.add(row)
        await s.flush()
        if customer_id == demo.id and points > 0:
            await notifications.points_added(ctx, customer_id, row.id, points, description, at)

    await tx(demo.id, None, "earn", 250, "Welcome bonus", now + 365 * day, now)

    # Two saved addresses, both inside the chilled delivery area (DY / B6x postcodes).
    home = Address(customer_id=demo.id, label="Home", line1="12 Bridge Street", line2="", city="Stourbridge", postcode="DY8 1AB", is_default=True)
    s.add_all([home, Address(customer_id=demo.id, label="Work", line1="Jubilee House, 3 The Square", line2="", city="Dudley", postcode="DY1 1HP", is_default=False)])

    # Three sample orders with real catalogue dishes at their current prices.
    products = {p.slug: p for p in (await s.scalars(select(Product))).all()}
    rules = config["rewards"]
    samples = [
        ("CC-24831", "confirmed", "collection", 1, 2, "10am – 1pm", [("balti-lamb", 2), ("mushroom-pulao-rice", 1)]),
        ("CC-24817", "preparing", "delivery", 3, 1, "10am – 1pm", [("lamb-madras", 2), ("butter-chicken", 1), ("tarka-dal", 1), ("butter-naan", 1), ("jeera-basmati-rice", 1)]),
        ("CC-24798", "delivered", "delivery", 12, -10, "1pm – 4pm", [("chicken-tikka-masala", 2), ("jeera-basmati-rice", 2), ("popadoms", 1), ("mango-lassi", 1)]),
    ]
    for reference, status, fulfilment, placed_ago, slot_in, slot_text, lines in samples:
        created = now - placed_ago * day
        slot_date = now + slot_in * day
        slot_label = f"{london_long_day(slot_date)}, {slot_text}"
        chosen = [(products[slug], qty) for slug, qty in lines if slug in products]
        subtotal = sum(p.variants[0]["pricePence"] * qty for p, qty in chosen)
        collecting = fulfilment == "collection"
        chilled = config["delivery"]["chilled"]
        delivery = 0 if collecting or (chilled["freeOverPence"] is not None and subtotal >= chilled["freeOverPence"]) else chilled["chargePence"]
        points = (subtotal // 100) * rules["pointsPerPound"] * (2 if rules["doublePoints"]["active"] else 1)
        iso_day = slot_date.date().isoformat()
        order = Order(
            reference=reference,
            idempotency_key=f"demo-{reference}",
            customer_id=demo.id,
            name=demo.name,
            email=demo.email,
            phone=demo.phone,
            address_line1="" if collecting else home.line1,
            address_line2="",
            address_city="" if collecting else home.city,
            address_postcode="" if collecting else home.postcode,
            status=status,
            payment_status="paid",
            payment_mode="demo",
            subtotal_pence=subtotal,
            promo_code=None,
            discount_pence=0,
            reward_points_redeemed=0,
            reward_discount_pence=0,
            chilled_delivery_pence=delivery,
            frozen_delivery_pence=0,
            total_pence=subtotal + delivery,
            points_earned=points,
            chilled_date=None if collecting else iso_day,
            chilled_slot_id=None if collecting else "demo",
            chilled_slot_label=None if collecting else slot_label,
            fulfilment=fulfilment,
            collection_date=iso_day if collecting else None,
            collection_slot_id="demo" if collecting else None,
            collection_slot_label=slot_label if collecting else None,
            frozen_dispatch_date=None,
            frozen_estimate=None,
            created_at=created,
            paid_at=created,
        )
        s.add(order)
        await s.flush()
        for p, qty in chosen:
            v = p.variants[0]
            s.add(
                OrderItem(
                    order_id=order.id,
                    kind="product",
                    ref_id=p.id,
                    variant_id=v["id"],
                    name=p.name,
                    image=p.image,
                    range=p.range,
                    variant_label=v["label"],
                    quantity=qty,
                    unit_price_pence=v["pricePence"],
                    line_total_pence=v["pricePence"] * qty,
                    contents=None,
                )
            )
        suffix = " (double points)" if rules["doublePoints"]["active"] else ""
        await tx(demo.id, order.id, "earn", points, f"Earned on order {reference}{suffix}", add_months(created, rules["expiryMonths"]), created)
        await notifications.order_confirmed(ctx, order)
        if status == "preparing":
            await notifications.order_status_changed(ctx, order, created + timedelta(hours=12))
        if status == "delivered":
            await notifications.order_status_changed(ctx, order, created + 2 * day)

    # Two referrals: one qualified, one joined but not ordered yet.
    referral_rules = config["referral"]
    for name, email, days_ago, qualified in [("Dev Patel", "dev.patel@example.test", 6, True), ("Alice Wren", "alice.wren@example.test", 2, False)]:
        created = now - days_ago * day
        friend = Customer(
            name=name, email=email, phone="", password_hash=hash_password(secrets.token_hex(16)), referral_code=f"REF-{secrets.token_hex(3).upper()}", referred_by_id=demo.id
        )
        s.add(friend)
        await s.flush()
        qualified_at = created + day if qualified else None
        s.add(
            Referral(
                referrer_id=demo.id,
                referred_id=friend.id,
                status="qualified" if qualified else "registered",
                reward_points=referral_rules["referrerPoints"] if qualified else 0,
                created_at=created,
                qualified_at=qualified_at,
            )
        )
        if qualified_at:
            expires = add_months(qualified_at, rules["expiryMonths"])
            await tx(demo.id, None, "referral", referral_rules["referrerPoints"], "Referral reward: your friend placed a qualifying order", expires, qualified_at)
            await tx(friend.id, None, "referral", referral_rules["friendPoints"], "Welcome reward for joining through a friend", expires, qualified_at)

    # Meal plans (no billing behind them).
    nxt = next_friday(now)
    s.add_all(
        [
            MealPlan(
                customer_id=demo.id,
                name="Seven-Day Plan",
                image=PLAN_IMAGES[0],
                frequency_label="Weekly",
                interval_days=7,
                meals=7,
                price_pence=6650,
                status="active",
                since=nxt - 28 * day,
                next_box=nxt,
            ),
            MealPlan(
                customer_id=demo.id,
                name="Fortnightly Restock",
                image=PLAN_IMAGES[1],
                frequency_label="Every 2 weeks",
                interval_days=14,
                meals=6,
                price_pence=5400,
                status="paused",
                since=nxt - 14 * day,
                next_box=nxt + 84 * day,
            ),
        ]
    )

    # Group orders: one open group and two completed ones that can be repeated.
    groups = [
        ("Khanas club", "CC-XOZU-LH2M", "open", 2, 5, [("Imran", 2), ("Sumon", 0)], [("onion-bhajis", 1), ("lamb-madras", 1)]),
        ("Friday curry club", "CC-FRCC-7Q4K", "completed", 6, 30, [], [("butter-chicken", 6), ("lamb-bhuna", 4), ("dal-makhani", 5)]),
        ("Office lunch — Solent", "CC-OFLS-3M8P", "completed", 11, 45, [], [("chicken-tikka-masala", 6), ("chicken-madras", 5), ("saag-paneer", 4)]),
    ]
    for name, code, status, members, opened_ago, member_rows, group_lines in groups:
        g = GroupOrder(owner_id=demo.id, name=name, code=code, status=status, member_count=members, opened_at=now - opened_ago * day)
        s.add(g)
        await s.flush()
        s.add_all([GroupOrderMember(group_id=g.id, name=m, items=i) for m, i in member_rows])
        s.add_all([GroupOrderLine(group_id=g.id, product_slug=slug, qty=q) for slug, q in group_lines])

    await s.flush()
    await notifications.sync_plan_renewals(ctx, demo.id)
    # As in the original dashboard: only the newest few notifications start unread.
    from app.models import CustomerNotification

    rows = (
        await s.scalars(select(CustomerNotification).where(CustomerNotification.customer_id == demo.id).order_by(CustomerNotification.at.desc(), CustomerNotification.id.desc()))
    ).all()
    for n in rows[INITIAL_UNREAD:]:
        n.read_at = now
    return 1
