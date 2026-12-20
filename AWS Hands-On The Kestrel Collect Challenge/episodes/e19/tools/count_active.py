"""Count each customer's bookings on the go, and write the counts to collect-customers.

From episode 19, booking and cancelling keep these counts up to date in the
same transaction as the booking. Bookings made before that have no count yet,
so run this once after the apply, and again after reseeding with seed.py:

    python tools/count_active.py

It reads every booking (one Scan: about 24,000 items, a few cents' worth of
reads at most) and overwrites every customer's count with the true figure.
"""
import argparse
from collections import Counter

import boto3

ACTIVE = {"BOOKED", "PICKING", "READY"}


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--bookings", default="collect-bookings")
    p.add_argument("--customers", default="collect-customers")
    args = p.parse_args()

    db = boto3.resource("dynamodb")
    counts, seen = Counter(), 0
    scan = {"ProjectionExpression": "customer_id, #s", "ExpressionAttributeNames": {"#s": "status"}}
    while True:
        page = db.Table(args.bookings).scan(**scan)
        for item in page["Items"]:
            seen += 1
            counts[item["customer_id"]] += item["status"] in ACTIVE
        if "LastEvaluatedKey" not in page:
            break
        scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    with db.Table(args.customers).batch_writer() as batch:
        for customer, active in counts.items():
            batch.put_item(Item={"customer_id": customer, "active": active})
    print(f"{seen} bookings, {len(counts)} customers, {sum(counts.values())} bookings on the go")


if __name__ == "__main__":
    main()
