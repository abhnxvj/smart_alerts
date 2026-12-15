import os
import json

SCREEN_PROMPT = """You screen stock market news for an Indian retail investor.
Portfolio holdings:
{portfolio}

Each headline has the feed it came from in square brackets: a holding's symbol, or MACRO for economy news.

For each headline decide:
- relevant: is it actually about one of these holdings, or is it economy, policy or sector news that clearly
  affects at least one of them? Passing mentions and market wraps are not relevant.
- impact: 0-10, how much it can change the fundamentals or stock price of the most affected holding
  0-3 = noise (daily price moves, listicles, a single broker target, previews and opinions, repeated old news)
  4-6 = worth knowing (small orders, minor management changes, routine economic data)
  7-8 = likely to move the stock (quarterly results surprise, big order win/loss, rating change, regulatory action,
        rate change, trade deal)
  9-10 = major (fraud, large M&A, guidance cut, ban, key leader exit, surprise policy shock)
- type: one of earnings, deal, regulatory, legal, management, product, macro, other

Headlines:
{lines}

Return one item for every headline. JSON only:
{{"items": [{{"i": 0, "relevant": true, "impact": 5, "type": "earnings"}}]}}"""

EVENT_PROMPT = """You track news events for an Indian retail investor. Each real-world event is stored only once,
even if it affects many companies.

New headline: {title}
Source: {source}
Found in feeds: {symbols}

Events already being tracked in the last 7 days:
{events}

Tasks:
1. If the headline is about the same announcement, plan, deal, decision or issue as a tracked event (even with
   different wording or numbers), set event_id to that id. Otherwise set event_id to null.
   Similar events at different companies (like two companies' results) are different events.
2. material_change = true only if the headline adds a NEW fact:
   a new number, decision, order, deal, party, reversal or escalation.
   NOT material: the same announcement reported by another outlet, explainers ("what it means"),
   stock price moves, analyst comments on news already tracked, or small extra details of a tracked event.
3. summary: 1-2 lines, the full event so far including this headline. Name the company or institution involved.
4. what_changed: one plain news-style sentence under 20 words, starting with the company or institution name.
   Example: "Maruti Suzuki raised prices on select models by up to 0.3%."
   Never start with "The new information" or "This headline".

Return JSON only with keys: event_id, material_change, summary, what_changed"""

IMPACT_PROMPT = """You map a news event to the holdings it affects, for an Indian retail investor.

Event: {summary}
Latest update: {what_changed}

Portfolio holdings:
{portfolio}

List only the holdings this event clearly affects, directly or through a specific link
(interest rates, input costs, exports, regulation, a competitor or a customer). Skip weak or generic links.
An event about one company usually affects only that company. Return an empty list if none are affected.

For each holding:
- symbol: exactly as written above
- impact: 0-10, how much the event can change this company's fundamentals or stock price
  0-3 = negligible, 4-6 = worth knowing, 7-8 = likely to move the stock, 9-10 = major
- direction: positive, negative, mixed or unclear
- why_it_matters: one short sentence on why this matters for someone holding it. No buy/sell advice.

Return JSON only:
{{"stocks": [{{"symbol": "HDFCBANK", "impact": 7, "direction": "mixed", "why_it_matters": "..."}}]}}"""


def clean_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text)


def ask_openai(model, prompt):
    from openai import OpenAI

    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
        temperature=0,
    )
    return clean_json(resp.choices[0].message.content)


def portfolio_lines(holdings):
    res = ""
    for h in holdings:
        res += h["symbol"] + " - " + h["name"] + "\n"
    return res


def screen_openai(holdings, news):
    lines = ""
    for i in range(len(news)):
        n = news[i]
        lines += str(i) + ". [" + ", ".join(n["symbols"]) + "] " + n["title"] + " (" + n["source"] + ")\n"

    prompt = SCREEN_PROMPT.format(portfolio=portfolio_lines(holdings), lines=lines)
    data = ask_openai(os.getenv("SCREEN_MODEL", "gpt-4o-mini"), prompt)
    return data["items"]


def identify_event(n, events, typ, mock=False):
    if mock:
        return identify_mock(n, events, typ)

    ev = ""
    for e in events:
        ev += "id " + str(e["id"]) + ": " + e["summary"] + "\n"
    if ev == "":
        ev = "none"

    prompt = EVENT_PROMPT.format(title=n["title"], source=n["source"], symbols=", ".join(n["symbols"]), events=ev)
    r = ask_openai(os.getenv("EXPLAIN_MODEL", "gpt-4o"), prompt)

    # model can return an id that does not exist, treat that as a new event
    found = None
    for e in events:
        if str(e["id"]) == str(r["event_id"]):
            found = e["id"]
    r["event_id"] = found
    return r


def map_impact(holdings, n, r, mock=False):
    if mock:
        stocks = map_mock(n)
    else:
        prompt = IMPACT_PROMPT.format(summary=r["summary"], what_changed=r["what_changed"],
                                      portfolio=portfolio_lines(holdings))
        stocks = ask_openai(os.getenv("EXPLAIN_MODEL", "gpt-4o"), prompt)["stocks"]

    # keep only real holdings, each one once
    left = []
    for h in holdings:
        left.append(h["symbol"])
    res = []
    for m in stocks:
        if m["symbol"] in left:
            left.remove(m["symbol"])
            res.append(m)
    return res


# offline versions so the pipeline can be tested without api keys
MOCK_WORDS = {
    "fraud": (10, "legal"), "probe": (8, "regulatory"), "penalty": (7, "regulatory"), "sebi": (7, "regulatory"),
    "acquire": (8, "deal"), "acquisition": (8, "deal"), "merger": (9, "deal"), "stake": (6, "deal"),
    "q2": (7, "earnings"), "q3": (7, "earnings"), "profit": (7, "earnings"), "results": (7, "earnings"),
    "guidance": (8, "earnings"), "resigns": (8, "management"), "ceo": (6, "management"),
    "order": (6, "deal"), "contract": (6, "deal"), "downgrade": (7, "other"), "upgrade": (6, "other"),
    "repo rate": (9, "macro"), "trade agreement": (8, "macro"),
}

MOCK_MACRO = {
    "repo rate": [("HDFCBANK", 8, "mixed"), ("BAJFINANCE", 9, "positive"), ("MARUTI", 6, "positive")],
    "trade agreement": [("INFY", 7, "positive"), ("TCS", 7, "positive")],
}


def screen_mock(news):
    items = []
    for i in range(len(news)):
        t = news[i]["title"].lower()
        impact = 2
        typ = "other"
        for w in MOCK_WORDS:
            if w in t and MOCK_WORDS[w][0] > impact:
                impact = MOCK_WORDS[w][0]
                typ = MOCK_WORDS[w][1]
        items.append({"i": i, "relevant": True, "impact": impact, "type": typ})
    return items


def screen_batch(holdings, batch, mock=False):
    # model sometimes skips a headline, so ask again for the missing ones
    res = []
    left = list(range(len(batch)))
    for attempt in range(3):
        part = []
        for i in left:
            part.append(batch[i])
        try:
            if mock:
                scores = screen_mock(part)
            else:
                scores = screen_openai(holdings, part)
        except Exception as e:
            print("  screening failed:", type(e).__name__, e)
            continue

        done = []
        for s in scores:
            i = s.get("i")
            if i not in range(len(part)) or left[i] in done:
                continue
            if "relevant" not in s or "impact" not in s or "type" not in s:
                continue
            done.append(left[i])
            s["i"] = left[i]
            res.append(s)

        rest = []
        for i in left:
            if i not in done:
                rest.append(i)
        left = rest
        if len(left) == 0:
            break

    if len(left) > 0:
        print("  " + str(len(left)) + " headlines not screened after 3 tries")
    return res, len(left)


def mock_topic(title):
    for w in MOCK_MACRO:
        if w in title.lower():
            return w
    return ""


def identify_mock(n, events, typ):
    t = n["title"]
    # mock rule: same type and same company (or same macro topic) means same event
    key = "[" + typ + " " + n["symbols"][0] + "]"
    if mock_topic(t) != "":
        key = "[macro " + mock_topic(t) + "]"
    for e in events:
        if e["summary"].startswith(key):
            # material only if the headline has a number we haven't seen in this story
            new = False
            for word in t.replace(",", "").split():
                has_digit = False
                for ch in word:
                    if ch.isdigit():
                        has_digit = True
                if has_digit and word not in e["summary"].replace(",", ""):
                    new = True
            return {"event_id": e["id"], "material_change": new, "summary": e["summary"] + " | " + t, "what_changed": t}
    return {"event_id": None, "material_change": True, "summary": key + " " + t, "what_changed": t}


def map_mock(n):
    res = []
    topic = mock_topic(n["title"])
    if topic != "":
        for sym, impact, direction in MOCK_MACRO[topic]:
            res.append({"symbol": sym, "impact": impact, "direction": direction,
                        "why_it_matters": "Affected by " + topic + " news."})
        return res
    impact = screen_mock([n])[0]["impact"]
    for sym in n["symbols"]:
        res.append({"symbol": sym, "impact": impact, "direction": "unclear", "why_it_matters": "News about " + sym + "."})
    return res
