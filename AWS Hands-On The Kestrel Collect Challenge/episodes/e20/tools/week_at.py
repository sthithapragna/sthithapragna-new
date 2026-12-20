"""Show a store's week of slots, in UK time, as if today were another date.

    python tools/week_at.py 0023 2026-10-23

Runs the API's own code (functions/api/app.py) on your computer, with its
clock set to 09:00 UK time on that date, against your real tables. It only
reads. Use it to look at a clock change without waiting for one:
25 October 2026 (clocks go back) or 28 March 2027 (clocks go forward).
"""
import json
import os
import pathlib
import sys
from datetime import date, datetime, time, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "functions" / "api"))
for name, table in (("STORES_TABLE", "collect-stores"), ("SLOTS_TABLE", "collect-slots"),
                    ("BOOKINGS_TABLE", "collect-bookings"), ("CUSTOMERS_TABLE", "collect-customers")):
    os.environ.setdefault(name, table)

import app  # noqa: E402  (the API, imported after its settings)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    store_id, today = sys.argv[1], date.fromisoformat(sys.argv[2])
    pretend = datetime.combine(today, time(9), app.UK).astimezone(timezone.utc)
    app.utc_now = lambda: pretend

    res = app.handler({"rawPath": f"/api/stores/{store_id}/week",
                       "requestContext": {"http": {"method": "GET"}}}, None)
    if res["statusCode"] != 200:
        sys.exit(f"{res['statusCode']}: {res['body']}")
    print(f"Store {store_id}, as if it were 09:00 UK time on {today:%A %d %B %Y}\n")
    print(f"{'Day':<16}{'First slot':<12}{'Last slot':<12}Slots")
    for day in json.loads(res["body"]):
        uk = [datetime.fromisoformat(s["slot_start"]).astimezone(app.UK) for s in day["slots"]]
        right = all(t.date().isoformat() == day["date"] and t.hour == app.FIRST_HOUR + i and t.minute == 0
                    for i, t in enumerate(uk))
        label = date.fromisoformat(day["date"]).strftime("%a %d %b")
        print(f"{label:<16}{uk[0]:%H:%M}{'':<7}{uk[-1]:%H:%M}{'':<7}{len(uk)}"
              f"  {'ok' if right else '<- not 08:00 to 19:00 UK time'}")


if __name__ == "__main__":
    main()
