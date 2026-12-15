import os
import csv
import json
import time
import socket
import calendar
import hashlib
import urllib.parse
from datetime import datetime, timedelta, timezone
import feedparser

socket.setdefaulttimeout(30)

# news that is not about one company but can move many holdings
MACRO_FEEDS = [
    {"symbol": "MACRO", "keywords": ["RBI repo rate", "RBI monetary policy", "RBI MPC", "India inflation", "India GDP"]},
    {"symbol": "MACRO", "keywords": ["Union Budget", "GST Council", "India trade deal", "India US trade", "US tariffs India"]},
    {"symbol": "MACRO", "keywords": ["Federal Reserve rate", "crude oil prices", "rupee against dollar", "SEBI new rules"]},
]


def load_portfolio(path=None):
    # my_portfolio.csv has real holdings and is not in git, portfolio.csv is the sample
    if path is None:
        path = "portfolio.csv"
        if os.path.exists("my_portfolio.csv"):
            path = "my_portfolio.csv"
    holdings = []
    f = open(path, newline="", encoding="utf-8")
    for row in csv.DictReader(f):
        kw = []
        for k in row["keywords"].split(";"):
            if k.strip() != "":
                kw.append(k.strip())
        qty = float(row["qty"])
        price = float(row["avg_price"])
        holdings.append({
            "symbol": row["symbol"].strip(),
            "name": row["name"].strip(),
            "qty": qty,
            "value": qty * price,
            "keywords": kw,
        })
    f.close()

    total = 0
    for h in holdings:
        total += h["value"]
    for h in holdings:
        h["weight"] = h["value"] / total
    return holdings


def make_id(title):
    t = title.lower().strip()
    return hashlib.md5(t.encode()).hexdigest()


def split_source(title):
    # google news titles look like "Headline text - Source Name"
    if " - " in title:
        idx = title.rfind(" - ")
        return title[:idx].strip(), title[idx + 3:].strip()
    return title.strip(), ""


def get_feed(query):
    url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(query) + "&hl=en-IN&gl=IN&ceid=IN:en"
    for attempt in range(3):
        time.sleep(1 + attempt * 3)
        try:
            feed = feedparser.parse(url)
        except Exception:
            continue
        # error and block pages are not rss, so version is empty. a real feed with 0 news still has it
        if feed.get("version"):
            return feed.entries
    return None


def fetch_news(h, days=1):
    words = ""
    for k in h["keywords"]:
        if words != "":
            words += " OR "
        words += '"' + k + '"'

    queries = [words + " when:1d"]
    if days > 1:
        # google gives max 100 results per search, so older days are fetched one by one
        # its days start at midnight US pacific time
        today = (datetime.now(timezone.utc) - timedelta(hours=8)).date()
        for d in range(1, days + 1):
            queries.append(words + " after:" + str(today - timedelta(days=d)) + " before:" + str(today - timedelta(days=d - 1)))

    res = []
    failed = 0
    for q in queries:
        entries = get_feed(q)
        if entries is None:
            if os.getenv("GITHUB_ACTIONS") != "true":
                print("  feed failed:", h["symbol"], "-", q)
            failed += 1
            continue
        for e in entries:
            title, source = split_source(e.get("title", ""))
            if title == "":
                continue
            t = 0
            if e.get("published_parsed"):
                t = calendar.timegm(e.published_parsed)
            res.append({
                "id": make_id(title),
                "symbol": h["symbol"],
                "title": title,
                "source": source,
                "link": e.get("link", ""),
                "published": e.get("published", ""),
                "time": t,
            })
    return res, failed


def search_titles(query, days=45):
    # second search is for estimates, they come in different articles than the result
    res = []
    for q in [query, query + " expected estimate"]:
        entries = get_feed(q + " when:" + str(days) + "d")
        if entries is None:
            continue
        for e in entries[:30]:
            line = e.get("title", "") + " (" + e.get("published", "")[5:16] + ")"
            if line not in res:
                res.append(line)
    return res


def load_sample_news(path="sample_news.json"):
    f = open(path, encoding="utf-8")
    data = json.load(f)
    f.close()
    res = []
    for n in data:
        n["id"] = make_id(n["title"])
        res.append(n)
    return res
