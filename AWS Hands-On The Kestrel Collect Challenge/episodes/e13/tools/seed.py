#!/usr/bin/env python3
"""Load Kestrel Collect's tables with stores and realistic booking history.

    python tools/seed.py

Writes the stores from app/sample/stores.json, then 60 days of past
bookings and 7 days of future ones for the six pilot stores, with a row in
collect-slots for every slot that has bookings. The same day always gives
the same data, so running it twice changes nothing.

Store 9999 (the test store) gets no history: tests start it empty.
Reads AWS_PROFILE from the environment or .env. Needs boto3 and tzdata.
"""
import datetime as dt
import json
import os
import pathlib
import random
import uuid
from zoneinfo import ZoneInfo

import boto3

ROOT = pathlib.Path(__file__).resolve().parent.parent
UK = ZoneInfo("Europe/London")
UTC = dt.timezone.utc
FIRST_HOUR, LAST_HOUR = 8, 19
PAST_DAYS, FUTURE_DAYS = 60, 6
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def load_env():
    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip('"'))


def ulid(when, rng):
    """A ULID: 48 bits of milliseconds, then 80 random bits. Sorts by time."""
    n = (int(when.timestamp() * 1000) << 80) | rng.getrandbits(80)
    return "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in reversed(range(26)))


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def demand(hour, weekday, rng):
    """Busier at lunchtime, after work and at weekends."""
    base = {8: 0.3, 9: 0.4, 10: 0.5, 11: 0.6, 12: 0.8, 13: 0.7,
            14: 0.5, 15: 0.5, 16: 0.7, 17: 0.9, 18: 0.9, 19: 0.6}[hour]
    if weekday >= 5:
        base = min(1.0, base + 0.2)
    return max(0.0, min(1.0, rng.gauss(base, 0.15)))


def build(stores, now):
    today = now.astimezone(UK).date()
    rng = random.Random(f"kestrel-{today}")
    customers = [str(uuid.UUID(int=rng.getrandbits(128), version=4)) for _ in range(2500)]
    bookings, slots = [], []
    for offset in range(-PAST_DAYS, FUTURE_DAYS + 1):
        day = today + dt.timedelta(days=offset)
        for store in stores:
            if store.get("hidden"):
                continue
            cap = store["capacity"]
            for hour in range(FIRST_HOUR, LAST_HOUR + 1):
                start = dt.datetime(day.year, day.month, day.day, hour, tzinfo=UK).astimezone(UTC)
                end = start + dt.timedelta(hours=1)
                taken = round(cap * demand(hour, day.weekday(), rng))
                cancelled = 1 if rng.random() < 0.15 else 0
                active = 0
                for i in range(taken + cancelled):
                    created = start - dt.timedelta(minutes=rng.randint(70, 6 * 24 * 60))
                    created = min(created, now - dt.timedelta(minutes=5))
                    if i >= taken:
                        status = "CANCELLED"
                    elif now >= end + dt.timedelta(hours=1):
                        status = "NO_SHOW" if rng.random() < 0.03 else "COLLECTED"
                    elif now >= start:
                        status = "READY"
                    elif now >= start - dt.timedelta(hours=1):
                        status = "PICKING"
                    else:
                        status = "BOOKED"
                    if status != "CANCELLED":
                        active += 1
                    bookings.append({
                        "booking_id": ulid(created, rng),
                        "customer_id": rng.choice(customers),
                        "store_id": store["store_id"],
                        "slot_start": iso(start),
                        "store_day": f"{store['store_id']}#{day.isoformat()}",
                        "status": status,
                        "created_at": iso(created),
                        "updated_at": iso(created),
                    })
                if active:
                    slots.append({"store_id": store["store_id"], "slot_start": iso(start),
                                  "capacity": cap, "booked": active})
    return bookings, slots


def main():
    load_env()
    db = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
    stores = json.loads((ROOT / "app/sample/stores.json").read_text(encoding="utf-8"))
    bookings, slots = build(stores, dt.datetime.now(UTC))
    for name, items, keys in (("collect-stores", stores, ["store_id"]),
                              ("collect-slots", slots, ["store_id", "slot_start"]),
                              ("collect-bookings", bookings, ["booking_id"])):
        with db.Table(name).batch_writer(overwrite_by_pkeys=keys) as batch:
            for item in items:
                batch.put_item(Item=item)
        print(f"{name}: {len(items)} items")


if __name__ == "__main__":
    main()
