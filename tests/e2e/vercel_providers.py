"""Authenticated read-only checks on the production deployment."""

import json
import os
import time
from http.client import HTTPSConnection


def fetch(path, headers):
    conn = HTTPSConnection("tg-bot-sh.vercel.app", timeout=35)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def main():
    sha = os.environ["GITHUB_SHA"]
    headers = {"Authorization": "Bearer " + os.environ["CRON_SECRET"].strip()}
    for _ in range(24):
        try:
            if fetch("/api/health", {})["release"]["commit"] == sha[:12]:
                break
        except (OSError, RuntimeError, ValueError):
            pass
        time.sleep(10)
    else:
        raise SystemExit("Deployment not ready")
    index, total = 0, 1
    failed = False
    while index < total:
        for attempt in range(2):
            try:
                report = fetch(f"/api/providers?batch={index}", headers)
                if (
                    report["commit"] != sha
                    or report["environment"] != "production"
                    or not report["results"]
                ):
                    raise ValueError("Invalid production report")
                print(
                    "VERCEL_PROBE", json.dumps(report, ensure_ascii=False), flush=True
                )
                total = report["total"]
                bad = any(s not in {"OK", "REGION"} for s in report["results"].values())
                if not bad:
                    break
            except (OSError, RuntimeError, ValueError) as exc:
                print(index, str(exc))
            if attempt == 0:
                time.sleep(5)
        else:
            failed = True
        index += 1
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
