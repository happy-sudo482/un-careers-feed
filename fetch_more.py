"""Copy the full text of open posts from the other UN organisations.

Works like fetch_agencies.py: it only copies text, it does not judge posts.
Result: more.json, with the same fields as agencies.json.
"""
import html
import json
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import fetch_agencies as fa
from fetch_agencies import details, get, oracle, text, vacancy_page

ORACLE = "estm.fa.em2.oraclecloud.com"
LIST = "https://unvacancies.org"


def tag(raw, name):
    m = re.search(rf"(?is)<{name}\b[^>]*>(.*?)</{name}>", raw)
    return re.sub(r"<!\[CDATA\[|\]\]>", "", m[1]) if m else ""


def taleo(agency, host, section, portal, code, notes):
    """WHO and IAEA: the full list, or the feed of newest posts if it fails."""
    base = f"https://{host}/careersection"
    posts, total = [], None
    try:
        get(f"{base}/{section}/jobsearch.ftl?lang=en")
        page, end = 1, time.time() + fa.LIMIT
        while (total is None or len(posts) < total) and time.time() < end:
            d = json.loads(get(
                f"{base}/rest/jobboard/searchjobs?lang=en&portal={portal}",
                {"multilineEnabled": True,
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
                cols = [str(c) for c in j.get("column") or []]
                posts.append({"id": "", "agency": agency, "_n": j.get("contestNo") or j["jobId"],
                              "title": cols[0] if cols else "", "extra": cols[1:]})
            page += 1
            time.sleep(0.5)
        if not posts:
            raise RuntimeError("empty list")
    except Exception as e:
        notes.append(f"full list failed ({e}); using the feed of newest posts")
        rss = get(f"{base}/feed/joblist.rss?lang=en&portal={portal}"
                  f"&searchtype=3&f=null&s={code}%7CD&a=null&multiline=true")
        posts = [{"id": "", "agency": agency, "_n": m[1], "title": text(tag(it, "title"))}
                 for it in re.findall(r"(?s)<item\b.*?</item>", rss)
                 for m in [re.search(r"job=(\w+)", html.unescape(it))] if m]
        total = len(posts)
    for p in posts:
        p["id"] = f"{agency}-{p['_n']}"

    def load(p):
        p["url"] = f"{base}/{section}/jobdetail.ftl?job={urllib.parse.quote(p.pop('_n'), safe='')}&lang=en"
        page = get(p["url"])
        m = re.search(r"(?s)fillList\('requisitionDescriptionInterface',\s*'descRequisition',\s*\[(.*?)\]\);", page)
        h = re.search(r"(?s)(?:id|name)=\"initialHistory\"[^>]*value=\"([^\"]*)\"", page)
        if m:
            vals = [re.sub(r"\\(.)", r"\1", v) for v in re.findall(r"(?s)'((?:[^'\\]|\\.)*)'", m[1])]
        elif h:
            vals = html.unescape(h[1]).split("!|!")
        else:
            vals = []
        vals = [re.sub(r"\\(.)", r"\1", urllib.parse.unquote(v)).replace("!*!", " ") for v in vals]
        p["text"] = "\n".join(t for t in map(text, vals) if t and t not in ("true", "false"))
        if len(p["text"]) < 300:
            p["text"] = text(page)
    return details(posts, load, notes), total


def unicef(notes):
    urls = sorted(set(re.findall(r"<loc>\s*(https://jobs\.unicef\.org/[^<]*/jobs/[^/<\s]+|https://jobs\.unicef\.org/jobs/[^/<\s]+)/?\s*</loc>",
                                 get("https://jobs.unicef.org/sitemap.xml"))))
    # The site shows about ten full posts a day, then empty pages. So read the
    # text on the public list when it is there, and ask the site for the others
    # until the first empty page. Texts already copied are kept.
    flat = lambda s: re.sub(r"[^a-z0-9]", "", urllib.parse.unquote(s).lower())
    pages = sorted(((flat(x.rsplit("-F-", 1)[0]), x) for x in public_items(["unicef"], notes)
                    if "-F-" in x), key=lambda m: -len(m[0]))
    state = {"stop": False}
    local = re.compile(r"-g-?s?-?\d|-no-?[1-4a-d]-|national", re.I)
    urls.sort(key=lambda u: bool(local.search(u)))
    posts = [{"id": "UNICEF-" + u.rsplit("/", 1)[-1][-90:], "agency": "UNICEF", "url": u,
              "title": u.rsplit("/", 1)[-1].replace("-", " ")} for u in urls]

    def load(p):
        name = flat(p["url"].rsplit("/", 1)[-1])
        x = next((x for start, x in pages if len(start) > 12 and name.startswith(start)), None)
        x = x or next((x for _, x in pages if x.rsplit("-", 1)[-1] in name), None)
        if x:
            p["text"] = vacancy_page(f"{LIST}/jobs/{x}")
            p["text_from"] = f"{LIST}/jobs/{x}"
            return
        if state["stop"]:
            raise RuntimeError("text not available today")
        time.sleep(5)  # the pause that the site asks for
        page = get(p["url"])
        for raw in re.findall(r"(?is)<script[^>]*ld\+json[^>]*>(.*?)</script>", page):
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            data = data.get("@graph", data) if isinstance(data, dict) else data
            for j in data if isinstance(data, list) else [data]:
                if isinstance(j, dict) and "JobPosting" in str(j.get("@type")):
                    p["text"] = text(j.get("title", "")) + "\n" + text(html.unescape(j.get("description") or ""))
                    p["posted"] = j.get("datePosted") or ""
                    p["contract"] = str(j.get("employmentType") or "")
                    p["location"] = text(json.dumps(j.get("jobLocation"), ensure_ascii=False))[:300]
        if len(p.get("text", "")) < 300:
            p["text"] = text(page)
        if len(p["text"]) < 300:
            state["stop"] = True
            raise RuntimeError("the site stopped showing posts for today")
    return details(posts, load, notes, 1, 0.5, 1200), len(urls)


def avature(agency, base, notes):
    """UNOPS and the Council of Europe."""
    posts, seen, offset, end = [], set(), 0, time.time() + 300
    while time.time() < end:
        page = get(f"{base}/SearchJobs/?jobRecordsPerPage=6&jobOffset={offset}")
        new = [m for m in re.findall(r"JobDetail/([^\"'?#\s<>/]+)/(\d+)", page) if m[1] not in seen]
        for name, n in new:
            if n not in seen:
                seen.add(n)
                posts.append({"id": f"{agency}-{n}", "agency": agency, "url": f"{base}/JobDetail/{name}/{n}",
                              "title": urllib.parse.unquote(name).replace("-", " ")})
        if not new:
            break
        offset = len(seen)
        time.sleep(0.3)

    def load(p):
        page = get(p["url"])
        m = re.search(r"(?is)<main\b.*?</main>", page)
        p["text"] = text(m[0] if m else page)
    return details(posts, load, notes), len(posts)


def ctbto(notes):
    host = "https://career2.successfactors.eu/career?company=ctbtoprepa"
    xml = get(host + "&career_ns=job_listing_summary&resultType=XML")
    posts = []
    for raw in re.findall(r"(?s)<Job>.*?</Job>", xml):
        n = text(tag(raw, "ReqId"))
        if n:
            posts.append({"id": f"CTBTO-{n}", "agency": "CTBTO", "title": text(tag(raw, "JobTitle")),
                          "url": f"{host}&career_job_req_id={n}&career_ns=job_listing",
                          "location": "Vienna, Austria",
                          "text": text(html.unescape(tag(raw, "Job-Description")))})
    return posts, len(posts)


def public_items(codes, notes):
    """Posts of one organisation on the public list at unvacancies.org: {page: title}."""
    items = []
    for code in codes:
        url = f"{LIST}/feed.xml?organization={urllib.parse.quote(code)}&organization_scope=all"
        items = re.findall(r"(?is)<(?:item|entry)\b.*?</(?:item|entry)>", get(url))
        orgs = {tuple(re.findall(r"(?is)<category[^>]*>(.*?)</category>", i))[:1] for i in items}
        if not items or len(orgs) == 1:
            break
        items = None  # unknown code: the list answered with every organisation
    if items is None:
        raise RuntimeError("the public list does not know this organisation")
    if len(items) >= 50:  # the feed stops at 50: ask again for the levels that matter
        for extra in ("contract_type=internship", "contract_type=consultant", "grade=P-1", "grade=P-2"):
            more = re.findall(r"(?is)<(?:item|entry)\b.*?</(?:item|entry)>", get(f"{url}&{extra}"))
            items += [i for i in more if set(re.findall(r"(?is)<category[^>]*>(.*?)</category>", i)[:1])
                      == set(re.findall(r"(?is)<category[^>]*>(.*?)</category>", items[0])[:1])]
            time.sleep(0.5)
        notes.append("feed limited to the 50 newest, plus internships, consultancies, P-1 and P-2")
    found = {}
    for it in items:
        m = re.search(r"https://unvacancies\.org/jobs/([^<\"'?\s]+)", it)
        if m:
            found[m[1]] = text(tag(it, "title"))
    return found


def public_list(agency, codes, notes):
    """Organisations read entirely from the public list."""
    posts = [{"id": f"{agency}-{x[-90:]}", "agency": agency, "title": title, "url": f"{LIST}/jobs/{x}"}
             for x, title in public_items(codes, notes).items()]

    def load(p):
        p["text"] = vacancy_page(p["url"])
    return details(posts, load, notes, 1, 0.5, 900), len(posts)


SOURCES = {
    "UN Women": lambda n: oracle("UN Women", ORACLE, "CX_1001", n),
    "UNFPA": lambda n: oracle("UNFPA", ORACLE, "CX_2003", n),
    "WMO": lambda n: oracle("WMO", ORACLE, "CX_5001", n),
    "UNICEF": unicef,
    "WHO": lambda n: taleo("WHO", "careers.who.int", "ex", "101430233", 3, n),
    "IAEA": lambda n: taleo("IAEA", "iaea.taleo.net", "ex", "8105100373", 3, n),
    "UNOPS": lambda n: avature("UNOPS", "https://careers.unops.org/careersmarketplace", n),
    "Council of Europe": lambda n: avature("Council of Europe", "https://talents.coe.int/en_GB/careersmarketplace", n),
    "CTBTO": ctbto,
}
PUBLIC = {"UNFCCC": ["unfccc"], "OPCW": ["opcw"], "UNESCO": ["unesco"], "ILO": ["ilo"], "ITU": ["itu"],
          "UNIDO": ["unido"], "WIPO": ["wipo"], "UNITAR": ["unitar"], "UNU": ["unu"], "UNICC": ["unicc"],
          "UN Tourism": ["unwto", "untourism"], "PAHO": ["paho"], "IMF": ["imf"], "UNV": ["unv"],
          "World Bank": ["wbg", "wb", "worldbank", "World Bank", "World Bank Group"],
          "IMO": ["imo"], "UNAIDS": ["unaids"], "UNSSC": ["unssc"], "UNRISD": ["unrisd"],
          "ICAO": ["icao"], "OSCE": ["OSCE"], "ICRC": ["ICRC", "icrc"], "Norwegian Refugee Council": ["NRC", "nrc"],
          "Danish Refugee Council": ["DRC"], "Save the Children": ["SCI"], "Oxfam": ["OXFAM", "oxfam"],
          "International Rescue Committee": ["IRC", "irc"]}


def main():
    try:
        with open("more.json", encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        old = {"status": {}, "list": []}
    fa.OLD.update({p["id"]: p for p in old["list"]})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status = {}

    def agency(item):
        name, run = item
        notes, start = [], time.time()
        try:
            posts, total = run(notes)
            if not posts and name not in PUBLIC:
                raise RuntimeError("no posts returned")
            posts = list({p["id"]: {k: v for k, v in p.items() if not k.startswith("_")} for p in posts}.values())
            status[name] = {"ok": True, "fetched": now, "posts": len(posts), "reported": total,
                            "without_text": sum(len(p.get("text", "")) < 300 for p in posts), "notes": notes[:5]}
        except Exception as e:  # keep yesterday's copy of this organisation
            posts = [p for p in old["list"] if p["agency"] == name]
            before = old.get("status", {}).get(name, {}).get("fetched", "never")
            status[name] = {"ok": False, "fetched": before, "posts": len(posts),
                            "error": f"{type(e).__name__}: {e}"[:300], "notes": notes[:5]}
        status[name]["seconds"] = round(time.time() - start)
        print(name, status[name], flush=True)
        return posts

    def public(_):  # one organisation at a time, to go easy on the site
        return [p for name, codes in PUBLIC.items()
                for p in agency((name, lambda n, a=name, c=codes: public_list(a, c, n)))]

    jobs = []
    with ThreadPoolExecutor(len(SOURCES) + 1) as pool:
        rest = pool.submit(public, None)
        for posts in pool.map(agency, SOURCES.items()):
            jobs += posts
        jobs += rest.result()
    with open("more.json", "w", encoding="utf-8") as f:
        json.dump({"run": now, "count": len(jobs), "status": status, "list": jobs}, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
