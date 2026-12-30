#!/usr/bin/env python3
"""Send one address a steady flood of GET requests, and count the answers.

    python tools/flood.py https://kestrelcollect.com/api/stores
    python tools/flood.py https://kestrelcollect.com/api/stores --rate 50 --seconds 60
    python tools/flood.py <api_endpoint>/api/stores --rate 300 --seconds 15

Episode 22 uses it twice: as the "bot" that hammers the API, before there's
anything to stop it, and again to watch the limits work. It prints a line
every five seconds: how many requests went, and what came back.

Only point it at your own site. Every request that gets through runs your
function and reads your table; through CloudFront it also counts towards the
Free plan's monthly requests (blocked ones don't). The defaults send about
3,000 requests. Standard library only.
"""
import argparse
import http.client
import json
import ssl
import sys
import threading
import time
from collections import Counter
from urllib.parse import urlsplit


def kind(status, body):
    """Name an answer: who sent it, as far as we can tell."""
    if status is None:
        return "no answer"
    if status in (403, 429, 503):
        try:
            data = json.loads(body or b"")
        except ValueError:
            data = None
        if isinstance(data, dict) and "error" in data:
            return f"{status} from our code"
        if status == 403:
            return "403 blocked before our code (firewall)"
        if status == 429:
            return "429 refused before our code (API Gateway)"
        return f"{status} refused before our code"
    return str(status)


def main():
    p = argparse.ArgumentParser(description="Flood one address with GET requests, and count the answers.")
    p.add_argument("url")
    p.add_argument("--rate", type=float, default=50, help="requests a second, all threads together (default 50)")
    p.add_argument("--seconds", type=float, default=60, help="how long to keep going (default 60)")
    p.add_argument("--threads", type=int, default=20)
    args = p.parse_args()

    parts = urlsplit(args.url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        sys.exit("Give a full address, starting https://")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    counts, lock = Counter(), threading.Lock()
    start = time.monotonic()
    stop = start + args.seconds
    gap = args.threads / args.rate          # each thread's time between requests

    def connect():
        if parts.scheme == "https":
            return http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=15,
                                               context=ssl.create_default_context())
        return http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=15)

    def worker(i):
        conn, due = connect(), start + i * gap / args.threads
        while True:
            due += gap
            now = time.monotonic()
            if due > stop:
                break
            if due > now:
                time.sleep(due - now)
            try:
                conn.request("GET", path, headers={"User-Agent": "kestrel-collect-flood/1"})
                res = conn.getresponse()
                name = kind(res.status, res.read())
            except (OSError, http.client.HTTPException):
                name = kind(None, b"")
                conn.close()
                conn = connect()
            with lock:
                counts[name] += 1
        conn.close()

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(args.threads)]
    print(f"Flooding {parts.hostname}{path}: about {args.rate:g} requests a second for {args.seconds:g} s\n")
    for t in threads:
        t.start()
    next_line = start + 5
    while any(t.is_alive() for t in threads):
        time.sleep(0.2)
        if time.monotonic() >= next_line or not any(t.is_alive() for t in threads):
            next_line += 5
            with lock:
                sent = sum(counts.values())
                line = ", ".join(f"{n} x {k}" for k, n in sorted(counts.items()))
            print(f"{time.monotonic() - start:5.0f} s  {sent:6d} sent: {line}", flush=True)
    took = time.monotonic() - start
    total = sum(counts.values())
    print(f"\n{total} requests in {took:.0f} s, about {total / took:.0f} a second.")
    reached = sum(n for k, n in counts.items() if k.startswith(("2", "3", "4", "5")) and "before" not in k)
    print(f"{reached} reached our code; {total - reached} didn't.")


if __name__ == "__main__":
    main()
