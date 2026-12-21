"""Fetch every open job on careers.un.org and save it to un_careers.json.

Run daily by GitHub Actions (.github/workflows/fetch.yml). The UN Job Board
Apps Script reads the JSON file from GitHub, because careers.un.org refuses
requests that come from Google's servers.
"""
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone

API = "https://careers.un.org/api/public/opening/jo/list/filteredV2/en"
PER_PAGE = 100
MAX_PAGES = 40
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Origin": "https://careers.un.org",
    "Referer": "https://careers.un.org/jobopening?language=en",
    "User-Agent": "Mozilla/5.0 (compatible; un-careers-feed; personal job board)",
}


def fetch_page(page):
    body = {
        "filterConfig": {"jc": [], "jle": []},  # all categories; the board filters them
        "pagination": {"page": page, "itemPerPage": PER_PAGE,
                       "sortBy": "startDate", "sortDirection": -1},
    }
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers=HEADERS, method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)["data"]
        except Exception as e:  # retry twice, then give up
            if attempt == 2:
                raise
            print(f"page {page}: {e}; retrying", file=sys.stderr)
            time.sleep(10)


def main():
    jobs, total, page = [], None, 0
    while page < MAX_PAGES:
        data = fetch_page(page)
        batch = data.get("list") or []
        total = int(data.get("count") or 0) or total
        jobs.extend(batch)
        print(f"page {page}: {len(batch)} jobs (total reported: {total})")
        if not batch or (total and len(jobs) >= total):
            break
        page += 1
        time.sleep(1)

    # Never overwrite a good file with an empty one
    if not jobs:
        sys.exit("No jobs returned; keeping the previous file.")

    seen, unique = set(), []
    for j in jobs:
        if j.get("jobId") not in seen:
            seen.add(j.get("jobId"))
            j.pop("_id", None)
            unique.append(j)

    out = {
        "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(unique),
        "list": unique,
    }
    with open("un_careers.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"Saved {len(unique)} jobs.")


if __name__ == "__main__":
    main()
