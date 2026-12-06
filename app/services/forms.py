"""Newsletter sign-ups and contact form messages (stored; no email is sent yet, decision D10)."""

from sqlalchemy.dialects.postgresql import insert

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import ContactMessage, NewsletterSubscriber
from app.utils.coerce import EMAIL_RE, Json, text


async def submit(ctx: Ctx, kind: str, body: Json) -> dict[str, bool]:
    email = text(body.get("email"), 200).lower()
    fields: dict[str, str] = {}
    if kind == "newsletter":
        if not EMAIL_RE.match(email):
            fields["email"] = "Enter a valid email address."
        if body.get("consent") is not True:
            fields["consent"] = "Please confirm you'd like to receive our emails."
        if fields:
            raise ApiError(next(iter(fields.values())), 422, {"fields": fields})
        await ctx.session.execute(insert(NewsletterSubscriber).values(email=email).on_conflict_do_nothing(index_elements=["email"]))
        return {"subscribed": True}
    if kind == "contact":
        name = text(body.get("name"), 120)
        message = text(body.get("message"), 4000)
        if len(name) < 2:
            fields["name"] = "Enter your name."
        if not EMAIL_RE.match(email):
            fields["email"] = "Enter a valid email address."
        if len(message) < 10:
            fields["message"] = "Tell us a little more so we can help (at least 10 characters)."
        if fields:
            raise invalid_fields(fields)
        ctx.session.add(ContactMessage(name=name, email=email, topic=text(body.get("topic"), 60) or "General", message=message))
        return {"sent": True}
    raise ApiError("Not found.", 404)
