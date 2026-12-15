# Smart Alerts

Email alerts when news actually changes something about the stocks you hold.

Most portfolio apps either send nothing or send every headline. Smart Alerts reads the news for each holding, throws away the noise, keeps track of stories that are still developing, and only emails you when there is a new fact that matters, ranked by how much of your portfolio is exposed.

## How it works

```
Company news (per holding)  +  Macro news (RBI, budget, trade, crude...)
        |
   dedupe (SQLite), same headline from many feeds is kept once
        |
Step 1: gpt-4o-mini screens every headline, 25 at a time -> relevant? impact 0-10?
        |  (only impact >= MIN_IMPACT moves on)
Step 2: gpt-4o compares it with events already tracked
        -> same event or new one? any NEW fact? what changed?
        |  (repeats of a known event are dropped)
Step 3: gpt-4o maps the event to holdings -> which stocks, impact and direction for each
        |
Portfolio weighting: score = impact x (weight / equal weight), for each stock
        |  (alert if impact >= HIGH_IMPACT, or one below it on an average or bigger holding)
Email digest (Gmail), one card per event, highest total score first
```

Events and stocks are many-to-many. "RBI cuts repo rate by 50 bps" is stored once in `events`, and `event_stocks` has one row for each holding it affects, with its own impact and direction. An `alerts.db` from the older version is converted automatically on the first run.

Every update in the email shows the date and time of its news in IST, and how long the NSE has been open since then (Mon-Fri, 9:15 to 15:30). So for inflation data, an RBI decision or the budget you can see whether the market has had time to react.

Three announcements are always alerted once, even with a low impact score: India's CPI inflation number, an RBI policy decision (also when rates do not change) and the Union Budget. The small model flags them and the stronger model confirms it is the real announcement, not a forecast or an explainer. Later news on the same event follows the normal rules. The list is `RELEASES` in `main.py`.

Step 2 also gets up to 10 similar headlines from the last 2 days, so the alert can give the number and the month or quarter even when one headline leaves them out. A headline with no actual fact, like "India's GDP Performance", is dropped.

When the news is a number (results, sales, inflation, GDP, rates), one more search looks for the expected, previous and year-ago numbers, and the card shows them next to the actual one. A number is shown only if it is really written in the headline the model took it from. The comparison is also used for the impact score, so "strong sales" that grew only 2-3% do not score high.

Two models because most headlines are noise. A small, cheap model screens all of them in batches, and the stronger model only sees the few that survive. Step 2 is what stops "Reliance stake buy: what we know" from alerting you again after you already got "Reliance to acquire stake for Rs 2,000 crore", while still alerting on "Reliance raises stake buy to Rs 3,500 crore".

Each run goes back to the last run that had no failures (up to 7 days), so weekend news is picked up on Monday. If a news feed fails 3 times, the rest of the run continues and the next run covers it again.

If a model call fails, only that headline is skipped and it is tried again in the next run. If the email fails, the alerts stay in `pending_alerts` and go out with the next run. In all these cases the run ends with an error, so it shows up red in GitHub Actions.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:
- `OPENAI_API_KEY` from platform.openai.com
- `GMAIL_USER`: the Gmail account that sends the alerts
- `GMAIL_APP_PASSWORD`: an App Password for that account (Google Account > Security > 2-Step Verification > App passwords). Your normal Gmail password will not work.

Copy `portfolio.csv` to `my_portfolio.csv` and put your holdings there. It is in `.gitignore`, so your real holdings stay out of the repo, and it is used instead of the sample when it exists. Columns: NSE symbol, quantity and average buy price. Each stock's weight is worked out from qty x avg_price. `keywords` are the names the news uses for the company, separated by `;`. The sample file holds 30 large caps, 2-3 shares each, bought at the 23 Nov 2026 close.

## Run

```bash
python main.py                 # live news, real models, sends email
python main.py --dry-run       # same, but saves the email to last_alert.html instead of sending
python main.py --mock --dry-run sample_news.json            # offline test, no API keys needed
python main.py --mock --dry-run sample_news_followup.json   # run after the one above to see event tracking
```

A dry run works on a copy of `alerts.db` called `dry_run.db`, so it never marks news as seen for the real run. To start the sample test again from zero, delete `dry_run.db`.

## Tests

```bash
pip install pytest
python -m pytest
```

They use fake model replies and a fake mailer, so no API keys are needed and no email is sent.

## Deploy (GitHub Actions, free)

The repo has a workflow in `.github/workflows/alerts.yml` that runs every hour from 9:00 to 18:00 IST, Monday to Friday. No server needed. `alerts.db` is carried between runs with the Actions cache, so old headlines are not sent again. Only one run happens at a time, so a manual run and a scheduled run cannot send the same alert twice.

1. Repo > Settings > Secrets and variables > Actions > New repository secret. Add:
   `OPENAI_API_KEY`, `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `ALERT_TO`
   To use your own holdings, also add `PORTFOLIO_CSV` with the full contents of `my_portfolio.csv`. Without it the sample portfolio is used.
2. Actions tab > smart-alerts > Run workflow, to test it once.

GitHub pauses scheduled workflows on repos with no activity for 60 days. Push a commit or re-enable it from the Actions tab when that happens.

To run it on your own machine instead, add this with `crontab -e` (Mac/Linux):

```
0 9-18 * * 1-5 cd /path/to/smart-alerts && python3 main.py >> run.log 2>&1
```

On Windows, use Task Scheduler to run `python main.py` in this folder.

## Settings (.env)

| Setting | Default | Meaning |
|---|---|---|
| MIN_IMPACT | 6 | Headlines below this impact never reach step 2, and stocks below it are left out of the email |
| HIGH_IMPACT | 8 | Impact at or above this always alerts, even for small holdings. One below it alerts only if the holding is average size or bigger |
| SCREEN_MODEL | gpt-4o-mini | Screening model (step 1) |
| EXPLAIN_MODEL | gpt-4o | Event tracking and impact mapping model (steps 2 and 3) |

The score, impact x (weight / equal weight), only decides the order in the email. With 12 holdings, equal weight is about 8.3%. So an impact-7 story alerts for a 10% holding but not for a 2% one, and an impact-8 story alerts for both. Raise `HIGH_IMPACT` if you get too many emails.

In GitHub Actions the log shows only counts, not stock names, because logs of a public repo can be read by anyone.

## Files

- `main.py` runs the pipeline
- `news.py` loads the portfolio and fetches Google News RSS. Macro topics are in `MACRO_FEEDS`
- `screen.py` has the model prompts, plus offline mock versions for testing
- `store.py` keeps seen headlines, tracked events, event-stock impacts and sent alerts in `alerts.db`
- `mailer.py` builds and sends the HTML email
- `tests/` has the offline tests

## Limits

- Google News RSS gives headlines only, not full articles, so the models judge from the headline.
- The first run sees a day of backlog. Every new headline is processed in the same run, so the first run is slower and costs more.
- Comparison numbers come from headlines too. If no headline mentions an estimate, the card says it was not found.
- The time shown is when the headline was published, not the official release time. It is usually a few minutes after the announcement, but can be later if the alert came from a follow-up article.
- Market open time does not know about NSE holidays, and it does not check the actual price move. Markets can also price in expected news before the announcement.
- Impact scores come from the model, not from price data. They can be checked later by comparing alerts with next-day price moves.
- Not investment advice. Alerts never say buy or sell.
