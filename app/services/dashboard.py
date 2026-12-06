"""Admin dashboard home: figures computed from the live database (decision D6)."""

from collections import Counter
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select

from app.core.context import Ctx
from app.models import ContactMessage, Customer, CustomerNotification, MealPlan, Order, OrderItem
from app.services.notifications import ADMIN_EVENT_LABELS
from app.utils.dates import LONDON, WEEKDAYS, iso, js_weekday

STATUS_LABELS = {
    "confirmed": "Confirmed",
    "preparing": "Preparing",
    "dispatched": "Out for Delivery",
    "ready": "Ready for Collection",
    "delivered": "Completed",
    "collected": "Completed",
    "pending_payment": "Pending Payment",
    "cancelled": "Cancelled",
    "refunded": "Refunded",
}
STATUS_ORDER = ["Confirmed", "Preparing", "Out for Delivery", "Ready for Collection", "Completed", "Pending Payment", "Cancelled", "Refunded"]
OPEN_STATUSES = ("confirmed", "preparing")


def _london_date(d) -> date:
    return d.astimezone(LONDON).date()


async def dashboard(ctx: Ctx) -> dict[str, Any]:
    s = ctx.session
    today = ctx.now.astimezone(LONDON).date()
    orders = (await s.scalars(select(Order).order_by(Order.created_at.desc(), Order.id.desc()))).all()
    paid = [o for o in orders if o.payment_status == "paid"]
    real = [o for o in orders if o.payment_status == "paid" or o.status == "pending_payment"]

    # Revenue per London day for the last 14 days (paid orders, by payment date), oldest first.
    days = [today - timedelta(days=13 - i) for i in range(14)]
    by_day: Counter[date] = Counter()
    for o in paid:
        by_day[_london_date(o.paid_at or o.created_at)] += o.total_pence
    revenue = [{"date": d.isoformat(), "pence": by_day[d]} for d in days]

    status_counts: Counter[str] = Counter(STATUS_LABELS.get(o.status, o.status.replace("_", " ").title()) for o in real)
    order_status = [{"label": label, "value": status_counts[label]} for label in STATUS_ORDER if status_counts[label]]

    customers_total = int(await s.scalar(select(func.count()).select_from(Customer)) or 0)
    customers_active = len({o.customer_id for o in paid if o.customer_id})
    plans = Counter((await s.scalars(select(MealPlan.status))).all())

    def fulfil_date(o: Order) -> str | None:
        return o.collection_date or o.chilled_date or o.frozen_dispatch_date

    week_end = (today + timedelta(days=7)).isoformat()
    upcoming = [
        o for o in paid if o.status in ("confirmed", "preparing", "dispatched", "ready") and (fulfil_date(o) or "") >= today.isoformat() and (fulfil_date(o) or "") <= week_end
    ]

    # Product demand across open orders (bundle contents counted dish by dish).
    open_ids = [o.id for o in paid if o.status in OPEN_STATUSES]
    demand: Counter[str] = Counter()
    if open_ids:
        for item in (await s.scalars(select(OrderItem).where(OrderItem.order_id.in_(open_ids)))).all():
            if item.kind == "bundle" and item.contents:
                for c in item.contents:
                    demand[c["name"]] += c["qty"] * item.quantity
            else:
                demand[item.name] += item.quantity

    chilled = ctx.config["chilledSchedule"]
    next_delivery = next((today + timedelta(days=i) for i in range(14) if js_weekday(today + timedelta(days=i)) in chilled["deliveryWeekdays"]), None)

    enquiries = (await s.scalars(select(ContactMessage).where(ContactMessage.status == "new").order_by(ContactMessage.created_at.desc()).limit(6))).all()
    pending_enquiries = int(await s.scalar(select(func.count()).select_from(ContactMessage).where(ContactMessage.status == "new")) or 0)

    week_ago = ctx.now - timedelta(days=7)
    bell = (
        await s.execute(
            select(CustomerNotification, Customer.email)
            .join(Customer, Customer.id == CustomerNotification.customer_id)
            .order_by(CustomerNotification.at.desc(), CustomerNotification.id.desc())
            .limit(4)
        )
    ).all()
    bell_total = int(await s.scalar(select(func.count()).select_from(CustomerNotification).where(CustomerNotification.at >= week_ago)) or 0)

    return {
        "today": today.isoformat(),
        "counts": {
            "totalOrders": len(real),
            "newToday": sum(1 for o in real if _london_date(o.created_at) == today),
            "pending": sum(1 for o in real if o.status in ("confirmed", "pending_payment")),
            "processing": sum(1 for o in real if o.status == "preparing"),
            "completed": sum(1 for o in real if o.status in ("delivered", "collected")),
            "revenuePence": sum(o.total_pence for o in paid),
            "customers": customers_total,
            "activeCustomers": customers_active,
            "activePlans": plans.get("active", 0),
            "pausedPlans": plans.get("paused", 0),
            "pendingEnquiries": pending_enquiries,
            "upcomingFulfilments": len(upcoming),
            "awaitingProcessing": sum(1 for o in paid if o.status == "confirmed"),
            "inPreparation": sum(1 for o in paid if o.status == "preparing"),
            "notPacked": len(open_ids),
            "paymentsVerified": len(paid),
        },
        "revenue": revenue,
        "orderStatus": order_status,
        "nextDeliveryDate": next_delivery.isoformat() if next_delivery else None,
        "deliveryDays": [WEEKDAYS[d] for d in sorted(chilled["deliveryWeekdays"])],
        "deliverySlots": len(chilled["slots"]),
        "demand": [{"name": n, "qty": q} for n, q in demand.most_common(6)],
        "enquiries": [
            {"channel": "Contact form", "ref": f"CM-{m.id}", "org": m.name, "status": "New", "receivedDate": _london_date(m.created_at).isoformat(), "slug": "customers"}
            for m in enquiries
        ],
        "recentOrders": [
            {
                "ref": o.reference,
                "customer": o.name,
                "type": "Collection" if o.fulfilment == "collection" else "Delivery",
                "fulfilmentDate": fulfil_date(o),
                "totalPence": o.total_pence,
                "payment": {"paid": "Paid", "failed": "Failed", "unpaid": "Pending"}.get(o.payment_status, o.payment_status.title()),
                "status": STATUS_LABELS.get(o.status, o.status.title()),
            }
            for o in real[:7]
        ],
        "notifications": [{"event": ADMIN_EVENT_LABELS.get(n.kind, n.kind), "to": email, "at": iso(n.at)} for n, email in bell],
        "notificationTotal": bell_total,
    }
