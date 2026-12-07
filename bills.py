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

Data comes from GovInfo's bulk Bill Status XML (one zip per congress and
bill type the first time, then only the files that changed). No key needed.
The Congress.gov API code below is kept as a fallback: from cloud servers it
was taking minutes per request.

Usage: python bills.py [--congresses 117 118 119] [--budget 2400]
"""
from __future__ import annotations

import argparse
import html
import http.client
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
PAGE = 100                       # Congress.gov often times out on 250-row pages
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
CREATE TABLE IF NOT EXISTS bill_lists (     -- how far the first full listing of each congress and type got
    congress INTEGER NOT NULL,
    type     TEXT NOT NULL,
    next_offset INTEGER NOT NULL,     -- -1 once every page has been read
    PRIMARY KEY (congress, type)
);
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
    """Request and time budget. Congress.gov is often slow, so one failure never ends the run."""

    def __init__(self, n, minutes):
        self.left = n
        self.deadline = time.time() + 60 * minutes

    def out(self) -> bool:
        return self.left <= 0 or time.time() > self.deadline

    def get(self, url: str) -> dict | None:
        if self.out():
            return None
        sep = "&" if "?" in url else "?"
        full = f"{url}{sep}format=json&api_key={KEY}"
        for attempt in range(3):
            self.left -= 1
            try:
                with urlopen(Request(full, headers={"User-Agent": "InsiderAlert/1.0", "Accept": "application/json"}),
                             timeout=90) as r:
                    time.sleep(0.75)          # stay under 5,000 requests an hour
                    return json.loads(r.read())
            except HTTPError as e:
                if e.code == 404:
                    return {}
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(10 * 2 ** attempt)
                    continue
                print(f"  {url[len(API):][:70]}: HTTP {e.code}")
                return None
            except (URLError, ConnectionError, TimeoutError, OSError, http.client.HTTPException, json.JSONDecodeError) as e:
                if attempt < 2:
                    time.sleep(5 * 2 ** attempt)
                    continue
                print(f"  {url[len(API):][:70]}: {e}")
                return None
        return None


def connect():
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    return con


def list_bills(con, b: Budget, congress: int, typ: str) -> int:
    """First pass: read every page (oldest first, resuming where the last run stopped).
    Later passes: newest updates first, stopping at the first page with nothing new."""
    row = con.execute("SELECT next_offset FROM bill_lists WHERE congress=? AND type=?", (congress, typ)).fetchone()
    full = row is None or row[0] >= 0
    offset = row[0] if row and row[0] >= 0 else 0
    seen = dict(con.execute("SELECT id, latest_date FROM bills WHERE congress = ? AND type = ?", (congress, typ)))
    n = 0
    while not b.out():
        order = "updateDate+asc" if full else "updateDate+desc"
        page = b.get(f"{API}/bill/{congress}/{typ}?limit={PAGE}&offset={offset}&sort={order}")
        if page is None:
            break                      # slow or failing: try again next run from the same page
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
        last = len(rows) < PAGE
        if full:
            con.execute("INSERT OR REPLACE INTO bill_lists VALUES (?,?,?)", (congress, typ, -1 if last else offset + PAGE))
        con.commit()
        if last or (not full and changed == 0):
            break
        offset += PAGE
    return n


def list_laws(con, b: Budget, congress: int) -> int:
    """Enacted bills first: a short list, so laws get their details even when the long listings are slow."""
    n, offset = 0, 0
    while not b.out():
        page = b.get(f"{API}/law/{congress}?limit={PAGE}&offset={offset}")
        if page is None:
            break
        rows = page.get("bills") or []
        for r in rows:
            typ = (r.get("type") or "").lower()
            if typ not in TYPES:
                continue
            la = r.get("latestAction") or {}
            con.execute("""INSERT INTO bills (id, congress, type, number, title, latest_date, latest_text, stage)
                           VALUES (?,?,?,?,?,?,?,3)
                           ON CONFLICT(id) DO UPDATE SET latest_date=excluded.latest_date, latest_text=excluded.latest_text, stage=3""",
                        (f"{congress}-{typ}-{r.get('number')}", congress, typ, str(r.get("number")),
                         (r.get("title") or "").strip(), la.get("actionDate"), la.get("text")))
            n += 1
        con.commit()
        if len(rows) < PAGE:
            break
        offset += PAGE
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


# ---------------------------------------------------------------- GovInfo bulk Bill Status (fast, static files)

GOVINFO = "https://www.govinfo.gov/bulkdata"


def _g(url: str, timeout: int = 120) -> bytes | None:
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "InsiderAlert/1.0", "Accept": "*/*"}), timeout=timeout) as r:
                return r.read()
        except HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(5 * 2 ** attempt)
        except (URLError, ConnectionError, TimeoutError, OSError, http.client.HTTPException):
            time.sleep(5 * 2 ** attempt)
    print(f"  {url[len(GOVINFO):][:80]}: failed")
    return None


def _text(el, path):
    x = el.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


def parse_status(xml: bytes) -> dict | None:
    """One BILLSTATUS XML file -> bill fields, dated steps, subjects and latest summary."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    bill = root.find("bill")
    if bill is None:
        return None
    num = _text(bill, "number") or _text(bill, "billNumber")
    typ = (_text(bill, "type") or _text(bill, "billType")).lower()
    congress = _text(bill, "congress")
    if not (num and typ and congress):
        return None
    acts = []
    for it in bill.findall("actions/item"):
        acts.append({"actionDate": _text(it, "actionDate"), "text": _text(it, "text"), "type": _text(it, "type")})
    steps = {}
    for a in acts:
        st, day = step_of(a), a["actionDate"]
        if st and day and (st not in steps or day < steps[st]):
            steps[st] = day
    la = bill.find("latestAction")
    latest_date, latest_text = (_text(la, "actionDate"), _text(la, "text")) if la is not None else ("", "")
    if not latest_date and acts:
        latest_date, latest_text = max((a["actionDate"], a["text"]) for a in acts)
    subjects = [_text(i, "name") for i in bill.findall("subjects/legislativeSubjects/item")] or \
               [_text(i, "name") for i in bill.findall("subjects/billSubjects/legislativeSubjects/item")]
    area = _text(bill, "policyArea/name") or _text(bill, "subjects/billSubjects/policyArea/name")
    sums = bill.findall("summaries/summary") or bill.findall("summaries/billSummaries/item")
    summary = ""
    if sums:
        last = max(sums, key=lambda x: _text(x, "updateDate") or _text(x, "actionDate"))
        summary = _strip(_text(last, "text") or _text(last, "cdata/summary"))
    stage = max([stage_of(latest_text)] + [{"Reported": 1, "Passed House": 2, "Passed Senate": 2, "Law": 3}.get(k, 0) for k in steps])
    if "Vetoed" in steps and "Law" not in steps:
        stage = -1
    return {"id": f"{congress}-{typ}-{num}", "congress": int(congress), "type": typ, "number": num,
            "title": _text(bill, "title"), "introduced": _text(bill, "introducedDate"), "latest_date": latest_date,
            "latest_text": latest_text, "stage": stage, "area": area, "subjects": [x for x in subjects if x],
            "summary": summary, "steps": steps}


def store_status(con, b: dict) -> None:
    advanced = b["stage"] != 0
    con.execute("""INSERT OR REPLACE INTO bills (id, congress, type, number, title, introduced, latest_date, latest_text, stage,
                   policy_area, subjects, summary, detail_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (b["id"], b["congress"], b["type"], b["number"], b["title"], b["introduced"], b["latest_date"], b["latest_text"],
                 b["stage"], b["area"], json.dumps(b["subjects"][:300]) if advanced else "[]",
                 b["summary"][:4000] if advanced else "", b["latest_date"]))
    con.execute("DELETE FROM bill_events WHERE bill = ?", (b["id"],))
    for st, day in b["steps"].items():
        con.execute("INSERT OR REPLACE INTO bill_events VALUES (?,?,?)", (b["id"], day, st))


def collect_govinfo(con, congress: int, typ: str, deadline: float) -> tuple[int, int]:
    """First time: the whole zip for this congress and bill type. After that: only files changed since."""
    con.execute("CREATE TABLE IF NOT EXISTS bill_files (name TEXT PRIMARY KEY, modified TEXT)")
    have = dict(con.execute("SELECT name, modified FROM bill_files WHERE name LIKE ?", (f"BILLSTATUS-{congress}{typ}%",)))
    if not have:
        raw = _g(f"{GOVINFO}/BILLSTATUS/{congress}/{typ}/BILLSTATUS-{congress}-{typ}.zip", timeout=600)
        if not raw:
            return 0, 0
        import io
        import zipfile
        n = 0
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for name in z.namelist():
                if not name.endswith(".xml"):
                    continue
                b = parse_status(z.read(name))
                if b:
                    store_status(con, b)
                    n += 1
                con.execute("INSERT OR REPLACE INTO bill_files VALUES (?,?)", (os.path.basename(name), ""))
        con.commit()
        return n, 0
    listing = _g(f"{GOVINFO}/json/BILLSTATUS/{congress}/{typ}")
    if not listing:
        return 0, 0
    files = json.loads(listing).get("files") or []
    todo = []
    for f in files:
        name = f.get("justFileName") or os.path.basename(f.get("link") or "")
        mod = f.get("formattedLastModifiedTime") or f.get("lastModified") or ""
        if name.endswith(".xml") and have.get(name) != mod:
            todo.append((name, mod, f.get("link") or f"{GOVINFO}/BILLSTATUS/{congress}/{typ}/{name}"))
    n = 0
    for name, mod, link in todo:
        if time.time() > deadline:
            break
        raw = _g(link)
        if raw:
            b = parse_status(raw)
            if b:
                store_status(con, b)
                n += 1
            con.execute("INSERT OR REPLACE INTO bill_files VALUES (?,?)", (name, mod))
        if n % 200 == 0:
            con.commit()
    con.commit()
    return n, len(todo) - n


def collect(congresses, budget: int, minutes: float = 40) -> None:
    """Bill status from GovInfo's bulk files (fast). Congress.gov's API is only a fallback: from cloud
    servers it can take minutes per request."""
    con = connect()
    deadline = time.time() + 60 * minutes
    for c in congresses:
        for typ in TYPES:
            if time.time() > deadline:
                break
            got, left = collect_govinfo(con, c, typ, deadline)
            print(f"  {c} {typ}: {got} bills read from GovInfo" + (f", {left} changed files left for next run" if left else ""),
                  flush=True)
    adv = con.execute("SELECT COUNT(*) FROM bills WHERE stage != 0").fetchone()[0]
    ev = con.execute("SELECT step, COUNT(*) FROM bill_events GROUP BY step").fetchall()
    print(f"Bills: {adv} advanced bills; steps: " + ", ".join(f"{s} {n}" for s, n in ev))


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
    ap.add_argument("--minutes", type=float, default=40, help="stop after this many minutes")
    a = ap.parse_args()
    collect(a.congresses, a.budget, a.minutes)


if __name__ == "__main__":
    main()
