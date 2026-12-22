"""Copy the full text of open posts from UNHCR, WFP, FAO, IFAD, UNDP and IOM.

Run daily by GitHub Actions. This script only copies text. It does not judge
or filter posts: Massimo's UN job agent reads them. Result: agencies.json
"""
import html
import http.cookiejar
import json
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

UA = "Mozilla/5.0 (compatible; un-careers-feed; personal job board)"
opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


LIMIT = 420  # seconds allowed for each agency
OLD = {}  # posts already copied on earlier days, by id


def get(url, body=None, headers=None, tries=2):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    for n in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with opener.open(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if n == tries - 1:
                raise
            time.sleep(3)


def text(s):
    s = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", s or "")
    s = re.sub(r"(?i)<br\s*/?>|</(p|li|div|tr|h\d|ul|ol)>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s)).replace("\xa0", " ")
    s = re.sub(r"[ \t\r]+", " ", s)
    return re.sub(r"\s*\n\s*", "\n", s).strip()


def details(posts, load, notes):
    """Copy the text of each new post; reuse text copied on earlier days."""
    end = time.time() + LIMIT

    def one(p):
        known = OLD.get(p["id"])
        if known and len(known.get("text", "")) >= 300 and known.get("title") == p["title"]:
            for k, v in known.items():
                if k != "location" or not p.get(k):
                    p[k] = v
            return
        p.setdefault("text", "")
        if time.time() > end:
            notes.append(f"{p['id']}: no time left, will retry tomorrow")
            return
        try:
            load(p)
        except Exception as e:
            notes.append(f"{p['id']}: {e}")
        time.sleep(0.3)

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one, posts))
    return posts


def workday(agency, tenant, site, notes):
    base = f"https://{tenant}.wd3.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    posts, offset, total = [], 0, None
    end = time.time() + LIMIT
    while (total is None or offset < total) and time.time() < end:
        d = json.loads(get(api + "/jobs", {"appliedFacets": {}, "limit": 20,
                                          "offset": offset, "searchText": ""}))
        total = total or d.get("total", 0)
        batch = d.get("jobPostings") or []
        if not batch:
            break
        for j in batch:
            path = j.get("externalPath")
            if path:
                posts.append({"id": "", "agency": agency, "title": j.get("title", ""),
                              "url": f"{base}/{site}{path}", "_path": path,
                              "location": j.get("locationsText", ""),
                              "extra": j.get("bulletFields") or []})
                posts[-1]["id"] = f"{agency}-{path.rsplit('_', 1)[-1]}"
        offset += 20

    def load(p):
        i = json.loads(get(api + p.pop("_path")))["jobPostingInfo"]
        p["text"] = text(i.get("jobDescription"))
        p["deadline"] = i.get("endDate") or ""
        p["posted"] = i.get("startDate") or ""
        p["location"] = i.get("location") or p["location"]
        p["contract"] = i.get("timeType") or ""
    return details(posts, load, notes), total


def oracle(agency, host, site, notes):
    api = f"https://{host}/hcmRestApi/resources/latest/"
    posts, offset, total = [], 0, None
    end = time.time() + LIMIT
    while (total is None or offset < total) and time.time() < end:
        d = json.loads(get(
            api + "recruitingCEJobRequisitions?onlyData=true"
            "&expand=requisitionList.secondaryLocations"
            f"&finder=findReqs;siteNumber={site},limit=25,offset={offset},"
            "sortBy=POSTING_DATES_DESC"))["items"][0]
        total = total or d.get("TotalJobsCount", 0)
        batch = d.get("requisitionList") or []
        if not batch:
            break
        for j in batch:
            posts.append({"id": f"{agency}-{j['Id']}", "agency": agency, "_id": j["Id"],
                          "title": j.get("Title", ""),
                          "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                          "location": j.get("PrimaryLocation", ""),
                          "posted": j.get("PostedDate", "")})
        offset += len(batch)

    def load(p):
        q = urllib.parse.quote(f'"{p.pop("_id")}"')
        i = json.loads(get(
            api + "recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
            f"&finder=ById;Id={q},siteNumber={site}"))["items"][0]
        parts = [i.get(k) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr",
                                    "ExternalQualificationsStr", "CorporateDescriptionStr",
                                    "OrganizationDescriptionStr")]
        p["text"] = "\n\n".join(text(x) for x in parts if x)
        p["deadline"] = i.get("ExternalPostedEndDate") or ""
        p["contract"] = i.get("ContractType") or i.get("Category") or ""
        p["extra"] = [f"{f.get('Prompt')}: {f.get('Value')}"
                      for f in i.get("requisitionFlexFields") or [] if f.get("Value")]
    return details(posts, load, notes), total


def fao(notes):
    base = "https://jobs.fao.org/careersection"
    posts, total = [], None
    try:
        get(f"{base}/fao_external/jobsearch.ftl?lang=en")
        page = 1
        end = time.time() + LIMIT
        while (total is None or len(posts) < total) and time.time() < end:
            d = json.loads(get(
                f"{base}/rest/jobboard/searchjobs?lang=en&portal=8105120163",
                {"multilineEnabled": False,
                 "sortingSelection": {"sortBySelectionParam": "3", "ascendingSortingOrder": "false"},
                 "fieldData": {"fields": {"KEYWORD": "", "LOCATION": ""}, "valid": True},
                 "filterSelectionParam": {"searchFilterSelections": []},
                 "advancedSearchFiltersSelectionParam": {"searchFilterSelections": []},
                 "pageNo": page},
                {"tz": "GMT+01:00", "X-Requested-With": "XMLHttpRequest"}))
            total = int(d["pagingData"]["totalCount"])
            batch = d.get("requisitionList") or []
            if not batch:
                break
            for j in batch:
                n = j.get("contestNo") or j["jobId"]
                cols = [str(c) for c in j.get("column") or []]
                posts.append({"id": f"FAO-{n}", "agency": "FAO", "_n": n,
                              "title": cols[0] if cols else "", "extra": cols[1:]})
            page += 1
            time.sleep(0.5)
    except Exception as e:
        notes.append(f"full list failed ({e}); using the feed of newest posts")
        posts = []
        rss = get(f"{base}/feed/joblist.rss?lang=en&portal=8105120163"
                  "&searchtype=3&f=null&s=1%7CD&a=null&multiline=true")
        for it in re.findall(r"(?s)<item>(.*?)</item>", rss):
            m = re.search(r"job=(\w+)", html.unescape(it))
            t = re.search(r"(?s)<title>(.*?)</title>", it)
            if m:
                posts.append({"id": f"FAO-{m[1]}", "agency": "FAO", "_n": m[1],
                              "title": text(re.sub(r"<!\[CDATA\[|\]\]>", "", t[1])) if t else ""})
        total = len(posts)

    def load(p):
        n = p.pop("_n")
        p["url"] = f"{base}/fao_external/jobdetail.ftl?job={n}&lang=en"
        page = get(p["url"])
        m = re.search(r"(?s)fillList\('requisitionDescriptionInterface',\s*'descRequisition',\s*\[(.*?)\]\);", page)
        if m:
            vals = re.findall(r"(?s)'((?:[^'\\]|\\.)*)'", m[1])
            vals = [urllib.parse.unquote(re.sub(r"\\(.)", r"\1", v)).replace("!*!", "") for v in vals]
            p["text"] = "\n".join(t for t in map(text, vals) if t and t not in ("true", "false"))
        else:
            p["text"] = text(page)
            notes.append(f"{p['id']}: whole page copied")
    return details(posts, load, notes), total


def ifad(notes):
    feed = get("https://unvacancies.org/feed.xml?organization=ifad")
    posts = []
    for it in re.findall(r"(?s)<(?:item|entry)\b.*?</(?:item|entry)>", feed):
        link = re.search(r"https://unvacancies\.org/jobs/[^<\"'\s]+", it)
        t = re.search(r"(?s)<title[^>]*>(.*?)</title>", it)
        if link:
            slug = link[0].rsplit("/", 1)[-1]
            posts.append({"id": f"IFAD-{slug}", "agency": "IFAD", "url": link[0],
                          "title": text(re.sub(r"<!\[CDATA\[|\]\]>", "", t[1])) if t else ""})

    def load(p):
        page = get(p["url"])
        m = re.search(r"(?is)<main\b.*?</main>", page)
        p["text"] = text(m[0] if m else page)
    return details(posts, load, notes), len(posts)


SOURCES = {
    "UNHCR": lambda n: workday("UNHCR", "unhcr", "External", n),
    "WFP": lambda n: workday("WFP", "wfp", "job_openings", n),
    "UNDP": lambda n: oracle("UNDP", "estm.fa.em2.oraclecloud.com", "CX_1", n),
    "IOM": lambda n: oracle("IOM", "fa-evlj-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1001", n),
    "FAO": fao,
    "IFAD": ifad,
}


def main():
    try:
        with open("agencies.json", encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        old = {"status": {}, "list": []}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status, jobs = {}, []
    OLD.update({p["id"]: p for p in old["list"]})

    def agency(item):
        name, run = item
        notes, start = [], time.time()
        try:
            posts, total = run(notes)
            if not posts:
                raise RuntimeError("no posts returned")
            seen = {p["id"]: {k: v for k, v in p.items() if not k.startswith("_")} for p in posts}
            posts = list(seen.values())
            status[name] = {"ok": True, "fetched": now, "posts": len(posts), "reported": total,
                            "without_text": sum(1 for p in posts if len(p.get("text", "")) < 300),
                            "notes": notes[:5]}
        except Exception as e:  # keep yesterday's copy of this agency
            posts = [p for p in old["list"] if p["agency"] == name]
            before = old.get("status", {}).get(name, {}).get("fetched", "never")
            status[name] = {"ok": False, "fetched": before, "posts": len(posts),
                            "error": f"{type(e).__name__}: {e}"[:300], "notes": notes[:5]}
        status[name]["seconds"] = round(time.time() - start)
        print(name, status[name], flush=True)
        return posts

    with ThreadPoolExecutor(len(SOURCES)) as pool:
        for posts in pool.map(agency, SOURCES.items()):
            jobs += posts
    with open("agencies.json", "w", encoding="utf-8") as f:
        json.dump({"run": now, "count": len(jobs), "status": status, "list": jobs},
                  f, ensure_ascii=False)


if __name__ == "__main__":
    main()
"""Copy the full text of open posts from UNHCR, WFP, FAO, IFAD, UNDP and IOM.

Run daily by GitHub Actions. This script only copies text. It does not judge
or filter posts: Massimo's UN job agent reads them. Result: agencies.json
"""
import html
import http.cookiejar
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

UA = "Mozilla/5.0 (compatible; un-careers-feed; personal job board)"
opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def get(url, body=None, headers=None, tries=3):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    for n in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with opener.open(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if n == tries - 1:
                raise
            time.sleep(5)


def text(s):
    s = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", s or "")
    s = re.sub(r"(?i)<br\s*/?>|</(p|li|div|tr|h\d|ul|ol)>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s)).replace("\xa0", " ")
    s = re.sub(r"[ \t\r]+", " ", s)
    return re.sub(r"\s*\n\s*", "\n", s).strip()


def details(posts, load, notes):
    """Open each post; keep it even if its text could not be read."""
    for p in posts:
        try:
            load(p)
        except Exception as e:
            p.setdefault("text", "")
            notes.append(f"{p['id']}: {e}")
        time.sleep(0.4)
    return posts


def workday(agency, tenant, site, notes):
    base = f"https://{tenant}.wd3.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    posts, offset, total = [], 0, None
    while total is None or offset < total:
        d = json.loads(get(api + "/jobs", {"appliedFacets": {}, "limit": 20,
                                          "offset": offset, "searchText": ""}))
        total = total or d.get("total", 0)
        batch = d.get("jobPostings") or []
        if not batch:
            break
        for j in batch:
            path = j.get("externalPath")
            if path:
                posts.append({"id": "", "agency": agency, "title": j.get("title", ""),
                              "url": f"{base}/{site}{path}", "_path": path,
                              "location": j.get("locationsText", ""),
                              "extra": j.get("bulletFields") or []})
                posts[-1]["id"] = f"{agency}-{path.rsplit('_', 1)[-1]}"
        offset += 20

    def load(p):
        i = json.loads(get(api + p.pop("_path")))["jobPostingInfo"]
        p["text"] = text(i.get("jobDescription"))
        p["deadline"] = i.get("endDate") or ""
        p["posted"] = i.get("startDate") or ""
        p["location"] = i.get("location") or p["location"]
        p["contract"] = i.get("timeType") or ""
    return details(posts, load, notes), total


def oracle(agency, host, site, notes):
    api = f"https://{host}/hcmRestApi/resources/latest/"
    posts, offset, total = [], 0, None
    while total is None or offset < total:
        d = json.loads(get(
            api + "recruitingCEJobRequisitions?onlyData=true"
            "&expand=requisitionList.secondaryLocations"
            f"&finder=findReqs;siteNumber={site},limit=25,offset={offset},"
            "sortBy=POSTING_DATES_DESC"))["items"][0]
        total = total or d.get("TotalJobsCount", 0)
        batch = d.get("requisitionList") or []
        if not batch:
            break
        for j in batch:
            posts.append({"id": f"{agency}-{j['Id']}", "agency": agency, "_id": j["Id"],
                          "title": j.get("Title", ""),
                          "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                          "location": j.get("PrimaryLocation", ""),
                          "posted": j.get("PostedDate", "")})
        offset += len(batch)

    def load(p):
        q = urllib.parse.quote(f'"{p.pop("_id")}"')
        i = json.loads(get(
            api + "recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
            f"&finder=ById;Id={q},siteNumber={site}"))["items"][0]
        parts = [i.get(k) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr",
                                    "ExternalQualificationsStr", "CorporateDescriptionStr",
                                    "OrganizationDescriptionStr")]
        p["text"] = "\n\n".join(text(x) for x in parts if x)
        p["deadline"] = i.get("ExternalPostedEndDate") or ""
        p["contract"] = i.get("ContractType") or i.get("Category") or ""
        p["extra"] = [f"{f.get('Prompt')}: {f.get('Value')}"
                      for f in i.get("requisitionFlexFields") or [] if f.get("Value")]
    return details(posts, load, notes), total


def fao(notes):
    base = "https://jobs.fao.org/careersection"
    posts, total = [], None
    try:
        get(f"{base}/fao_external/jobsearch.ftl?lang=en")
        page = 1
        while total is None or len(posts) < total:
            d = json.loads(get(
                f"{base}/rest/jobboard/searchjobs?lang=en&portal=8105120163",
                {"multilineEnabled": False,
                 "sortingSelection": {"sortBySelectionParam": "3", "ascendingSortingOrder": "false"},
                 "fieldData": {"fields": {"KEYWORD": "", "LOCATION": ""}, "valid": True},
                 "filterSelectionParam": {"searchFilterSelections": []},
                 "advancedSearchFiltersSelectionParam": {"searchFilterSelections": []},
                 "pageNo": page},
                {"tz": "GMT+01:00", "X-Requested-With": "XMLHttpRequest"}))
            total = int(d["pagingData"]["totalCount"])
            batch = d.get("requisitionList") or []
            if not batch:
                break
            for j in batch:
                n = j.get("contestNo") or j["jobId"]
                cols = [str(c) for c in j.get("column") or []]
                posts.append({"id": f"FAO-{n}", "agency": "FAO", "_n": n,
                              "title": cols[0] if cols else "", "extra": cols[1:]})
            page += 1
            time.sleep(0.5)
    except Exception as e:
        notes.append(f"full list failed ({e}); using the feed of newest posts")
        posts = []
        rss = get(f"{base}/feed/joblist.rss?lang=en&portal=8105120163"
                  "&searchtype=3&f=null&s=1%7CD&a=null&multiline=true")
        for it in re.findall(r"(?s)<item>(.*?)</item>", rss):
            m = re.search(r"job=(\w+)", html.unescape(it))
            t = re.search(r"(?s)<title>(.*?)</title>", it)
            if m:
                posts.append({"id": f"FAO-{m[1]}", "agency": "FAO", "_n": m[1],
                              "title": text(re.sub(r"<!\[CDATA\[|\]\]>", "", t[1])) if t else ""})
        total = len(posts)

    def load(p):
        n = p.pop("_n")
        p["url"] = f"{base}/fao_external/jobdetail.ftl?job={n}&lang=en"
        page = get(p["url"])
        m = re.search(r"(?s)fillList\('requisitionDescriptionInterface',\s*'descRequisition',\s*\[(.*?)\]\);", page)
        if m:
            vals = re.findall(r"(?s)'((?:[^'\\]|\\.)*)'", m[1])
            vals = [urllib.parse.unquote(re.sub(r"\\(.)", r"\1", v)).replace("!*!", "") for v in vals]
            p["text"] = "\n".join(t for t in map(text, vals) if t and t not in ("true", "false"))
        else:
            p["text"] = text(page)
            notes.append(f"{p['id']}: whole page copied")
    return details(posts, load, notes), total


def ifad(notes):
    feed = get("https://unvacancies.org/feed.xml?organization=ifad")
    posts = []
    for it in re.findall(r"(?s)<(?:item|entry)\b.*?</(?:item|entry)>", feed):
        link = re.search(r"https://unvacancies\.org/jobs/[^<\"'\s]+", it)
        t = re.search(r"(?s)<title[^>]*>(.*?)</title>", it)
        if link:
            slug = link[0].rsplit("/", 1)[-1]
            posts.append({"id": f"IFAD-{slug}", "agency": "IFAD", "url": link[0],
                          "title": text(re.sub(r"<!\[CDATA\[|\]\]>", "", t[1])) if t else ""})

    def load(p):
        page = get(p["url"])
        m = re.search(r"(?is)<main\b.*?</main>", page)
        p["text"] = text(m[0] if m else page)
    return details(posts, load, notes), len(posts)


SOURCES = {
    "UNHCR": lambda n: workday("UNHCR", "unhcr", "External", n),
    "WFP": lambda n: workday("WFP", "wfp", "job_openings", n),
    "UNDP": lambda n: oracle("UNDP", "estm.fa.em2.oraclecloud.com", "CX_1", n),
    "IOM": lambda n: oracle("IOM", "fa-evlj-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1001", n),
    "FAO": fao,
    "IFAD": ifad,
}


def main():
    try:
        with open("agencies.json", encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        old = {"status": {}, "list": []}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status, jobs = {}, []
    for name, run in SOURCES.items():
        notes = []
        try:
            posts, total = run(notes)
            if not posts:
                raise RuntimeError("no posts returned")
            seen = {p["id"]: {k: v for k, v in p.items() if not k.startswith("_")} for p in posts}
            posts = list(seen.values())
            status[name] = {"ok": True, "fetched": now, "posts": len(posts), "reported": total,
                            "without_text": sum(1 for p in posts if len(p.get("text", "")) < 300),
                            "notes": notes[:5]}
        except Exception as e:  # keep yesterday's copy of this agency
            posts = [p for p in old["list"] if p["agency"] == name]
            before = old.get("status", {}).get(name, {}).get("fetched", "never")
            status[name] = {"ok": False, "fetched": before, "posts": len(posts),
                            "error": f"{type(e).__name__}: {e}"[:300], "notes": notes[:5]}
        jobs += posts
        print(name, status[name])
    with open("agencies.json", "w", encoding="utf-8") as f:
        json.dump({"run": now, "count": len(jobs), "status": status, "list": jobs},
                  f, ensure_ascii=False)


if __name__ == "__main__":
    main()
