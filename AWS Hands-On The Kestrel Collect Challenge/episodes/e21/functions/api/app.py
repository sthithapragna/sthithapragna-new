"""collect-api: the Kestrel Collect API. One Lambda function answers every route.

The event is the HTTP API payload, version 2.0, which a Lambda function URL
(episode 14) and API Gateway (episode 15) both send.
"""
import base64
import json
import os
import random
import re
import secrets
import time as clock
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer

try:
    from build_info import COMMIT   # written into the package by tools/build_api.py
except ImportError:                 # running from the source folder: the tests, week_at.py
    COMMIT = "not built"

UK = ZoneInfo("Europe/London")
FIRST_HOUR, LAST_HOUR = 8, 19   # first and last slot start, UK time
DAYS_AHEAD = 6                  # today plus the next 6 days
CLOSES_BEFORE = timedelta(hours=1)
ACTIVE = {"BOOKED", "PICKING", "READY"}
NEXT_STATUS = {"BOOKED": "PICKING", "PICKING": "READY", "READY": "COLLECTED"}
MAX_ACTIVE = 2
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

_tables = {}
_client = None
_typed = TypeSerializer()


def table(env_name):
    """The DynamoDB table named in an environment variable, created on first use."""
    if env_name not in _tables:
        _tables[env_name] = boto3.resource("dynamodb").Table(os.environ[env_name])
    return _tables[env_name]


def typed(item):
    """A Python dict in DynamoDB's own format, which transactions need: {"S": "0023"}."""
    return {key: _typed.serialize(value) for key, value in item.items()}


def transact(*items):
    """Write every item, or none of them. Returns None if it worked, or the
    reason each item gave if it didn't ("None", "ConditionalCheckFailed", ...),
    in the same order as the items."""
    global _client
    _client = _client or boto3.client("dynamodb")
    for attempt in range(4):
        try:
            _client.transact_write_items(TransactItems=list(items))
            return None
        except _client.exceptions.TransactionCanceledException as error:
            reasons = [r.get("Code") or "None" for r in error.response.get("CancellationReasons", [])]
            # Another transaction was busy with one of these items: wait a moment, try again.
            if "TransactionConflict" in reasons and attempt < 3:
                clock.sleep(random.uniform(0.02, 0.08) * (attempt + 1))
                continue
            return reasons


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


def claims_of(event):
    return event["requestContext"].get("authorizer", {}).get("jwt", {}).get("claims", {})


def customer_id(event):
    """Who's calling: the user's ID from the token that API Gateway already checked."""
    return claims_of(event).get("sub")


def staff_stores(event):
    """The stores this person works at, from their Cognito groups: staff-0023 means Leeds.

    API Gateway passes a list claim as one string, like "[staff-0023 staff-0047]".
    """
    raw = claims_of(event).get("cognito:groups", "")
    groups = raw if isinstance(raw, list) else raw.strip("[]").replace(",", " ").split()
    return {g.removeprefix("staff-") for g in groups if g.startswith("staff-")}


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
        # Which commit is answering: the pipeline checks it after every deploy.
        return respond(200, {"ok": True, "commit": COMMIT})
    if route == ("GET", "/api/stores"):
        return respond(200, list_stores())
    match = re.fullmatch(r"/api/stores/(\d{4})/slots", path)
    if match and method == "GET":
        return store_slots(match.group(1), query.get("date"))
    match = re.fullmatch(r"/api/stores/(\d{4})/week", path)
    if match and method == "GET":
        return store_week(match.group(1))

    # Everything below needs a signed-in customer.
    customer = customer_id(event)
    if path.startswith(("/api/bookings", "/api/staff")) and not customer:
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
        return get_booking(match.group(1), customer, staff_stores(event))
    match = re.fullmatch(r"/api/bookings/([0-9A-Z]{26})/cancel", path)
    if match and method == "POST":
        return cancel_booking(match.group(1), customer)

    # Staff routes: only for the store you work at.
    match = re.fullmatch(r"/api/staff/stores/(\d{4})/bookings", path)
    if match and method == "GET":
        return store_orders(match.group(1), query.get("date"), staff_stores(event))
    match = re.fullmatch(r"/api/staff/bookings/([0-9A-Z]{26})/status", path)
    if match and method == "POST":
        body = json_body(event)
        if body is None:
            return respond(400, {"error": "send a JSON object"})
        return advance_status(match.group(1), body.get("status"), staff_stores(event))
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


def store_week(store_id):
    """Every slot from today to the end of the booking window, in one Query."""
    store = table("STORES_TABLE").get_item(Key={"store_id": store_id}).get("Item")
    if not store:
        return respond(404, {"error": f"no store {store_id}"})
    # A slot is "08:00 on a UK date". Work out each day's slots in UK time, then
    # convert each one to UTC. 24 hours after 08:00 UK isn't always 08:00 UK.
    days = [uk_today() + timedelta(days=d) for d in range(DAYS_AHEAD + 1)]
    week = [day_slots(day) for day in days]
    rows = table("SLOTS_TABLE").query(
        KeyConditionExpression=Key("store_id").eq(store_id) & Key("slot_start").between(week[0][0], week[-1][-1])
    )["Items"]
    by_start = {row["slot_start"]: row for row in rows}
    return respond(200, [
        {"date": day.isoformat(),
         "slots": [{"slot_start": start,
                    "capacity": by_start.get(start, {}).get("capacity", store["capacity"]),
                    "booked": by_start.get(start, {}).get("booked", 0)} for start in starts]}
        for day, starts in zip(days, week)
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
    # Three items, one transaction: a place in the slot, one more booking on
    # the go for the customer, and the booking itself. All of them, or none.
    failed = transact(
        {"Update": {
            "TableName": os.environ["CUSTOMERS_TABLE"],
            "Key": typed({"customer_id": customer}),
            "UpdateExpression": "SET #a = if_not_exists(#a, :zero) + :one",
            "ConditionExpression": "attribute_not_exists(#a) OR #a < :max",
            "ExpressionAttributeNames": {"#a": "active"},
            "ExpressionAttributeValues": typed({":zero": 0, ":one": 1, ":max": MAX_ACTIVE})}},
        {"Update": {
            "TableName": os.environ["SLOTS_TABLE"],
            "Key": typed({"store_id": store_id, "slot_start": slot_start}),
            "UpdateExpression": "SET #c = if_not_exists(#c, :cap), #b = if_not_exists(#b, :zero) + :one",
            "ConditionExpression": "attribute_not_exists(#b) OR #b < #c",
            "ExpressionAttributeNames": {"#c": "capacity", "#b": "booked"},   # capacity is a reserved word
            "ExpressionAttributeValues": typed({":cap": store["capacity"], ":zero": 0, ":one": 1})}},
        {"Put": {
            "TableName": os.environ["BOOKINGS_TABLE"],
            "Item": typed(booking),
            "ConditionExpression": "attribute_not_exists(booking_id)"}})
    if failed and failed[0] == "ConditionalCheckFailed":
        return respond(409, {"error": f"you already have {MAX_ACTIVE} bookings on the go"})
    if failed and failed[1] == "ConditionalCheckFailed":
        return respond(409, {"error": "that slot is full now: please pick another time"})
    if failed and "TransactionConflict" in failed:
        return respond(409, {"error": "lots of people are booking that slot right now: please try again"})
    if failed:
        return respond(503, {"error": "we couldn't save that booking: please try again"})
    return respond(201, booking)


def my_bookings(customer):
    result = table("BOOKINGS_TABLE").query(
        IndexName="by_customer", KeyConditionExpression=Key("customer_id").eq(customer))
    return result["Items"]


def get_booking(booking_id, customer, stores):
    item = table("BOOKINGS_TABLE").get_item(Key={"booking_id": booking_id}).get("Item")
    # Someone else's booking looks exactly like one that doesn't exist: a 404,
    # not a 403, so the answer doesn't confirm that the ID is real.
    if not item or (item["customer_id"] != customer and item["store_id"] not in stores):
        return respond(404, {"error": "no such booking"})
    return respond(200, item)


def cancel_booking(booking_id, customer):
    bookings = table("BOOKINGS_TABLE")
    item = bookings.get_item(Key={"booking_id": booking_id}).get("Item")
    if not item or item["customer_id"] != customer:
        return respond(404, {"error": "no such booking"})
    if item["status"] not in ACTIVE:
        return respond(409, {"error": f"a {item['status']} booking can't be cancelled"})
    start = datetime.strptime(item["slot_start"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if utc_now() > start - CLOSES_BEFORE:
        return respond(409, {"error": "it's too late to cancel: that slot starts within the hour"})

    # The booking is cancelled, the place goes back, and the customer has one
    # fewer on the go: all three, or none. If another request changed the
    # booking since we read it, its condition fails and nothing happens.
    now = iso(utc_now())
    failed = transact(
        {"Update": {
            "TableName": os.environ["BOOKINGS_TABLE"],
            "Key": typed({"booking_id": booking_id}),
            "UpdateExpression": "SET #s = :cancelled, updated_at = :now",
            "ConditionExpression": "#s = :old",
            "ExpressionAttributeNames": {"#s": "status"},
            "ExpressionAttributeValues": typed({":cancelled": "CANCELLED", ":old": item["status"], ":now": now})}},
        give_back_place(item),
        one_fewer_on_the_go(customer))
    if failed and failed[0] in ("ConditionalCheckFailed", "TransactionConflict"):
        return respond(409, {"error": "that booking has already changed"})
    if failed:
        return respond(500, {"error": f"the counts don't add up ({', '.join(failed)}): nothing was changed"})
    return respond(200, {**item, "status": "CANCELLED", "updated_at": now})


def give_back_place(item):
    return {"Update": {
        "TableName": os.environ["SLOTS_TABLE"],
        "Key": typed({"store_id": item["store_id"], "slot_start": item["slot_start"]}),
        "UpdateExpression": "SET #b = #b - :one",
        "ConditionExpression": "#b > :zero",
        "ExpressionAttributeNames": {"#b": "booked"},
        "ExpressionAttributeValues": typed({":zero": 0, ":one": 1})}}


def one_fewer_on_the_go(customer):
    return {"Update": {
        "TableName": os.environ["CUSTOMERS_TABLE"],
        "Key": typed({"customer_id": customer}),
        "UpdateExpression": "SET #a = #a - :one",
        "ConditionExpression": "#a > :zero",
        "ExpressionAttributeNames": {"#a": "active"},
        "ExpressionAttributeValues": typed({":zero": 0, ":one": 1})}}


def store_orders(store_id, day_text, stores):
    if store_id not in stores:
        return respond(403, {"error": f"you don't work at store {store_id}"})
    try:
        day = date.fromisoformat(day_text or "")
    except ValueError:
        return respond(400, {"error": "date must be YYYY-MM-DD"})
    result = table("BOOKINGS_TABLE").query(
        IndexName="by_store_day", KeyConditionExpression=Key("store_day").eq(f"{store_id}#{day}"))
    return respond(200, result["Items"])


def advance_status(booking_id, status, stores):
    bookings = table("BOOKINGS_TABLE")
    item = bookings.get_item(Key={"booking_id": booking_id}).get("Item")
    if not item or item["store_id"] not in stores:
        return respond(404, {"error": "no such booking"})
    if NEXT_STATUS.get(item["status"]) != status:
        return respond(409, {"error": f"a {item['status']} booking can't become {status}"})
    if status not in ACTIVE:
        # Collected: the booking stops counting towards the customer's two.
        now = iso(utc_now())
        failed = transact(
            {"Update": {
                "TableName": os.environ["BOOKINGS_TABLE"],
                "Key": typed({"booking_id": booking_id}),
                "UpdateExpression": "SET #s = :new, updated_at = :now",
                "ConditionExpression": "#s = :old",
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": typed({":new": status, ":old": item["status"], ":now": now})}},
            one_fewer_on_the_go(item["customer_id"]))
        if failed and failed[0] in ("ConditionalCheckFailed", "TransactionConflict"):
            return respond(409, {"error": "someone else updated that booking first"})
        if failed:
            return respond(500, {"error": f"the customer's count doesn't add up ({', '.join(failed)}): "
                                          "run tools/count_active.py"})
        return respond(200, {**item, "status": status, "updated_at": now})
    try:
        updated = bookings.update_item(
            Key={"booking_id": booking_id},
            UpdateExpression="SET #s = :new, updated_at = :now",
            ConditionExpression="#s = :old",   # nobody else moved it on meanwhile
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":new": status, ":old": item["status"], ":now": iso(utc_now())},
            ReturnValues="ALL_NEW")
    except bookings.meta.client.exceptions.ConditionalCheckFailedException:
        return respond(409, {"error": "someone else updated that booking first"})
    return respond(200, updated["Attributes"])
