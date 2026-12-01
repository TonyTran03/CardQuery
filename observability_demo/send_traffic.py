"""Send mixed traffic to the dummy (or real) API so the dashboard panels move.

    python observability_demo/send_traffic.py --count 300 --error-rate 0.1
"""
import argparse
import random
import time

import httpx


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--api-url", default="http://localhost:8000")
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--error-rate", type=float, default=0.05, help="share of 'boom' queries (dummy API -> 503)")
    p.add_argument("--slow-rate", type=float, default=0.05, help="share of 'slow' queries")
    p.add_argument("--delay", type=float, default=0.05, help="seconds between requests")
    a = p.parse_args()

    rng = random.Random(42)
    codes: dict[int, int] = {}
    with httpx.Client(base_url=a.api_url, timeout=10) as client:
        for _ in range(a.count):
            r = rng.random()
            query = "boom" if r < a.error_rate else "slow" if r < a.error_rate + a.slow_rate else "fire charizards with at least 150 hp"
            code = client.post("/search", json={"query": query}).status_code
            codes[code] = codes.get(code, 0) + 1
            time.sleep(a.delay)
    print("status codes:", codes)


if __name__ == "__main__":
    main()
