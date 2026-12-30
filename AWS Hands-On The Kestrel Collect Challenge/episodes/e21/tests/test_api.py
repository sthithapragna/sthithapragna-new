"""Unit tests for collect-api, against DynamoDB faked in memory by moto."""
import json
import pathlib
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

import app

ROOT = pathlib.Path(__file__).resolve().parent.parent


def call(path, date_param=None, method="GET", body=None, customer=None, groups=None):
    context = {"http": {"method": method}}
    if customer:
        claims = {"sub": customer}
        if groups:
            claims["cognito:groups"] = "[" + " ".join(groups) + "]"   # as API Gateway sends it
        context["authorizer"] = {"jwt": {"claims": claims}}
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
    monkeypatch.setenv("CUSTOMERS_TABLE", "collect-customers")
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
                                  for a in ("booking_id", "customer_id", "slot_start", "store_day")],
            GlobalSecondaryIndexes=[{
                "IndexName": "by_customer", "Projection": {"ProjectionType": "ALL"},
                "KeySchema": [{"AttributeName": "customer_id", "KeyType": "HASH"},
                              {"AttributeName": "slot_start", "KeyType": "RANGE"}]}, {
                "IndexName": "by_store_day", "Projection": {"ProjectionType": "ALL"},
                "KeySchema": [{"AttributeName": "store_day", "KeyType": "HASH"},
                              {"AttributeName": "slot_start", "KeyType": "RANGE"}]}])
        db.create_table(
            TableName="collect-customers", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "customer_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "customer_id", "AttributeType": "S"}])
        for store in json.loads((ROOT / "app/sample/stores.json").read_text()):
            stores.put_item(Item=store)
        # Leeds, Saturday 24 October 2026, 09:00 UK time (08:00 UTC: still summer time)
        slots.put_item(Item={"store_id": "0023", "slot_start": "2026-10-24T08:00:00Z",
                             "capacity": 8, "booked": 5})
        app._tables.clear()
        app._client = None
        yield


def test_health():
    assert call("/api/health") == (200, {"ok": True, "commit": "not built"})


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


def test_a_week_in_one_request():
    status, week = call("/api/stores/0023/week")
    assert status == 200 and len(week) == 7
    assert [d["date"] for d in week][:2] == ["2026-10-24", "2026-10-25"]
    assert all(len(d["slots"]) == 12 for d in week)
    assert week[0]["slots"][0]["slot_start"] == "2026-10-24T07:00:00Z"     # 08:00 UK today
    assert week[0]["slots"][1]["booked"] == 5


def test_a_week_across_the_clock_change():
    # Today is Saturday 24 October 2026. UK clocks go back at 02:00 on Sunday.
    week = call("/api/stores/0023/week")[1]
    uk = {d["date"]: [datetime.fromisoformat(s["slot_start"]).astimezone(app.UK) for s in d["slots"]]
          for d in week}
    for day, starts in uk.items():
        assert [t.strftime("%Y-%m-%d %H:%M") for t in starts] == \
               [f"{day} {hour:02}:00" for hour in range(8, 20)], day
    assert week[1]["slots"][0]["slot_start"] == "2026-10-25T08:00:00Z"     # 08:00 UK, winter time


def test_every_slot_in_the_week_can_be_booked():
    week = call("/api/stores/0023/week")[1]
    for who, day in (("alice", 1), ("bob", 3), ("carol", 6)):
        assert book(who, start=week[day]["slots"][0]["slot_start"])[0] == 201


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
    assert book("d") == (409, {"error": "that slot is full now: please pick another time"})


def meanwhile(monkeypatch, other_request):
    """Run other_request once, in the middle of the next booking request: after
    it has made its checks and named its booking, before it writes anything."""
    name = app.new_booking_id
    results = []

    def name_then_interrupt():
        booking_id = name()
        if not results:
            results.append(None)
            results[0] = other_request()
        return booking_id

    monkeypatch.setattr(app, "new_booking_id", name_then_interrupt)
    return results


def test_the_last_place_goes_to_one_customer(monkeypatch):
    app.table("SLOTS_TABLE").update_item(
        Key={"store_id": "0023", "slot_start": "2026-10-24T08:00:00Z"},
        UpdateExpression="SET booked = :seven", ExpressionAttributeValues={":seven": 7})
    bob = meanwhile(monkeypatch, lambda: book("bob")[0])
    alice = book("alice")[0]
    assert sorted([alice, bob[0]]) == [201, 409]
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 8
    orders = call("/api/staff/stores/0023/bookings", "2026-10-24", customer="grace", groups=["staff-0023"])[1]
    assert len(orders) == 1


def test_two_bookings_at_once_still_two_at_most(monkeypatch):
    assert book("alice", start="2026-10-24T10:00:00Z")[0] == 201
    other = meanwhile(monkeypatch, lambda: book("alice", start="2026-10-24T11:00:00Z")[0])
    this = book("alice", start="2026-10-24T12:00:00Z")[0]
    assert sorted([this, other[0]]) == [201, 409]
    assert len(call("/api/bookings", customer="alice")[1]) == 2


def test_a_booking_that_cant_be_saved_takes_no_place(monkeypatch):
    first = book("alice")[1]
    # Bob's booking gets the same ID as Alice's, so saving it must fail.
    name = app.new_booking_id
    monkeypatch.setattr(app, "new_booking_id", lambda: first["booking_id"])
    assert book("bob")[0] >= 500
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 6     # 5 + Alice, not Bob
    assert call(f"/api/bookings/{first['booking_id']}", customer="alice")[1]["customer_id"] == "alice"
    monkeypatch.setattr(app, "new_booking_id", name)
    assert book("bob", start="2026-10-24T09:00:00Z")[0] == 201                   # Bob still has two to use
    assert book("bob", start="2026-10-24T10:00:00Z")[0] == 201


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


def test_someone_elses_booking_is_not_found():
    booking = book("alice")[1]
    assert call(f"/api/bookings/{booking['booking_id']}", customer="bob") == (404, {"error": "no such booking"})


def test_store_staff_can_see_a_booking_at_their_store():
    booking = book("alice")[1]
    assert call(f"/api/bookings/{booking['booking_id']}", customer="grace", groups=["staff-0023"])[0] == 200
    assert call(f"/api/bookings/{booking['booking_id']}", customer="sam", groups=["staff-0047"])[0] == 404


def test_staff_list_their_own_store_only():
    book("alice"); book("bob", start="2026-10-24T09:00:00Z")
    status, orders = call("/api/staff/stores/0023/bookings", "2026-10-24", customer="grace", groups=["staff-0023"])
    assert status == 200 and {o["customer_id"] for o in orders} == {"alice", "bob"}
    assert call("/api/staff/stores/0047/bookings", "2026-10-24", customer="grace", groups=["staff-0023"])[0] == 403
    assert call("/api/staff/stores/0023/bookings", "2026-10-24", customer="alice")[0] == 403


def test_staff_move_an_order_on_one_step_at_a_time():
    booking_id = book("alice")[1]["booking_id"]
    path = f"/api/staff/bookings/{booking_id}/status"
    grace = {"customer": "grace", "groups": ["staff-0023"], "method": "POST"}
    assert call(path, body={"status": "READY"}, **grace)[0] == 409          # can't skip picking
    status, updated = call(path, body={"status": "PICKING"}, **grace)
    assert status == 200 and updated["status"] == "PICKING"
    assert call(path, body={"status": "READY"}, customer="sam", groups=["staff-0047"], method="POST")[0] == 404
    assert call(path, body={"status": "READY"}, customer="alice", method="POST")[0] == 404


def test_groups_claim_parsing():
    event = {"requestContext": {"authorizer": {"jwt": {"claims": {"cognito:groups": "[staff-0023 staff-0047 admins]"}}}}}
    assert app.staff_stores(event) == {"0023", "0047"}
    assert app.staff_stores({"requestContext": {}}) == set()


def cancel(customer, booking_id):
    return call(f"/api/bookings/{booking_id}/cancel", method="POST", customer=customer)


def test_cancelling_gives_the_place_back():
    booking = book("alice")[1]
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 6
    status, cancelled = cancel("alice", booking["booking_id"])
    assert status == 200 and cancelled["status"] == "CANCELLED"
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 5


def test_cancelling_someone_elses_booking_is_not_found():
    booking = book("alice")[1]
    assert cancel("bob", booking["booking_id"])[0] == 404
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 6


def test_cancelling_twice_gives_back_one_place():
    booking = book("alice")[1]
    assert cancel("alice", booking["booking_id"])[0] == 200
    assert cancel("alice", booking["booking_id"])[0] == 409
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 5


def test_cancelling_closes_an_hour_before(monkeypatch):
    booking = book("alice", start="2026-10-24T09:00:00Z")[1]     # 10:00 UK
    monkeypatch.setattr(app, "utc_now", lambda: datetime(2026, 10, 24, 8, 30, tzinfo=timezone.utc))
    assert cancel("alice", booking["booking_id"])[0] == 409


def test_two_cancels_at_once_give_back_one_place(monkeypatch):
    booking = book("alice")[1]
    bookings = app.table("BOOKINGS_TABLE")
    read = bookings.get_item
    second = []

    def read_then_cancel_again(**kwargs):
        item = read(**kwargs)
        if not second:                      # while the first cancel is between reading and writing
            second.append(None)
            second[0] = cancel("alice", booking["booking_id"])[0]
        return item

    monkeypatch.setattr(bookings, "get_item", read_then_cancel_again)
    first = cancel("alice", booking["booking_id"])[0]
    assert sorted([first, second[0]]) == [200, 409]
    assert call("/api/stores/0023/slots", "2026-10-24")[1][1]["booked"] == 5     # back to the seeded 5


def test_collected_orders_stop_counting(monkeypatch):
    first = book("alice")[1]
    assert book("alice", start="2026-10-24T09:00:00Z")[0] == 201
    for step in ("PICKING", "READY", "COLLECTED"):
        assert call(f"/api/staff/bookings/{first['booking_id']}/status", method="POST", customer="grace",
                    groups=["staff-0023"], body={"status": step})[0] == 200
    assert book("alice", start="2026-10-24T10:00:00Z")[0] == 201
