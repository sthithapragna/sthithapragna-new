"""collect-api: the Kestrel Collect API. One Lambda function answers every route.

The event is the HTTP API payload, version 2.0, which a Lambda function URL
(episode 14) and API Gateway (episode 15) both send.
"""
import json
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Key

UK = ZoneInfo("Europe/London")
FIRST_HOUR, LAST_HOUR = 8, 19   # first and last slot start, UK time
DAYS_AHEAD = 6                  # today plus the next 6 days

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


def handler(event, context):
    method = event["requestContext"]["http"]["method"]
    path = event["rawPath"]
    query = event.get("queryStringParameters") or {}

    if method != "GET":
        return respond(405, {"error": "method not allowed"})
    if path == "/api/health":
        return respond(200, {"ok": True})
    if path == "/api/stores":
        return respond(200, list_stores())
    match = re.fullmatch(r"/api/stores/(\d{4})/slots", path)
    if match:
        return store_slots(match.group(1), query.get("date"))
    return respond(404, {"error": "not found"})


def list_stores():
    # A Scan is right here: seven stores, and we want every one of them.
    items = table("STORES_TABLE").scan()["Items"]
    return sorted((s for s in items if not s.get("hidden")), key=lambda s: s["store_id"])


def uk_today():
    return datetime.now(UK).date()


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
