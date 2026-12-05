"""Unit tests for collect-api, against DynamoDB faked in memory by moto."""
import json
import pathlib
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

import app

ROOT = pathlib.Path(__file__).resolve().parent.parent


def call(path, date_param=None, method="GET", body=None, customer=None):
    context = {"http": {"method": method}}
    if customer:
        context["authorizer"] = {"jwt": {"claims": {"sub": customer}}}
    event = {"rawPath": path, "requestContext": context,
             "queryStringParameters": {"date": date_param} if date_param else None,
             "body": json.dumps(body) if body is not None else None}
    response = app.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def book(customer, store="0023", start="2026-10-24T08:00:00Z"):
    return call("/api/bookings", method="POST", customer=customer,
                body={"store_id": store, "slot_start": start})


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("STORES_TABLE", "collect-stores")
    monkeypatch.setenv("SLOTS_TABLE", "collect-slots")
    monkeypatch.setenv("BOOKINGS_TABLE", "collect-bookings")
    # Saturday 24 October 2026, 07:30 UK time
    monkeypatch.setattr(app, "utc_now", lambda: datetime(2026, 10, 24, 6, 30, tzinfo=timezone.utc))
    with mock_aws():
        db = boto3.resource("dynamodb")
        stores = db.create_table(
            TableName="collect-stores", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "store_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "store_id", "AttributeType": "S"}])
        slots = db.create_table(
            TableName="collect-slots", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "store_id", "KeyType": "HASH"},
                       {"AttributeName": "slot_start", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "store_id", "AttributeType": "S"},
                                  {"AttributeName": "slot_start", "AttributeType": "S"}])
        db.create_table(
            TableName="collect-bookings", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "booking_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"}
                                  for a in ("booking_id", "customer_id", "slot_start")],
            GlobalSecondaryIndexes=[{
                "IndexName": "by_customer", "Projection": {"ProjectionType": "ALL"},
                "KeySchema": [{"AttributeName": "customer_id", "KeyType": "HASH"},
                              {"AttributeName": "slot_start", "KeyType": "RANGE"}]}])
        for store in json.loads((ROOT / "app/sample/stores.json").read_text()):
            stores.put_item(Item=store)
        # Leeds, Saturday 24 October 2026, 09:00 UK time (08:00 UTC: still summer time)
        slots.put_item(Item={"store_id": "0023", "slot_start": "2026-10-24T08:00:00Z",
                             "capacity": 8, "booked": 5})
        app._tables.clear()
        yield


def test_health():
    assert call("/api/health") == (200, {"ok": True})


def test_stores_hide_the_test_store():
    status, body = call("/api/stores")
    assert status == 200
    assert [s["store_id"] for s in body] == ["0001", "0023", "0047", "0088", "0131", "0190"]
    assert body[1]["capacity"] == 8


def test_twelve_slots_in_uk_time_with_bookings():
    status, body = call("/api/stores/0023/slots", "2026-10-24")
    assert status == 200 and len(body) == 12
    assert body[0]["slot_start"] == "2026-10-24T07:00:00Z"   # 08:00 UK, summer time
    assert body[1] == {"slot_start": "2026-10-24T08:00:00Z", "capacity": 8, "booked": 5}
    assert body[2]["booked"] == 0


def test_after_the_clocks_go_back():
    status, body = call("/api/stores/0023/slots", "2026-10-26")
    assert body[0]["slot_start"] == "2026-10-26T08:00:00Z"   # 08:00 UK, winter time
    assert body[-1]["slot_start"] == "2026-10-26T19:00:00Z"


def test_cardiff_capacity_comes_from_the_store():
    status, body = call("/api/stores/0190/slots", "2026-10-25")
    assert status == 200 and {s["capacity"] for s in body} == {4}


@pytest.mark.parametrize("path,day,status", [
    ("/api/stores/0023/slots", "2026-10-23", 400),   # yesterday
    ("/api/stores/0023/slots", "2026-10-31", 400),   # a week ahead
    ("/api/stores/0023/slots", "24/10/2026", 400),
    ("/api/stores/0023/slots", None, 400),
    ("/api/stores/0500/slots", "2026-10-24", 404),
    ("/api/nothing", None, 404),
])
def test_bad_requests(path, day, status):
    assert call(path, day)[0] == status


def test_booking_a_slot_counts_it():
    status, booking = book("alice")
    assert status == 201 and booking["status"] == "BOOKED" and len(booking["booking_id"]) == 26
    assert booking["store_day"] == "0023#2026-10-24"
    slots = call("/api/stores/0023/slots", "2026-10-24")[1]
    assert slots[1]["booked"] == 6          # the seeded 5, plus Alice


def test_a_new_slot_gets_a_row():
    assert book("alice", start="2026-10-24T12:00:00Z")[0] == 201
    assert call("/api/stores/0023/slots", "2026-10-24")[1][5]["booked"] == 1


def test_my_bookings_are_mine():
    book("alice"); book("bob", start="2026-10-24T09:00:00Z")
    status, mine = call("/api/bookings", customer="alice")
    assert status == 200 and [b["customer_id"] for b in mine] == ["alice"]


def test_a_full_slot_says_so():
    for who in ("a", "b", "c"):
        assert book(who)[0] == 201                 # 5 + 3 = 8, the capacity
    assert book("d") == (409, {"error": "that slot is full"})


def test_two_bookings_on_the_go_at_most():
    assert book("alice")[0] == 201
    assert book("alice", start="2026-10-24T09:00:00Z")[0] == 201
    assert book("alice", start="2026-10-24T10:00:00Z")[0] == 409


def test_booking_closes_an_hour_before():
    # 08:00 UK is 07:00 UTC; it's 06:30 UTC, so booking closed at 06:00
    assert book("alice", start="2026-10-24T07:00:00Z") == (409, {"error": "booking for that slot has closed"})


@pytest.mark.parametrize("body,status", [
    ({"store_id": "0023", "slot_start": "2026-10-24T08:30:00Z"}, 400),  # not on the hour
    ({"store_id": "0023", "slot_start": "2026-11-20T08:00:00Z"}, 400),  # too far ahead
    ({"store_id": "0500", "slot_start": "2026-10-24T08:00:00Z"}, 404),
    ({"store_id": "0023"}, 400),
])
def test_bad_bookings(body, status):
    assert call("/api/bookings", method="POST", customer="alice", body=body)[0] == status


def test_bookings_need_a_customer():
    assert call("/api/bookings")[0] == 401
    assert call("/api/bookings", method="POST", body={})[0] == 401


def test_one_booking_by_id():
    booking = book("alice")[1]
    assert call(f"/api/bookings/{booking['booking_id']}", customer="alice") == (200, booking)
    assert call("/api/bookings/01ARZ3NDEKTSV4RRFFQ69G5FAV", customer="alice")[0] == 404
