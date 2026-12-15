import os
import shutil
import sys
import time
from dotenv import load_dotenv

import news
import store
import screen
import mailer

load_dotenv()

MIN_IMPACT = int(os.getenv("MIN_IMPACT", "6"))
HIGH_IMPACT = int(os.getenv("HIGH_IMPACT", "8"))
# these are always alerted once, whatever their impact is
RELEASES = ["cpi", "rbi", "budget"]
BATCH_SIZE = 25
MAX_DAYS = 7
# actions logs of a public repo can be read by anyone, so names are printed only on own machine
SHOW_NAMES = os.getenv("GITHUB_ACTIONS") != "true"


def open_db(sample, dry):
    if not dry:
        return store.connect()
    # dry run works on a copy, so alerts.db is never changed by it
    # samples keep using the same copy, the followup file needs events of the first one
    if not sample:
        if os.path.exists("alerts.db"):
            shutil.copy("alerts.db", "dry_run.db")
        elif os.path.exists("dry_run.db"):
            os.remove("dry_run.db")
    return store.connect("dry_run.db")


def days_to_fetch(con):
    # go back to the last clean run, so weekends and failed runs are covered
    last = store.get_last_run(con)
    if last is None:
        return 1
    hours = (time.time() - last) / 3600
    if hours <= 24:
        return 1
    return min(int(hours / 24) + 1, MAX_DAYS)


def collect_news(con, holdings, sample):
    failed = 0
    if sample:
        items = news.load_sample_news(sample)
    else:
        items = []
        days = days_to_fetch(con)
        for h in holdings + news.MACRO_FEEDS:
            res, f = news.fetch_news(h, days)
            items += res
            failed += f

    # same headline can come from many feeds, keep it once with all its symbols
    pool = {}
    for n in items:
        if n["id"] not in pool:
            n["symbols"] = []
            pool[n["id"]] = n
        if n["symbol"] not in pool[n["id"]]["symbols"]:
            pool[n["id"]]["symbols"].append(n["symbol"])
    res = list(pool.values())
    # oldest first, so updates of an event come in the right order
    res.sort(key=lambda n: n.get("time", 0))
    return res, failed


def get_comparison(r):
    # expected, previous and year-ago numbers. the alert still goes without it if this fails
    if not r.get("search"):
        return None
    try:
        titles = news.search_titles(r["search"])
        if len(titles) == 0:
            return None
        return screen.compare_numbers(r, titles)
    except Exception as e:
        print("  comparison failed:", type(e).__name__)
        return None


def process_headline(con, holdings, n, s, alerts, stats, mock, all_news):
    maybe_release = s.get("release") is True
    if not maybe_release and (not s["relevant"] or s["impact"] < MIN_IMPACT):
        return None
    stats["passed_screen"] += 1

    # step 2: is it a new event or one we already track?
    events = store.open_events(con)
    r = screen.identify_event(n, events, s["type"], mock, all_news)
    # headline only names a topic, there is nothing to tell
    if r.get("has_fact") is False:
        return None

    # inflation number, RBI policy or budget, first time for this event
    release = r.get("release") in RELEASES and not store.release_done(con, r["event_id"])
    if release:
        r["material_change"] = True
    elif not s["relevant"] or s["impact"] < MIN_IMPACT:
        return None

    # step 3: which holdings does this event affect, and how much
    mapped = []
    if r["material_change"]:
        r["compare"] = get_comparison(r)
        mapped = screen.map_impact(holdings, n, r, mock)

    stocks = []
    total = 0
    send = release
    for m in mapped:
        if m["impact"] < MIN_IMPACT and not release:
            continue
        for h in holdings:
            if h["symbol"] == m["symbol"]:
                m["weight"] = h["weight"]
        # weight relative to an equal-weight portfolio, so 1.0 means average size
        m["score"] = m["impact"] * m["weight"] * len(holdings)
        total += m["score"]
        # very important news always alerts, one level below only for average or bigger holdings
        if m["impact"] >= HIGH_IMPACT:
            send = True
        elif m["impact"] == HIGH_IMPACT - 1 and m["weight"] * len(holdings) >= 1:
            send = True
        stocks.append(m)
    stocks.sort(key=lambda m: m["score"], reverse=True)

    # save only after all model calls worked, otherwise a retry would look like old news
    event_id = store.save_event(con, r["event_id"], r["summary"], s["type"], mapped)
    if release:
        store.save_release(con, event_id, r["release"])
    if r["material_change"]:
        stats["material"] += 1
    else:
        return None

    # an update to an event that is already in this email always goes in
    for a in alerts:
        if a["event_id"] == event_id:
            send = True
    if not send:
        return None

    return {
        "event_id": event_id, "score": total, "stocks": stocks,
        "title": n["title"], "source": n["source"], "link": n["link"],
        "what_changed": r["what_changed"], "updates": [r["what_changed"]],
        "times": [n.get("time", 0)], "compares": [r.get("compare")], "summary": r["summary"],
    }


def add_alert(alerts, a):
    # one card per event, later updates are merged into it
    for old in alerts:
        if old["event_id"] != a["event_id"]:
            continue
        names = []
        for m in a["stocks"]:
            names.append(m["symbol"])
        for m in old["stocks"]:
            if m["symbol"] not in names:
                a["stocks"].append(m)
        a["stocks"].sort(key=lambda m: m["score"], reverse=True)
        a["score"] = 0
        for m in a["stocks"]:
            a["score"] += m["score"]
        a["updates"] = old["updates"] + a["updates"]
        # alerts saved by an older version have no times and compares
        a["compares"] = old.get("compares", [None] * len(old["updates"])) + a["compares"]
        a["times"] = old.get("times", [0] * len(old["updates"])) + a["times"]
        alerts.remove(old)
        break
    alerts.append(a)


def run(mock=False, sample=None, dry=False):
    holdings = news.load_portfolio()
    con = open_db(sample, dry)

    start = time.time()
    all_news, feeds_failed = collect_news(con, holdings, sample)
    fresh = []
    for n in all_news:
        if not store.is_seen(con, n["id"]):
            fresh.append(n)

    # starts with alerts from older runs whose email failed
    alerts = store.pending_alerts(con)
    stats = {"fetched": len(all_news), "new": len(fresh), "screened": 0, "passed_screen": 0, "material": 0, "failed": 0}

    # step 1: small model screens every headline, BATCH_SIZE at a time
    for i in range(0, len(fresh), BATCH_SIZE):
        batch = fresh[i:i + BATCH_SIZE]
        scores, errors = screen.screen_batch(holdings, batch, mock)
        stats["screened"] += len(scores)
        stats["failed"] += errors

        for s in scores:
            n = batch[s["i"]]
            try:
                a = process_headline(con, holdings, n, s, alerts, stats, mock, all_news)
            except Exception as e:
                # not marked seen, so the next run tries it again
                if SHOW_NAMES:
                    print("  failed:", n["title"], "-", type(e).__name__, e)
                else:
                    print("  failed:", type(e).__name__, e)
                stats["failed"] += 1
                continue
            if a is not None:
                add_alert(alerts, a)
                if not dry:
                    store.save_pending(con, a)
            store.mark_seen(con, n)

    # after any failure the next run goes back to the same point again
    if not sample and feeds_failed == 0 and stats["failed"] == 0:
        store.set_last_run(con, start)

    # event with the most portfolio exposure first
    alerts.sort(key=lambda a: a["score"], reverse=True)

    print("fetched:", stats["fetched"], "| new:", stats["new"], "| screened:", stats["screened"],
          "| passed screen:", stats["passed_screen"], "| material:", stats["material"],
          "| failed:", stats["failed"], "| feeds failed:", feeds_failed, "| alerts:", len(alerts))

    for a in alerts:
        if not SHOW_NAMES:
            break
        names = []
        for m in a["stocks"]:
            names.append(m["symbol"] + " " + str(m["impact"]) + "/10")
        print("  [" + ", ".join(names) + "] score " + str(round(a["score"], 1)) + " - " + a["what_changed"])

    if len(alerts) > 0 and dry:
        f = open("last_alert.html", "w", encoding="utf-8")
        f.write(mailer.build_html(alerts))
        f.close()
        print("dry run, email saved to last_alert.html")
    elif len(alerts) > 0:
        # if this fails the alerts stay pending and go out in the next run
        mailer.send_mail(alerts)
        print("email sent to", os.getenv("ALERT_TO"))
        store.mark_sent(con, alerts)

    con.close()

    # make the GitHub run red so the problem is visible
    if stats["failed"] > 0 or feeds_failed > 0:
        sys.exit(str(stats["failed"]) + " headlines and " + str(feeds_failed) + " feed searches failed, next run will try them again")


if __name__ == "__main__":
    args = sys.argv[1:]
    sample = None
    for a in args:
        if a.endswith(".json"):
            sample = a
    run(mock="--mock" in args, sample=sample, dry="--dry-run" in args)
