"""Copy the full text of open posts from EU institutions, think tanks and NGOs in Europe.

Works like fetch_agencies.py: it only copies text, it does not judge posts.
Before reading a site it reads the site's robots.txt, and it leaves out every
site that does not want AI tools. Result: eu.json, same fields as agencies.json.
"""
import hashlib
import html
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import fetch_agencies as fa
from fetch_agencies import details, text

AI = ["ClaudeBot", "Claude-User", "Claude-SearchBot", "Claude-Web", "anthropic-ai", "un-careers-feed"]
RULES = {}


class Blocked(Exception):
    """The site does not want to be read this way."""


def allowed(url):
    host = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
    if host not in RULES:
        rules = urllib.robotparser.RobotFileParser()
        try:
            raw = fa.get(host + "/robots.txt")
            if re.search(r"(?i)<html", raw[:500]):
                raw = ""  # no robots.txt: the site answers with a normal page
        except urllib.error.HTTPError as e:
            if e.code not in (404, 410):
                raise Blocked(f"{host} refused to show its access rules ({e.code})")
            raw = ""
        rules.parse(raw.splitlines())
        RULES[host] = (rules, bool(re.search(r"(?i)ai-input\s*=\s*no", raw)))
    rules, no_ai = RULES[host]
    if no_ai or not all(rules.can_fetch(name, url) for name in AI):
        raise Blocked(f"{host} does not allow AI tools here")


def get(url):
    allowed(url)
    return fa.get(url)


def pdf(url):
    from pypdf import PdfReader
    allowed(url)
    req = urllib.request.Request(url, headers={"User-Agent": fa.UA})
    with fa.opener.open(req, timeout=30) as r:
        data = r.read(15_000_000)
    pages = PdfReader(io.BytesIO(data)).pages
    return re.sub(r"[ \t]+", " ", "\n".join(p.extract_text() or "" for p in pages[:15])).strip()


def main_text(page):
    m = re.search(r"(?is)<main\b.*</main>", page)
    body = m[0] if m and len(text(m[0])) > 200 else page
    return text(re.sub(r"(?is)<(nav|footer|header|form|svg)\b.*?</\1>", " ", body))


def eu_careers(notes):
    base, posts, total = "https://eu-careers.europa.eu", {}, None
    for n in range(40):
        page = get(f"{base}/jobs_en?page={n}")
        total = total or next((int(x) for x in re.findall(r"Jobs\s*\(\s*(\d+)\s*\)", text(page))), None)
        found = re.findall(r'(?is)<div class="eujmp-vacancy-result">(.*?)</div>', page)
        for b in found:
            m = re.search(r'(?is)href="([^"]+)"[^>]*vacancy-result__title"[^>]*>(.*?)</a>', b)
            if m:
                labels = [text(x) for x in re.findall(r"(?is)<li>(.*?)</li>", b)]
                when = re.search(r'datetime="([^"]+)"', b)
                posts[m[1]] = {"id": "EU-" + m[1].rsplit("/", 1)[-1], "agency": labels[0] if labels else "EU",
                               "title": text(m[2]), "url": urllib.parse.urljoin(base, m[1]),
                               "deadline": when[1] if when else "", "extra": labels[1:]}
        if not found:
            break
        time.sleep(1)

    def load(p):
        page = get(p["url"])
        parts = [main_text(page)]
        files = re.findall(r'(?is)href="(/document/download/[^"]+)"', page)
        form = re.compile(r"(?i)form\b|application|[ _-]AF\b|privacy|declaration")
        files = [f for f in dict.fromkeys(files) if not form.search(urllib.parse.unquote(f.split("filename=")[-1]))]
        for f in files[:2]:
            try:
                parts.append(pdf(base + html.unescape(f).replace(" ", "%20")))
            except Blocked:
                raise
            except Exception as e:
                parts.append(f"[PDF not readable: {e}]")
        links = re.findall(r'href="(https?://[^"]+)"', "".join(re.findall(r"(?is)<main\b.*</main>", page)))
        parts.append("Links: " + " ".join(x for x in dict.fromkeys(links) if "europa.eu/jobs" not in x)[:600])
        p["text"] = "\n".join(parts)
    return details(list(posts.values()), load, notes, 2, 1, 900), total or len(posts)


def eu_bubble(notes):
    base = "https://eububblejobs.com"
    urls = list(dict.fromkeys(re.findall(r"<loc>\s*(https://eububblejobs\.com/job/[^<\s]+)", get(base + "/sitemap.xml"))))
    posts = [{"id": "EUB-" + u.rstrip("/").rsplit("/", 1)[-1], "agency": "EU Bubble Jobs",
              "title": u.rstrip("/").rsplit("/", 1)[-1].replace("-", " "), "url": u} for u in urls]

    def load(p):
        page = get(p["url"])
        p["text"] = text(page)
        link = re.search(r'href="(https?://[^"]+)[^"]*utm_source=eububblejobs', page)
        if link:
            p["text"] += "\nApply at: " + html.unescape(link[1]).rstrip("?&")
    return details(posts, load, notes, 2, 1, 900), len(urls)


WORDS = re.compile(r"(?i)vacanc|career|\bjobs?\b|/jobs?/|intern(ship)?s?\b|trainee|recruit|work.(with|for).us|join.(us|our.team)"
                   r"|lavora|tiroc|\bstage\b|opportunit|stellen|karriere|praktik|officer|assistant|researcher|coordinator|consultan")
START = re.compile(r"(?i)vacanc|career|\bjobs?\b|work.(with|for).us|join.our.team|lavora.con|recruitment|stellen|karriere|opportunities")
SKIP = re.compile(r"(?i)mailto:|tel:|javascript:|linkedin|twitter|x\.com/|facebook|instagram|youtube|privacy|cookie|login|log-in|signin"
                  r"|/tag/|/author/|/news/|/events?/|/publications?/|/research/|\.(jpg|png|svg|zip|docx?)\b")


def links(page, url):
    out = {}
    for href, label in re.findall(r"(?is)<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", page):
        full = urllib.parse.urljoin(url, html.unescape(href.strip())).split("#")[0].replace(" ", "%20")
        if full.startswith("http") and not SKIP.search(full):
            out.setdefault(full, " ".join(text(label).split())[:150])
    return out


def site(agency, start, notes):
    """An organisation's own vacancies page, and the vacancies it links to."""
    page = get(start)
    if urllib.parse.urlsplit(start).path.strip("/") in ("", "en", "en-us"):  # homepage: look for the vacancies page
        found = [u for u, label in links(page, start).items() if START.search(label) or START.search(urllib.parse.urlsplit(u).path)]
        if not found:
            raise RuntimeError("no vacancies page found")
        start = sorted(found, key=len)[0]
        page = get(start)
    host = urllib.parse.urlsplit(start).netloc
    posts = []
    if "teamtailor" in page:
        feed = get(f"https://{host}/jobs.rss")
        for it in re.findall(r"(?is)<item\b.*?</item>", feed):
            part = lambda t: re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"(?is)<{t}>(.*?)</{t}>", it) or ["", ""])[1])
            posts.append({"url": html.unescape(part("link")).strip(), "title": text(html.unescape(part("title"))),
                          "text": text(html.unescape(part("description"))), "posted": part("pubDate"),
                          "location": text(" ".join(re.findall(r"(?is)<tt:(?:city|country)>(.*?)</tt:", it)))})
        total = len(posts)
    else:
        body = re.sub(r"(?is)<(nav|footer|header)\b.*?</\1>", " ", page)
        root = start.rstrip("/") + "/"
        near = host.split(".")[-2]
        for u, label in links(body, start).items():
            if u.rstrip("/") + "/" == root or not label:
                continue
            inside = u.startswith(root) or near in urllib.parse.urlsplit(u).netloc or re.search(r"\.pdf|/jobs?/", u)
            if inside and (u.startswith(root) or WORDS.search(label) or WORDS.search(u)):
                posts.append({"url": u, "title": label})
        total = len(posts)
        posts = posts[:20]

    def load(p):
        u = p["url"]
        if re.search(r"(?i)\.pdf(\?|$)", u):
            p["text"] = pdf(u)
        else:
            p["text"] = main_text(get(u))
    for p in posts:
        p["agency"] = agency
        p["id"] = f"{agency}-{hashlib.md5(p['url'].encode()).hexdigest()[:10]}"
        if len(p.get("text", "")) >= 300:
            fa.OLD[p["id"]] = dict(p)
    details(posts, load, notes, 1, 1, 120)
    body = main_text(page)
    mark = hashlib.md5(re.sub(r"[\W\d_]", "", body).encode()).hexdigest()[:10]
    posts.append({"id": f"{agency}-page-{mark}", "agency": agency, "title": f"Vacancies page of {agency}",
                  "url": start, "text": body, "extra": ["list page: may name several jobs or none"]})
    return posts, total


SITES = {
    "Bruegel": "https://www.bruegel.org/careers",
    "CEPS": "https://www.ceps.eu/about-ceps/career-opportunities/",
    "European Policy Centre": "https://www.epc.eu/vacancies/",
    "ECFR": "https://ecfr.eu/jobs/",
    "Crisis Group": "https://jobs.crisisgroup.org/jobs",
    "SIPRI": "https://www.sipri.org/about/vacancies",
    "EPLO": "https://eplo.org/vacancies/",
    "IAI": "https://lavoro.iai.it/en-GB/jobs",
    "ISPI": "https://www.ispionline.it/en",
    "European Institute of Peace": "https://www.vacancies.eip.org/jobs",
    "EUISS": "https://www.iss.europa.eu/",
    "International IDEA": "https://www.idea.int/",
    "IDLO": "https://www.idlo.int/",
    "IFRC": "https://www.ifrc.org/",
    "NATO": "https://www.nato.int/",
    "Clingendael": "https://www.clingendael.org/",
    "Chatham House": "https://www.chathamhouse.org/",
    "SWP": "https://www.swp-berlin.org/en",
    "DGAP": "https://dgap.org/en",
    "GPPi": "https://gppi.net/",
    "ODI Global": "https://odi.org/en/",
    "PRIO": "https://www.prio.org/",
    "European University Institute": "https://www.eui.eu/",
    "Egmont Institute": "https://www.egmontinstitute.be/",
    "CIDOB": "https://www.cidob.org/en",
    "Friends of Europe": "https://www.friendsofeurope.org/",
    "Human Rights Watch": "https://www.hrw.org/",
    "Amnesty EU": "https://www.amnesty.eu/",
    "FIDH": "https://www.fidh.org/en/",
    "CONCORD": "https://concordeurope.org/",
    "VOICE": "https://voiceeu.org/",
    "ECRE": "https://ecre.org/",
    "PICUM": "https://picum.org/",
    "Caritas Europa": "https://www.caritas.eu/",
    "Slow Food": "https://www.slowfood.com/",
    "HD Centre": "https://hdcentre.org/",
    "swisspeace": "https://www.swisspeace.ch/en",
    "Berghof Foundation": "https://berghof-foundation.org/",
    "CMI": "https://cmi.fi/",
    "Interpeace": "https://www.interpeace.org/",
    "Saferworld": "https://www.saferworldglobal.org/",
    "International Alert": "https://www.international-alert.org/",
    "PAX": "https://paxforpeace.nl/",
    "Geneva Academy": "https://www.geneva-academy.ch/",
    "GCSP": "https://www.gcsp.ch/",
    "DCAF": "https://www.dcaf.ch/",
    "ICAN": "https://www.icanw.org/",
    "Small Arms Survey": "https://www.smallarmssurvey.org/",
}
SOURCES = {"EU Careers": eu_careers, "EU Bubble Jobs": eu_bubble}
SOURCES.update({name: (lambda n, a=name, u=start: site(a, u, n)) for name, start in SITES.items()})


def main():
    try:
        with open("eu.json", encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        old = {"status": {}, "list": []}
    for p in old["list"]:
        p.setdefault("source", "")
        fa.OLD[p["id"]] = p
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status = {}

    def source(item):
        name, run = item
        notes, start = [], time.time()
        try:
            posts, total = run(notes)
            posts = list({p["id"]: p for p in posts}.values())
            status[name] = {"ok": True, "fetched": now, "posts": len(posts), "reported": total,
                            "without_text": sum(len(p.get("text", "")) < 300 for p in posts), "notes": notes[:5]}
        except Exception as e:
            blocked = isinstance(e, Blocked)
            posts = [] if blocked else [p for p in old["list"] if p["source"] == name]
            before = old.get("status", {}).get(name, {}).get("fetched", "never")
            status[name] = {"ok": False, "blocked": blocked, "fetched": before, "posts": len(posts),
                            "error": f"{type(e).__name__}: {e}"[:300], "notes": notes[:5]}
        status[name]["seconds"] = round(time.time() - start)
        print(name, status[name], flush=True)
        return [dict(p, source=name) for p in posts]

    jobs = []
    with ThreadPoolExecutor(8) as pool:
        for posts in pool.map(source, SOURCES.items()):
            jobs += posts
    with open("eu.json", "w", encoding="utf-8") as f:
        json.dump({"run": now, "count": len(jobs), "status": status, "list": jobs}, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
