#!/usr/bin/env python3
"""Measure two ways to get one store's bookings for one day.

    python tools/measure_reads.py --store 0023
    python tools/measure_reads.py --store 0023 --date 2026-10-24

Scan reads the whole table and filters afterwards. Query asks the
by_store_day index for just that store and day. Both report what DynamoDB
actually read, from ReturnConsumedCapacity.
"""
import argparse
import datetime as dt
import os
import pathlib
import time
from zoneinfo import ZoneInfo

import boto3

ROOT = pathlib.Path(__file__).resolve().parent.parent
TABLE = "collect-bookings"
PRICE_PER_MILLION_READS = 0.125   # on-demand read request units, us-east-1, dollars


def load_env():
    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip('"'))


def run(client, **request):
    """Follow every page; total what was read, what came back, and the cost."""
    read = returned = pages = 0
    units = 0.0
    started = time.perf_counter()
    while True:
        page = client(**request, ReturnConsumedCapacity="TOTAL")
        read += page["ScannedCount"]
        returned += page["Count"]
        units += page["ConsumedCapacity"]["CapacityUnits"]
        pages += 1
        if "LastEvaluatedKey" not in page:
            break
        request["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return read, returned, pages, units, time.perf_counter() - started


def report(label, result):
    read, returned, pages, units, seconds = result
    print(f"{label}\n"
          f"  items read      {read:>10,}\n"
          f"  items returned  {returned:>10,}\n"
          f"  pages           {pages:>10,}\n"
          f"  read units      {units:>10,.1f}\n"
          f"  time            {seconds * 1000:>10,.0f} ms\n"
          f"  a million calls ${units * PRICE_PER_MILLION_READS:>9,.2f}\n")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--store", required=True)
    p.add_argument("--date", default=dt.datetime.now(ZoneInfo("Europe/London")).date().isoformat())
    args = p.parse_args()
    load_env()
    db = boto3.client("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))

    report(f"Scan with a filter: store {args.store}, {args.date}", run(
        db.scan, TableName=TABLE,
        FilterExpression="store_id = :s AND begins_with(slot_start, :d)",
        ExpressionAttributeValues={":s": {"S": args.store}, ":d": {"S": args.date}}))

    indexes = db.describe_table(TableName=TABLE)["Table"].get("GlobalSecondaryIndexes", [])
    if not any(i["IndexName"] == "by_store_day" and i["IndexStatus"] == "ACTIVE" for i in indexes):
        print("Query: the by_store_day index doesn't exist yet (or is still being built).")
        return
    report(f"Query on by_store_day: {args.store}#{args.date}", run(
        db.query, TableName=TABLE, IndexName="by_store_day",
        KeyConditionExpression="store_day = :k",
        ExpressionAttributeValues={":k": {"S": f"{args.store}#{args.date}"}}))


if __name__ == "__main__":
    main()
