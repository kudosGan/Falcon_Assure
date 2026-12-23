"""Plans and Stripe Checkout (test mode only). Inactive until test keys are configured."""
import hashlib
import hmac
import json
import time

import httpx
from fastapi import APIRouter, HTTPException, Request

from ..auth import Ctx, require
from ..config import settings
from ..db import T, change, tenant

router = APIRouter(prefix="/api/billing")

PLANS = [{"key": "free", "name": "Free"}, {"key": "pro", "name": "Pro"}]


def configured() -> bool:
    # A live key is refused on purpose until billing has been reviewed.
    return settings.stripe_secret_key.startswith("sk_test_") and bool(settings.stripe_price_id)


@router.get("")
def billing(ctx: Ctx = require("settings")):
    return {"plan": ctx.org["plan"], "plans": PLANS, "checkout_available": configured()}


@router.post("/checkout")
def checkout(ctx: Ctx = require("settings", "edit")):
    if not configured():
        raise HTTPException(503, "Billing is not configured. Set Stripe test keys to enable it.")
    reply = httpx.post("https://api.stripe.com/v1/checkout/sessions", auth=(settings.stripe_secret_key, ""),
                       data={"mode": "subscription", "line_items[0][price]": settings.stripe_price_id,
                             "line_items[0][quantity]": "1", "client_reference_id": str(ctx.org_id),
                             "success_url": f"{settings.app_origin}/app/settings?checkout=done",
                             "cancel_url": f"{settings.app_origin}/app/settings"}, timeout=20)
    if reply.status_code != 200:
        raise HTTPException(502, "Stripe did not create a checkout session")
    ctx.audit("billing.checkout_started")
    return {"url": reply.json()["url"]}


def verify(payload: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    """Stripe's signature scheme: HMAC-SHA256 of "timestamp.payload"; old timestamps are replays."""
    parts = [item.split("=", 1) for item in header.split(",") if "=" in item]
    stamp = next((v for k, v in parts if k == "t"), "")
    if not secret or not stamp.isdigit() or abs(time.time() - int(stamp)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(k == "v1" and hmac.compare_digest(v, expected) for k, v in parts)


@router.post("/webhook")
async def webhook(request: Request):
    """Called by Stripe, so there is no session; the signature is the authentication."""
    payload = await request.body()
    if not verify(payload, request.headers.get("stripe-signature", ""), settings.stripe_webhook_secret):
        raise HTTPException(400, "Bad signature")
    event = json.loads(payload)
    session = event.get("data", {}).get("object", {})
    if event.get("type") == "checkout.session.completed" and session.get("payment_status") == "paid":
        org_id = int(session["client_reference_id"])
        with tenant(org_id) as conn:
            change(conn, T.organizations, org_id, plan="pro")
    return {"received": True}
