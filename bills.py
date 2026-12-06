"""Bills that moved in Congress: committee reports, passage in a chamber, enactment.

Introduced bills are mostly noise (thousands per year, few go anywhere), so
this keeps only bills whose latest action shows they got past introduction,
then stores the dates of the steps markets can react to:

  Reported     a committee reported it (or ordered it reported)
  Passed House / Passed Senate
  Law          signed into law (or became law without signature)
  Vetoed

Each bill also gets its policy area, CRS subject terms and latest summary,
which policy.py uses to tag industries and direction.

Needs CONGRESS_API_KEY (free, api.data.gov). Congress.gov allows 5,000
requests an hour; each run spends at most --budget requests, newest and most
advanced bills first, and picks up where the last run stopped.

Usage: python bills.py [--congresses 117 118 119] [--budget 2400]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INSIDER_DB", os.path.join(HERE, "insider.db"))
API = "https://api.congress.gov/v3"
KEY = os.environ.get("CONGRESS_API_KEY", "")
TYPES = ("hr", "s", "hjres", "sjres")
URL_KIND = {"hr": "house-bill", "s": "senate-bill", "hjres": "house-joint-resolution", "sjres": "senate-joint-resolution"}
LABEL = {"hr": "H.R.", "s": "S.", "hjres": "H.J.Res.", "sjres": "S.J.Res."}

SCHEMA = """
CREATE TABLE IF NOT EXISTS bills (
    id          TEXT PRIMARY KEY,   -- 118-hr-2882
    congress    INTEGER,
    type        TEXT,
    number      TEXT,
    title       TEXT,
    introduced  TEXT,
    latest_date TEXT,
    latest_text TEXT,
    stage       INTEGER,            -- 0 introduced/referred, 1 reported, 2 passed a chamber, 3 law, -1 vetoed
    policy_area TEXT,
    subjects    TEXT,               -- JSON list of CRS subject terms
    summary     TEXT,
    detail_at   TEXT                -- latest_date when actions/subjects were last fetched
);
CREATE INDEX IF NOT EXISTS bills_stage ON bills(stage);
CREATE TABLE IF NOT EXISTS bill_events (
    bill   TEXT NOT NULL,
    day    TEXT NOT NULL,
    step   TEXT NOT NULL,           -- Reported / Passed House / Passed Senate / Law / Vetoed
    PRIMARY KEY (bill, step)
);
"""


def stage_of(text: str) -> int:
    t = (text or "").lower()
    if "became public law" in t or "signed by president" in t or "became private law" in t:
        return 3
    if "vetoed" in t or "veto message" in t:
        return -1
    if any(k in t for k in ("passed", "agreed to in", "received in the", "presented to president", "held at the desk",
                            "resolving differences", "message on", "cleared for white house")):
        return 2
    if any(k in t for k in ("reported", "placed on the union calendar", "placed on the house calendar",
                            "placed on senate legislative calendar under general orders", "ordered to be reported",
                            "committee discharged", "discharge petition")):
        return 1
    return 0


def step_of(action: dict) -> str | None:
    t = (action.get("text") or "").lower()
    if t.startswith("became public law") or t.startswith("signed by president"):
        return "Law"
    if t.startswith("vetoed by president"):
        return "Vetoed"
    if t.startswith("passed/agreed to in house"):
        return "Passed House"
    if t.startswith("passed/agreed to in senate"):
        return "Passed Senate"
    if t.startswith("reported by") or t.startswith("reported (amended) by") or "ordered to be reported" in t:
        return "Reported"
    return None


class Budget:
    def __init__(self, n):
        self.left = n

    def get(self, url: str) -> dict | None:
        if self.left <= 0:
            return None
        sep = "&" if "?" in url else "?"
        full = f"{url}{sep}format=json&api_key={KEY}"
        for attempt in range(4):
            self.left -= 1
            try:
                with urlopen(Request(full, headers={"User-Agent": "InsiderAlert/1.0", "Accept": "application/json"}),
                             timeout=60) as r:
                    time.sleep(0.75)          # stay under 5,000 requests an hour
                    return json.loads(r.read())
            except HTTPError as e:
                if e.code == 404:
                    return {}
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(10 * 2 ** attempt)
                    continue
                print(f"  {url[len(API):][:70]}: HTTP {e.code}")
                return None
            except (URLError, ConnectionError, TimeoutError, json.JSONDecodeError) as e:
                if attempt < 3:
                    time.sleep(5 * 2 ** attempt)
                    continue
                print(f"  {url[len(API):][:70]}: {e}")
                return None
        return None


def connect():
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    return con


def list_bills(con, b: Budget, congress: int, typ: str, full: bool) -> int:
    """Page through every bill of one type (newest updates first). Stops early once
    a page holds nothing updated since the last run, unless this is the first pass."""
    seen = dict(con.execute("SELECT id, latest_date FROM bills WHERE congress = ? AND type = ?", (congress, typ)))
    n, offset = 0, 0
    while True:
        page = b.get(f"{API}/bill/{congress}/{typ}?limit=250&offset={offset}&sort=updateDate+desc")
        if not page:
            break
        rows = page.get("bills") or []
        changed = 0
        for r in rows:
            bid = f"{congress}-{typ}-{r.get('number')}"
            la = r.get("latestAction") or {}
            if seen.get(bid) == la.get("actionDate"):
                continue
            changed += 1
            con.execute("""INSERT INTO bills (id, congress, type, number, title, introduced, latest_date, latest_text, stage)
                           VALUES (?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET title=excluded.title, latest_date=excluded.latest_date,
                           latest_text=excluded.latest_text, stage=MAX(stage, excluded.stage)""",
                        (bid, congress, typ, str(r.get("number")), (r.get("title") or "").strip(), r.get("introducedDate"),
                         la.get("actionDate"), la.get("text"), stage_of(la.get("text"))))
            n += 1
        con.commit()
        if not rows or len(rows) < 250 or (not full and changed == 0):
            break
        offset += 250
    return n


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def fetch_detail(con, b: Budget, bid: str) -> bool:
    congress, typ, num = bid.split("-")
    base = f"{API}/bill/{congress}/{typ}/{num}"
    acts = b.get(f"{base}/actions?limit=250")
    if acts is None:
        return False
    steps = {}
    for a in acts.get("actions") or []:
        st, day = step_of(a), a.get("actionDate")
        if st and day and (st not in steps or day < steps[st]):
            steps[st] = day
    subj = b.get(f"{base}/subjects?limit=250")
    if subj is None:
        return False
    s = subj.get("subjects") or {}
    terms = [x.get("name") for x in s.get("legislativeSubjects") or [] if x.get("name")]
    area = (s.get("policyArea") or {}).get("name")
    summ = b.get(f"{base}/summaries")
    if summ is None:
        return False
    sums = sorted(summ.get("summaries") or [], key=lambda x: x.get("updateDate") or "")
    text = _strip(sums[-1].get("text")) if sums else ""
    for st, day in steps.items():
        con.execute("INSERT OR REPLACE INTO bill_events VALUES (?,?,?)", (bid, day, st))
    con.execute("UPDATE bills SET policy_area=?, subjects=?, summary=?, detail_at=latest_date WHERE id=?",
                (area, json.dumps(terms[:300]), text[:4000], bid))
    con.commit()
    return True


def collect(congresses, budget: int) -> None:
    if not KEY:
        print("CONGRESS_API_KEY not set: skipping bills")
        return
    con = connect()
    b = Budget(budget)
    for c in congresses:
        for typ in TYPES:
            full = not con.execute("SELECT 1 FROM bills WHERE congress=? AND type=? LIMIT 1", (c, typ)).fetchone()
            n = list_bills(con, b, c, typ, full)
            print(f"  {c} {typ}: {n} new or changed bills ({b.left} requests left)")
    todo = [r[0] for r in con.execute(
        """SELECT id FROM bills WHERE stage != 0 AND (detail_at IS NULL OR detail_at != latest_date)
           ORDER BY ABS(stage) DESC, latest_date DESC""")]
    done = 0
    for bid in todo:
        if b.left < 4 or not fetch_detail(con, b, bid):
            break
        done += 1
    left = len(todo) - done
    print(f"Bills: details for {done} advanced bills; {left} still to fetch"
          f"{' (next run continues)' if left else ''}")


def events(con) -> list[dict]:
    """Every dated step of every advanced bill that has details, oldest first."""
    try:
        rows = con.execute("""SELECT e.bill, e.day, e.step, b.title, b.policy_area, b.subjects, b.summary, b.congress, b.type, b.number
                              FROM bill_events e JOIN bills b ON b.id = e.bill ORDER BY e.day""").fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for bid, day, step, title, area, subjects, summary, congress, typ, num in rows:
        out.append({"id": bid, "date": day, "step": step, "title": title, "area": area or "",
                    "subjects": json.loads(subjects or "[]"), "summary": summary or "",
                    "label": f"{LABEL.get(typ, typ.upper())} {num}",
                    "url": f"https://www.congress.gov/bill/{congress}th-congress/{URL_KIND.get(typ, 'house-bill')}/{num}"})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--congresses", type=int, nargs="+", default=[117, 118, 119])
    ap.add_argument("--budget", type=int, default=2400, help="most Congress.gov requests this run")
    a = ap.parse_args()
    collect(a.congresses, a.budget)


if __name__ == "__main__":
    main()
