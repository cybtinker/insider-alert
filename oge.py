"""Executive-branch officials' stock trades and holdings (U.S. Office of Government Ethics).

Senior officials report trades on OGE Form 278-T and holdings on the annual,
nominee and new-entrant OGE Form 278e. OGE's "Officials' Individual Disclosures"
collection lists every report it holds through a public JSON API. For the
President, the Vice President, and many Senate-confirmed officials (Cabinet
secretaries, agency heads, Fed governors) the report is a public PDF link;
for everyone else, including most White House staff, OGE only releases the
report to a person who files a signed OGE Form 201 request. We collect the
public PDFs and list the request-only reports so the page can say what's missing.

Most PDFs are e-filed through Integrity.gov and have a clean text layer.
The President's reports are scanned paper with an OCR text layer, so those
rows are parsed more loosely and marked as read from a scan.

Usage: SEC_USER_AGENT="InsiderAlert you@example.com" python oge.py [--since 2025-01-01]
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import re
import time
import urllib.parse

from collector import connect, fetch

API = "https://extapps2.oge.gov/201/Presiden.nsf/API.xsp/v3/rest"
FORM201 = "https://extapps2.oge.gov/201/Presiden.nsf/201%20Request?OpenForm"

SCHEMA = """
CREATE TABLE IF NOT EXISTS exec_index (     -- every report OGE lists, rebuilt each run
    name      TEXT NOT NULL,
    agency    TEXT,
    title     TEXT,
    level     TEXT,
    kind      TEXT NOT NULL,                  -- 278 Transaction / Annual / Nominee 278 ...
    doc_date  TEXT NOT NULL,
    url       TEXT                            -- public PDF, or NULL if request-only
);
CREATE TABLE IF NOT EXISTS exec_docs (      -- public PDFs we have read
    url       TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    agency    TEXT,
    title     TEXT,
    kind      TEXT NOT NULL,
    doc_date  TEXT NOT NULL,
    ocr       INTEGER NOT NULL,               -- 1 = scanned report, text from OCR
    rows      INTEGER NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exec_trades (
    url        TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    asset      TEXT,
    ticker     TEXT,
    tx_type    TEXT,                          -- Buy / Sell / Partial sale / Exchange / Unclear
    trade_date TEXT,
    amount_min INTEGER,
    amount_max INTEGER,
    PRIMARY KEY (url, seq)
);
CREATE TABLE IF NOT EXISTS exec_holdings (
    url        TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    asset      TEXT,
    ticker     TEXT,
    value_min  INTEGER,
    value_max  INTEGER,
    PRIMARY KEY (url, seq)
);
CREATE INDEX IF NOT EXISTS ix_et_ticker ON exec_trades(ticker);
CREATE INDEX IF NOT EXISTS ix_eh_ticker ON exec_holdings(ticker);
"""

HOLDING_KINDS = ("Annual", "Nominee 278", "New Entrant")
PARSER_VERSION = "1"     # bump to re-read every PDF after changing a parser

# ------------------------------------------------------------------ OGE index

def _get_json(params: dict) -> dict:
    raw = fetch(API + "?" + urllib.parse.urlencode(params))
    if raw is None:
        raise RuntimeError("OGE API returned nothing")
    return json.loads(raw)


def load_index() -> list[dict]:
    """Every report in the collection. The API pages 100 at a time."""
    out, start = [], 0
    while True:
        d = _get_json({"start": start, "length": 100})
        out += d.get("data") or []
        start += 100
        if start >= d.get("recordsFiltered", 0) or not d.get("data"):
            break
    rows = []
    for r in out:
        t = r.get("type") or ""
        m = re.search(r"href='([^']+\$FILE[^']+)'", t)
        kind = re.sub(r"<[^>]+>", "", t)
        kind = re.sub(r"\(\s*\)|\(Request this Document\)|\(Contact agency to request\)", "", kind)
        kind = re.sub(r"\s+", " ", kind).strip()
        rows.append({"name": (r.get("name") or "").strip(), "agency": r.get("agency"), "title": r.get("title"),
                     "level": r.get("level"), "kind": kind, "doc_date": (r.get("docDate") or "")[:10],
                     "url": m.group(1).replace("\\/", "/") if m else None})
    return rows


# ------------------------------------------------------------------ tickers by company name

_SUFFIX = re.compile(r"\b(INCORPORATED|INC|CORPORATION|CORP|COMPANY|CO|LTD|LIMITED|PLC|NV|SA|AG|SE|LP|LLC|"
                     r"HOLDINGS?|HLDGS?|GROUP|GRP|THE|CLASS [A-C]|CL [A-C]|CLASS|CL|COM|COMMON( STOCK)?|SHS|ORD|ADR|ADS|"
                     r"NEW|DEL|REIT|SPONSORED|SPON)\b")
_ABBR = {"INTL": "INTERNATIONAL", "INSTRS": "INSTRUMENTS", "TECH": "TECHNOLOGIES", "TECHNOLOGY": "TECHNOLOGIES",
         "SYS": "SYSTEMS", "MNG": "MINING", "INDS": "INDUSTRIES", "NTNL": "NATIONAL", "NATL": "NATIONAL",
         "PHARMA": "PHARMACEUTICALS", "SVCS": "SERVICES", "FINL": "FINANCIAL", "MGMT": "MANAGEMENT",
         "COMMUNICATIONS": "COMMUNICATIONS", "COMMS": "COMMUNICATIONS", "LABS": "LABORATORIES",
         "MFG": "MANUFACTURING", "SVC": "SERVICE", "SVCS": "SERVICES", "BANCORP": "BANCORP", "OF": "", "PPTYS": "PROPERTIES", "BANCORPORATION": "BANCORP", "AND": "", "&": ""}


def name_key(name: str) -> str:
    s = re.sub(r"\s*/[A-Z ]{2,4}/?\s*$", "", (name or "").upper())     # "/DE/", "/MN"
    s = re.sub(r"[^A-Z0-9& ]", " ", s.replace(".", ""))
    s = re.sub(r"\s(I|IN|C|CO|COR|CORPO)$", "", s.strip())            # scans cut names at 24 characters
    s = " ".join(_ABBR.get(w, w) for w in s.split())
    s = _SUFFIX.sub(" ", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    # Scanned reports lose spaces ("COUPANGINC"), so also drop a suffix glued to the end.
    t = re.sub(r"(INC|CORP|PLC|LTD|HLDGS?|HOLDINGS?|GROUP)$", "", s)
    return t if len(t) >= 3 else s


def ticker_names(con) -> tuple[dict, set]:
    """Company name key -> ticker, and the set of known tickers. One company can
    list several tickers (preferreds, share classes): keep its plainest one.
    A key shared by two different companies is dropped as ambiguous."""
    rows = []
    raw = fetch("https://www.sec.gov/files/company_tickers.json")   # every ticker, not one per company
    if raw:
        rows = [(str(v["cik_str"]), v["ticker"], v["title"]) for v in json.loads(raw).values()]
    else:
        try:
            rows = list(con.execute("SELECT cik, ticker, name FROM tickers"))
        except Exception:
            pass
    best, dup = {}, set()
    plain = lambda tk: ("-" in tk, len(tk), tk)
    for cik, tk, nm in rows:
        k = name_key(nm)
        if len(k) < 3:
            continue
        if k in best and best[k][0] != str(cik):
            dup.add(k)
        elif k not in best or plain(tk) < plain(best[k][1]):
            best[k] = (str(cik), tk)
    return {k: v[1] for k, v in best.items() if k not in dup}, {r[1] for r in rows}


DUAL_CLASS = {"BRK-A": {"A": "BRK-A", "B": "BRK-B"}, "BRK-B": {"A": "BRK-A", "B": "BRK-B"},
              "GOOG": {"A": "GOOGL", "C": "GOOG"}, "GOOGL": {"A": "GOOGL", "C": "GOOG"}}
NOT_TICKERS = {"LP", "LLC", "IRA", "US", "USA", "ETF", "FKA", "DBA", "ADR", "UK", "PLC", "USD", "INC", "NA",
               "II", "III", "IV", "REIT", "EIF", "DC", "NY", "CA", "TX", "SEP", "UTMA", "UGMA", "TIPS", "CD"}


def find_ticker(desc: str, names: dict, known: set, allow_name: bool = True) -> str:
    lead = re.match(r"^([A-Z]{1,5})\s+\(", desc or "")
    if lead and lead.group(1) in known:
        return lead.group(1)
    for m in reversed(re.findall(r"(?<![0-9A-Za-z])\(([A-Z][A-Z.\-]{0,5})\)", desc or "")):
        tk = m.replace(".", "-") if m.replace(".", "-") in known else m
        if tk not in NOT_TICKERS and (tk in known or re.search(r"\b(ETF|Fund|Shares|Trust|ETN)\b", desc, re.I)):
            return tk
    cls = re.search(r"\b(?:CL|CLASS)\s*([ABC])\b", desc or "", re.I)
    if allow_name:
        base = re.split(r"\s+-\s+|\(|:|,\s*(?:common|class)", desc or "", maxsplit=1, flags=re.I)[0]
        tk = names.get(name_key(base), "")
        if cls and tk in DUAL_CLASS:
            tk = DUAL_CLASS[tk].get(cls.group(1).upper(), tk)
        return tk
    return ""


# ------------------------------------------------------------------ text helpers

def pdf_text(raw: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def money_vals(s: str) -> list[int]:
    out = []
    s = re.sub(r"(?<![A-Za-z])S(?=\d)", "$", s or "")      # scans read "$" as "S"
    for m in re.finditer(r"\$\s*(\d[\d ,.]*\d|\d)", s):
        digits = re.sub(r"\D", "", m.group(1))
        if digits:
            out.append(int(digits))
    return out


TX = {"Purchase": "Buy", "Sale": "Sell", "Sale (partial)": "Partial sale", "Exchange": "Exchange"}
NOISE = re.compile(r"^(# DESCRIPTION|RECEIVED OVER|30 DAYS AGO|PART # |Transactions$|.* - Page \d+$)")


def mdy(s: str) -> str | None:
    try:
        m, d, y = (int(x) for x in s.split("/"))
        return dt.date(y, m, d).isoformat()
    except (ValueError, AttributeError):
        return None


def parse_278t(text: str, names: dict, known: set) -> list[dict]:
    """Rows of an Integrity.gov-generated 278-T."""
    start = text.find("# DESCRIPTION TYPE DATE")
    if start < 0:
        return []
    body = text[start:]
    end = min([i for i in (body.find("\nEndnotes"), body.find("\nSummary of Contents")) if i > 0] or [len(body)])
    row_re = re.compile(r"^(\d+)\s+(.*?)\s*(?:See Endnote\s+)?(Purchase|Sale \(partial\)|Sale|Exchange)\s+"
                        r"(\d{2}/\d{2}/\d{4})\s+(Yes|No)\s*(.*)$")
    rows, cur = [], None
    for line in body[:end].splitlines():
        line = line.strip()
        if not line or NOISE.match(line):
            continue
        m = row_re.match(line)
        if m:
            vals = money_vals(m.group(6))
            cur = {"seq": int(m.group(1)), "asset": m.group(2).replace("See Endnote", "").strip(),
                   "tx": TX[m.group(3)], "date": mdy(m.group(4)),
                   "lo": vals[0] if vals else None, "hi": vals[1] if len(vals) > 1 else None,
                   "open": bool(vals) and len(vals) == 1 and m.group(6).rstrip().endswith("-")}
            if "Over" in m.group(6):
                cur["open"] = False
            rows.append(cur)
            continue
        if cur is None:
            continue
        tail = re.search(r"\$[\d,]+\s*$", line)
        if cur["open"] and tail:
            cur["hi"] = money_vals(tail.group(0))[0]
            cur["open"] = False
            line = line[:tail.start()].strip()
        if line:
            cur["asset"] = (cur["asset"] + " " + line).strip()
    for r in rows:
        r.pop("open", None)
        r["ticker"] = find_ticker(r["asset"], names, known)
    return rows


def _ocr_date(tok: str, latest: dt.date) -> str | None:
    """Scanned dates come through as e.g. '9110/2026' for 9/10/2026."""
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", tok)
    m2 = re.match(r"^(\d{1,2})/(\d{1,2})(\d{4})$", tok)
    if m:
        cands = [(int(m.group(1)), int(m.group(2)), int(m.group(3)))]
    elif m2:
        cands = [(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))]
    else:
        m = re.match(r"^(\d{3,5})/(\d{4})$", tok)
        if not m:
            return None
        s, y = m.group(1), int(m.group(2))
        cands = [(int(s[:i]), int(s[i + 1:]), y) for i in range(1, len(s) - 1) if s[i] in "1/"]
    best = None
    for mo, d, y in cands:
        try:
            day = dt.date(y, mo, d)
        except ValueError:
            continue
        if latest - dt.timedelta(days=400) <= day <= latest and (best is None or day > best):
            best = day
    return best.isoformat() if best else None


def _ocr_type(tok: str) -> str:
    t = tok.lower()
    if "exch" in t:
        return "Exchange"
    if re.search(r"sal|ale|alo|sol|^s|^\W*ulo", t):
        return "Sell"
    if re.search(r"rch|urc|cha|ase|aso|has|hos|oso|hoa|pur|pun|oun|our|nur|rdi|ulso|ourd", t):
        return "Buy"
    return "Unclear"


OCR_ROW = re.compile(r"^(?:\S{1,4}\s+)?(.+?)\s+(\S+)\s+(\d{1,2}/\d{1,2}/\d{4}|\d{3,5}/\d{4}|\d{1,2}/\d{5,6})\s+"
                     r"(?:[^\s\d$]{1,5}\s+){0,2}([$S]\s*\d.*)$")


def parse_278t_ocr(text: str, latest: dt.date, names: dict, known: set) -> list[dict]:
    """Rows of a scanned 278-T (the President's). Loose: [number] NAME type date [Yes/No] amount."""
    if "AMENDMENT TO EXECUTIVE BRANCH" in text[:400]:
        return []          # a letter changing a few amounts; the original report is listed separately
    rows = []
    for line in text.splitlines():
        m = OCR_ROW.match(line.strip())
        if not m:
            continue
        asset, tx = m.group(1).strip(), _ocr_type(m.group(2))
        if tx == "Unclear":
            asset = f"{asset} {m.group(2)}"
        vals = [v for v in money_vals(m.group(4)) if v >= 1000]
        rows.append({"seq": len(rows) + 1, "asset": asset, "tx": tx, "date": _ocr_date(m.group(3), latest),
                     "lo": vals[0] if vals else None, "hi": vals[1] if len(vals) > 1 else None})
    for r in rows:
        r["ticker"] = find_ticker(r["asset"], names, known)
    return rows


def parse_holdings(text: str, names: dict, known: set) -> list[dict]:
    """Stock and fund holdings with a ticker, from parts 2, 5 and 6 of an e-filed 278e."""
    out, on, cur = [], False, None
    row_re = re.compile(r"^(\d+(?:\.\d+)*)\s+(.*?)\s+(Yes|No|N/A)\s+(.*)$")

    def close():
        if cur and cur["asset"]:
            tk = find_ticker(cur["asset"], names, known)
            if tk:
                out.append({**cur, "ticker": tk})

    for line in text.splitlines():
        line = line.strip()
        h = re.match(r"^(\d)\.\s+(.*)$", line)
        if h and not row_re.match(line):
            close(); cur = None
            on = "Assets" in h.group(2)
            continue
        if not on or not line or NOISE.match(line) or line.startswith("# DESCRIPTION"):
            continue
        m = row_re.match(line)
        if m:
            close()
            rest = m.group(4)
            v2 = re.match(r"^\$([\d,]+)\s*-\s*\$([\d,]+)", rest)
            v1 = re.match(r"^(Over )?\$([\d,]+)", rest)
            lo = int((v2 or v1).groups()[-2 if v2 else -1].replace(",", "")) if (v2 or v1) else None
            hi = int(v2.group(2).replace(",", "")) if v2 else None
            cur = {"asset": m.group(2).replace("See Endnote", "").strip(), "lo": lo, "hi": hi,
                   "open": bool(v1) and not v2 and not v1.group(1)}
            continue
        if cur is None:
            continue
        lead = re.match(r"^\$[\d,]+", line)
        if cur["open"] and lead:
            cur["hi"] = money_vals(lead.group(0))[0]
            cur["open"] = False
            line = line[lead.end():]
        line = re.sub(r",\d{3}\)|\$[\d,]+|than \$?\d*|None \(or less|\(or less|Dividends|Capital Gains|Interest|"
                      r"Rent or Royalties|Not Applicable|Excepted Investment Fund|over \$\d+", " ", line)
        line = re.sub(r"\s+", " ", line).strip(" -")
        if line and len(cur["asset"]) < 160:
            cur["asset"] = f"{cur['asset']} {line}"
    close()
    seen, uniq = set(), []
    for i, h in enumerate(out, 1):
        h.pop("open", None)
        h["asset"] = re.sub(r"(\s*\))+\s*(AMOUNT)?$", ")", h["asset"]).replace("))", ")").strip()
        if h["asset"].count("(") < h["asset"].count(")"):
            h["asset"] = h["asset"].rstrip(")").strip()
        key = (h["ticker"], h["lo"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append({**h, "seq": i})
    return uniq


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2025-01-01", help="oldest 278-T report date to read")
    ap.add_argument("--budget", type=int, default=900, help="seconds to spend reading PDFs this run")
    a = ap.parse_args()
    con = connect()
    con.executescript(SCHEMA)
    con.execute("CREATE TABLE IF NOT EXISTS exec_meta (key TEXT PRIMARY KEY, value TEXT)")
    if (con.execute("SELECT value FROM exec_meta WHERE key = 'parser'").fetchone() or [None])[0] != PARSER_VERSION:
        con.execute("DELETE FROM exec_docs")
        con.execute("INSERT OR REPLACE INTO exec_meta VALUES ('parser', ?)", (PARSER_VERSION,))
        con.commit()
    t0 = time.time()

    idx = load_index()
    con.execute("DELETE FROM exec_index")
    con.executemany("INSERT INTO exec_index VALUES (?,?,?,?,?,?,?)",
                    [(r["name"], r["agency"], r["title"], r["level"], r["kind"], r["doc_date"], r["url"]) for r in idx])
    con.commit()
    trades = [r for r in idx if r["url"] and r["kind"].startswith("278 Transaction") and r["doc_date"] >= a.since]
    traders = {r["name"] for r in trades}
    latest = {}
    for r in idx:   # newest public holdings report for everyone who has public trades
        if r["url"] and r["name"] in traders and r["kind"].startswith(HOLDING_KINDS):
            if r["doc_date"] > latest.get(r["name"], {}).get("doc_date", ""):
                latest[r["name"]] = r
    have = {u for (u,) in con.execute("SELECT url FROM exec_docs")}
    todo = [r for r in sorted(trades, key=lambda r: r["doc_date"], reverse=True) if r["url"] not in have]
    todo += [r for r in latest.values() if r["url"] not in have]
    print(f"OGE: {len(idx)} reports listed; {len(trades)} public 278-T since {a.since}; "
          f"{len(latest)} holdings reports; {len(todo)} PDFs to read", flush=True)

    names, known = ticker_names(con)
    done = 0
    for r in todo:
        if time.time() - t0 > a.budget:
            print(f"  time budget reached; {len(todo) - done} PDFs left for the next run", flush=True)
            break
        try:
            raw = fetch(r["url"])
            text = pdf_text(raw) if raw else ""
        except Exception as e:  # one bad PDF shouldn't stop the rest
            print(f"  skip {r['url']}: {e}", flush=True)
            continue
        ocr = "Integrity.gov" not in text
        if os.environ.get("OGE_DUMP"):   # save the text, for checking the parser offline
            os.makedirs(os.environ["OGE_DUMP"], exist_ok=True)
            with open(os.path.join(os.environ["OGE_DUMP"], re.sub(r"\W+", "_", r["url"].split("$FILE/")[-1])[:120] + ".txt"),
                      "w", encoding="utf-8") as f:
                f.write(text)
        if r["kind"].startswith("278 Transaction"):
            latest_day = dt.date.fromisoformat(r["doc_date"])
            rows = parse_278t_ocr(text, latest_day, names, known) if ocr else parse_278t(text, names, known)
            con.execute("DELETE FROM exec_trades WHERE url = ?", (r["url"],))
            con.executemany("INSERT OR REPLACE INTO exec_trades VALUES (?,?,?,?,?,?,?,?)",
                            [(r["url"], x["seq"], x["asset"], x["ticker"], x["tx"], x["date"], x["lo"], x["hi"])
                             for x in rows])
        else:
            rows = parse_holdings(text, names, known) if not ocr else []
            con.execute("DELETE FROM exec_holdings WHERE url = ?", (r["url"],))
            con.executemany("INSERT OR REPLACE INTO exec_holdings VALUES (?,?,?,?,?,?)",
                            [(r["url"], x["seq"], x["asset"], x["ticker"], x["lo"], x["hi"]) for x in rows])
        con.execute("INSERT OR REPLACE INTO exec_docs VALUES (?,?,?,?,?,?,?,?,?)",
                    (r["url"], r["name"], r["agency"], r["title"], r["kind"], r["doc_date"], int(ocr), len(rows),
                     dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")))
        con.commit()
        done += 1
        print(f"  {r['doc_date']} {r['name']} · {r['kind']}: {len(rows)} rows{' (scan)' if ocr else ''}", flush=True)
    n = con.execute("SELECT COUNT(*) FROM exec_trades").fetchone()[0]
    print(f"OGE done: {done} PDFs read this run, {n} executive-branch trades stored", flush=True)


if __name__ == "__main__":
    main()
