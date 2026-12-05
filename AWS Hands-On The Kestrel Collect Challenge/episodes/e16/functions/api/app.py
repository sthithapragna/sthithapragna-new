"""collect-api: the Kestrel Collect API. One Lambda function answers every route.

The event is the HTTP API payload, version 2.0, which a Lambda function URL
(episode 14) and API Gateway (episode 15) both send.
"""
import base64
import json
import os
import re
import secrets
import time as clock
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key

UK = ZoneInfo("Europe/London")
FIRST_HOUR, LAST_HOUR = 8, 19   # first and last slot start, UK time
DAYS_AHEAD = 6                  # today plus the next 6 days
CLOSES_BEFORE = timedelta(hours=1)
ACTIVE = {"BOOKED", "PICKING", "READY"}
MAX_ACTIVE = 2
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

_tables = {}


def table(env_name):
    """The DynamoDB table named in an environment variable, created on first use."""
    if env_name not in _tables:
        _tables[env_name] = boto3.resource("dynamodb").Table(os.environ[env_name])
    return _tables[env_name]


def to_json(value):
    """DynamoDB numbers arrive as Decimal, which json can't write. Whole ones become int."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def respond(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body, default=to_json),
    }


def customer_id(event):
    """Who's calling: the user's ID from the token that API Gateway already checked."""
    claims = event["requestContext"].get("authorizer", {}).get("jwt", {}).get("claims", {})
    return claims.get("sub")


def json_body(event):
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def handler(event, context):
    method = event["requestContext"]["http"]["method"]
    path = event["rawPath"]
    query = event.get("queryStringParameters") or {}
    route = (method, path)

    if route == ("GET", "/api/health"):
        return respond(200, {"ok": True})
    if route == ("GET", "/api/stores"):
        return respond(200, list_stores())
    match = re.fullmatch(r"/api/stores/(\d{4})/slots", path)
    if match and method == "GET":
        return store_slots(match.group(1), query.get("date"))

    # Everything below needs a signed-in customer.
    customer = customer_id(event)
    if path.startswith("/api/bookings") and not customer:
        return respond(401, {"error": "sign in first"})
    if route == ("POST", "/api/bookings"):
        body = json_body(event)
        if body is None:
            return respond(400, {"error": "send a JSON object"})
        return create_booking(customer, body.get("store_id"), body.get("slot_start"))
    if route == ("GET", "/api/bookings"):
        return respond(200, my_bookings(customer))
    match = re.fullmatch(r"/api/bookings/([0-9A-Z]{26})", path)
    if match and method == "GET":
        return get_booking(match.group(1))
    return respond(404, {"error": "not found"})


def list_stores():
    # A Scan is right here: seven stores, and we want every one of them.
    items = table("STORES_TABLE").scan()["Items"]
    return sorted((s for s in items if not s.get("hidden")), key=lambda s: s["store_id"])


def utc_now():
    return datetime.now(timezone.utc)


def uk_today():
    return utc_now().astimezone(UK).date()


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def store_slots(store_id, day_text):
    store = table("STORES_TABLE").get_item(Key={"store_id": store_id}).get("Item")
    if not store:
        return respond(404, {"error": f"no store {store_id}"})
    try:
        day = date.fromisoformat(day_text or "")
    except ValueError:
        return respond(400, {"error": "date must be YYYY-MM-DD"})
    today = uk_today()
    if not today <= day <= today + timedelta(days=DAYS_AHEAD):
        return respond(400, {"error": f"date must be from {today} to {today + timedelta(days=DAYS_AHEAD)}"})

    # Each slot starts on the hour in UK time, stored in UTC.
    starts = [iso(datetime.combine(day, time(hour), UK)) for hour in range(FIRST_HOUR, LAST_HOUR + 1)]
    rows = table("SLOTS_TABLE").query(
        KeyConditionExpression=Key("store_id").eq(store_id) & Key("slot_start").between(starts[0], starts[-1])
    )["Items"]
    by_start = {row["slot_start"]: row for row in rows}

    # No row means nobody has booked that slot yet.
    return respond(200, [
        {
            "slot_start": start,
            "capacity": by_start.get(start, {}).get("capacity", store["capacity"]),
            "booked": by_start.get(start, {}).get("booked", 0),
        }
        for start in starts
    ])


def new_booking_id():
    """A ULID: 48 bits of milliseconds, then 80 random bits. Sorts by creation time."""
    n = (int(clock.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in reversed(range(26)))


def day_slots(day):
    return [iso(datetime.combine(day, time(hour), UK)) for hour in range(FIRST_HOUR, LAST_HOUR + 1)]


def create_booking(customer, store_id, slot_start):
    if not isinstance(store_id, str) or not isinstance(slot_start, str):
        return respond(400, {"error": "send store_id and slot_start"})
    store = table("STORES_TABLE").get_item(Key={"store_id": store_id}).get("Item")
    if not store:
        return respond(404, {"error": f"no store {store_id}"})
    try:
        start = datetime.strptime(slot_start, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return respond(400, {"error": "slot_start must look like 2026-10-24T08:00:00Z"})
    day = start.astimezone(UK).date()
    today = uk_today()
    if slot_start not in day_slots(day) or not today <= day <= today + timedelta(days=DAYS_AHEAD):
        return respond(400, {"error": "that isn't one of the slots you can book"})
    if utc_now() > start - CLOSES_BEFORE:
        return respond(409, {"error": "booking for that slot has closed"})

    mine = my_bookings(customer)
    if sum(b["status"] in ACTIVE for b in mine) >= MAX_ACTIVE:
        return respond(409, {"error": f"you already have {MAX_ACTIVE} bookings on the go"})

    slots = table("SLOTS_TABLE")
    row = slots.get_item(Key={"store_id": store_id, "slot_start": slot_start}).get("Item", {})
    capacity = row.get("capacity", store["capacity"])
    booked = row.get("booked", 0)
    if booked >= capacity:
        return respond(409, {"error": "that slot is full"})

    now = iso(utc_now())
    booking = {
        "booking_id": new_booking_id(),
        "customer_id": customer,
        "store_id": store_id,
        "slot_start": slot_start,
        "store_day": f"{store_id}#{day.isoformat()}",
        "status": "BOOKED",
        "created_at": now,
        "updated_at": now,
    }
    table("BOOKINGS_TABLE").put_item(Item=booking)
    slots.put_item(Item={"store_id": store_id, "slot_start": slot_start,
                         "capacity": capacity, "booked": booked + 1})
    return respond(201, booking)


def my_bookings(customer):
    result = table("BOOKINGS_TABLE").query(
        IndexName="by_customer", KeyConditionExpression=Key("customer_id").eq(customer))
    return result["Items"]


def get_booking(booking_id):
    item = table("BOOKINGS_TABLE").get_item(Key={"booking_id": booking_id}).get("Item")
    if not item:
        return respond(404, {"error": "no such booking"})
    return respond(200, item)
