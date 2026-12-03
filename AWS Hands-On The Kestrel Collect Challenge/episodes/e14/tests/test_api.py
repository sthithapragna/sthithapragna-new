"""Unit tests for collect-api, against DynamoDB faked in memory by moto."""
import json
import pathlib
from datetime import date

import boto3
import pytest
from moto import mock_aws

import app

ROOT = pathlib.Path(__file__).resolve().parent.parent


def call(path, date_param=None):
    event = {"rawPath": path, "requestContext": {"http": {"method": "GET"}},
             "queryStringParameters": {"date": date_param} if date_param else None}
    response = app.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("STORES_TABLE", "collect-stores")
    monkeypatch.setenv("SLOTS_TABLE", "collect-slots")
    monkeypatch.setattr(app, "uk_today", lambda: date(2026, 10, 24))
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
