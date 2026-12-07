"""Send a readings file to a running service, in batches, like a sensor gateway would.

    python scripts/post_readings.py data/sensor_readings.json --url http://localhost:8000 --key $INGEST_API_KEY
"""
import argparse
import json
import random
import urllib.request


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--key", required=True)
    ap.add_argument("--batch", type=int, default=1000)
    ap.add_argument("--shuffle", action="store_true", help="send in random order to show order does not matter")
    a = ap.parse_args()
    with open(a.file, encoding="utf-8") as fh:
        data = json.load(fh)
    rows = data["readings"] if isinstance(data, dict) else data
    if a.shuffle:
        random.shuffle(rows)
    for i in range(0, len(rows), a.batch):
        body = json.dumps({"readings": rows[i:i + a.batch]}).encode()
        req = urllib.request.Request(f"{a.url.rstrip('/')}/readings", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-API-Key": a.key})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                print(resp.status, resp.read().decode())
        except urllib.error.HTTPError as err:
            print(err.code, err.read().decode())


if __name__ == "__main__":
    main()
