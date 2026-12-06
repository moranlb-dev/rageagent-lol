#!/usr/bin/env python3
"""Collect public RSS headlines and record only strongly corroborated announcements."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
import json, re
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "watch-data.json"
START = datetime(2026, 11, 7, tzinfo=timezone.utc)
FEEDS = [
    ("ynet", "ynet.co.il", "https://www.ynet.co.il/Integration/StoryRss2.xml"),
    ("ynet", "ynet.co.il", "https://www.ynet.co.il/Integration/StoryRss1854.xml"),
    ("N12", "mako.co.il", "https://rcs.mako.co.il/rss/news-israel.xml"),
    ("ישראל היום", "israelhayom.co.il", "https://www.israelhayom.co.il/rss.xml"),
    ("זמן ישראל", "zman.co.il", "https://www.zman.co.il/feed/"),
]
NAME = r"(?:אייזנקוט|איזנקוט)"
EVENT = r"(?:עלה\s+ביד(?:י|ו|יו)|(?:להקים|להרכיב|הרכיב|הקים)\s+ממשל(?:ה|ת))"
COMPLETED = r"(?:הודיע|הודיע רשמית|הכריז|מסר|אישר)"
NO = re.compile(r"\?|(?:^|\s)(?:טרם|עדיין|אם|שאם|ואם|האם|הכחיש|הכחישה|שמועה|תכנן|אמור|צפוי|עשוי|ייתכן|יתכן|מתכוון|מתכנן|נערך|שוקל|רוצה|סיכוי|מנסה|מחר|יעד|אילו|בלי שהודיע|יכולה?|יוכל|עלול|לא|ידווח|יודיע|להודיע|יכריז|להכריז|יבקש|לבקש|ארכה|הארכה|משא ומתן|מותנה|הודעה צפויה)(?:\b|$)")
POS = [
    re.compile(NAME + r"\s+" + COMPLETED + r"[^?]{0,72}?" + EVENT),
    re.compile(r"(?:בית הנשיא|הנשיא|הרצוג)\s+" + COMPLETED + r"[^?]{0,65}?" + NAME + r"[^?]{0,42}?" + EVENT),
    re.compile(NAME + r"\s*[:：]\s*.{0,10}?עלה\s+בידי\s+(?:להרכיב|להקים)\s+ממשל(?:ה|ת)"),
    re.compile(r"עלה\s+בידי\s*[:：]\s*" + NAME + r"\s+" + COMPLETED + r"[^?]{0,45}?(?:לנשיא|להרצוג|הרכיב ממשל)"),
]
def clean(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", unescape(s or ""))).strip()

def parse_date(s):
    try:
        dt = parsedate_to_datetime(s)
    except (ValueError, TypeError):
        try:
            dt = datetime.fromisoformat(s)
        except (ValueError, TypeError):
            return None
    return dt.replace(tzinfo=dt.tzinfo or timezone.utc).astimezone(timezone.utc)

def article_link(s, domain):
    p = urlsplit(s)
    h = (p.hostname or "").lower()
    if p.scheme not in ("https", "http") or not (h == domain or h.endswith("." + domain)):
        return None
    keep_query = p.query if h.endswith("zman.co.il") and p.path == "/" else ""
    return urlunsplit(("https", p.netloc, p.path, keep_query, ""))

def strong(title):
    t = clean(title)
    return not NO.search(t) and any(p.search(t) for p in POS)

def parse_feed(xml, source, domain, now):
    root = ET.fromstring(xml)
    if root.tag not in {"rss", "feed", "{http://www.w3.org/2005/Atom}feed"}:
        raise ValueError("not a supported feed")
    rows = []
    for item in root.findall(".//item"):
        t = clean(item.findtext("title"))
        desc = clean(item.findtext("description"))
        if not re.search(NAME, t + " " + desc) or not re.search(r"עלה\s+ביד|ממשל|מנדט|קואליצי|ארכה", t + " " + desc):
            continue
        u = article_link(item.findtext("link") or "", domain)
        dt = parse_date(item.findtext("pubDate"))
        if not u or not dt or not START <= dt <= now:
            continue
        rows.append(dict(source=source, title=t, url=u, date=dt.isoformat()))
    return rows

def fetch_feed(args):
    source, domain, url, now = args
    try:
        req = Request(url, headers={"User-Agent": "RageAgent headline tracker/1.0", "Accept": "application/rss+xml, application/xml, text/xml"})
        with urlopen(req, timeout=12) as response:
            content = response.read(1_500_001)
            if len(content) > 1_500_000: raise ValueError("feed too large")
            return source, parse_feed(content, source, domain, now)
    except Exception as e:
        print(f"Unavailable: {source} ({type(e).__name__})")
        return source, None

def confirm(items, now):
    hits = {}
    for i in items:
        # The archive contains discovery sources; only independently fetched and
        # already recorded eligible publisher headlines can auto-confirm.
        if i.get("verifiedFeed") and strong(i["title"]):
            hits.setdefault(i["source"], i)
    if len(hits) < 2:
        return None
    return {"at": now.isoformat(), "sources": list(hits.values())}

def run():
    old = json.loads(DATA.read_text(encoding="utf-8"))
    if old.get("confirmed"):
        print("Confirmed already; leaving evidence in place.")
        return
    now = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=5) as pool:
        result = list(pool.map(fetch_feed, [(*f, now) for f in FEEDS]))
    sources = {s for s, rows in result if rows is not None}
    if not sources:
        raise SystemExit("No feed returned valid XML; preserve the last verified snapshot.")
    by_link = {x["url"]:x for x in old["articles"]}
    for _, rows in result:
        for x in rows or []:
            by_link[x["url"]] = dict(x, verifiedFeed=True)
    items = sorted(by_link.values(), key=lambda x: x.get("date", ""), reverse=True)
    result = {"checkedAt": now.isoformat(), "feedsChecked": sorted(sources),
              "confirmed": confirm(items, now), "articles": items[:30]}
    data = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    tmp = DATA.with_suffix(".tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(DATA)
    print(f"Read {len(sources)} publishers; {len(items)} relevant headlines; confirmed={bool(result['confirmed'])}")

if __name__ == "__main__":
    run()
