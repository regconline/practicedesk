"""Simple load test for a staging booking page and the public verification page.

Usage (against STAGING only, never production patient data):
    python scripts/load_test.py https://practice-1.staging.example 50 300

Arguments: base URL, concurrent workers, total requests. Reports status counts and p50/p95/p99 latency.
It only sends GET requests to public pages, so it creates no records.
"""

from __future__ import annotations

import statistics
import sys
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

PATHS = ["/", "/privacy", "/verify/does-not-exist-load-test"]


def hit(url: str) -> tuple[int, float]:
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310  # nosec B310 - https URL given by the operator
            r.read()
            status = r.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    except OSError:
        status = 0
    return status, (time.perf_counter() - start) * 1000


def main() -> None:
    if len(sys.argv) != 4 or not sys.argv[1].startswith("https://"):
        raise SystemExit(__doc__)
    base, workers, total = sys.argv[1].rstrip("/"), int(sys.argv[2]), int(sys.argv[3])
    urls = [base + PATHS[i % len(PATHS)] for i in range(total)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(hit, urls))
    statuses = Counter(s for s, _ in results)
    times = sorted(t for _, t in results)
    q = statistics.quantiles(times, n=100)
    print(f"requests={total} workers={workers} statuses={dict(statuses)}")
    print(f"p50={q[49]:.0f}ms p95={q[94]:.0f}ms p99={q[98]:.0f}ms max={times[-1]:.0f}ms")
    print("Rate limits (429) on /verify are expected; they protect the page.")


if __name__ == "__main__":
    main()
