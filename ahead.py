"""Did insiders or officials trade an industry ahead of a rule or bill?

For each rule or bill step and each industry it targets, this counts open-market
trades in that industry's companies in the 30 days BEFORE the event:

  * Company insiders (Form 4 open-market buys P and sales S)
  * Officials: members of Congress (House PTRs, Senate when present) and
    executive-branch officials (OGE 278-T)

A trade is "aligned" when it would have paid off if the label was right:
selling before a restrictive rule, buying before a stimulus one. The test asks
whether aligned trading before events is higher than in an ordinary 30-day
window for the same industry, using the same placebo idea as predict.py: the
events are moved together to random other dates inside the period we have
trade data for, and we count how often the placebo looks as strong.

Coverage is the catch. Insider history only goes back as far as the Form 4
backfill, and House trades to the start of the PTR backfill, so this answers
for recent events first and gets sharper as history builds up. The page says
how many events each answer rests on.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3

import numpy as np

import policy

WINDOW = 30           # calendar days before the event (the event day itself not included)
SHIFTS = 300
RNG = np.random.default_rng(278)


def _day(s):
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def load_trades(con) -> list[dict]:
    """Open-market trades with an industry: who, group (insider/official), ticker, day, +1 buy / -1 sell."""
    ind = {}
    try:
        for tk, sic in con.execute("SELECT ticker, sic FROM ticker_industry"):
            k = policy.sic_industry(sic)
            if k:
                ind[tk.upper()] = k
    except sqlite3.OperationalError:
        return []
    out = []

    def add(group, who, tk, day, side, size=None):
        k = ind.get((tk or "").upper())
        d = _day(day)
        if k and d and side:
            out.append({"g": group, "who": who, "tk": tk.upper(), "ind": k, "d": d, "side": side, "size": size})

    try:
        for tk, day, code, who, val in con.execute(
                """SELECT f.ticker, t.trans_date, t.code, f.filer_name, t.value FROM transactions t
                   JOIN filings f ON f.accession = t.accession
                   WHERE t.code IN ('P','S') AND t.is_derivative = 0 AND f.ticker IS NOT NULL"""):
            add("Insiders", who, tk, day, 1 if code == "P" else -1, val)
    except sqlite3.OperationalError:
        pass
    side = lambda tx: 1 if (tx or "").startswith("Buy") or tx == "Purchase" else -1 if (tx or "").startswith(("Sell", "Sale", "Partial")) else 0
    try:
        for tk, day, tx, who, lo, hi in con.execute(
                """SELECT t.ticker, t.trade_date, t.tx_type, f.member, t.amount_min, t.amount_max FROM congress_trades t
                   JOIN congress_filings f ON f.filing_id = t.filing_id WHERE t.ticker IS NOT NULL"""):
            add("Officials", who, tk, day, side(tx), hi or lo)
    except sqlite3.OperationalError:
        pass
    try:
        for tk, day, tx, who, lo, hi in con.execute(
                """SELECT t.ticker, t.trade_date, t.tx_type, d.name, t.amount_min, t.amount_max FROM exec_trades t
                   JOIN exec_docs d ON d.url = t.url WHERE t.ticker IS NOT NULL"""):
            add("Officials", who, tk, day, side(tx), hi or lo)
    except sqlite3.OperationalError:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    senate = os.path.join(here, "data", "senate.json")
    if os.path.exists(senate):
        try:
            for r in json.load(open(senate, encoding="utf-8")).get("reports", {}).values():
                for t in r.get("trades") or []:
                    add("Officials", r.get("member") or r.get("name") or "Senator", t.get("ticker"), t.get("date") or t.get("trade_date"),
                        side(t.get("type") or t.get("tx_type")))
        except (ValueError, OSError):
            pass
    return out


def study(events: list[dict], trades: list[dict], today: str) -> dict | None:
    """events: classified events from rules.classified_events. Returns pre-event trading stats and examples."""
    if not trades:
        return None
    groups = sorted({t["g"] for t in trades})
    res = {"window": WINDOW, "groups": {}, "examples": {}}
    ind_keys = sorted({t["ind"] for t in trades})
    ii = {k: i for i, k in enumerate(ind_keys)}
    for g in groups:
        tg = [t for t in trades if t["g"] == g]
        # Start where the history gets dense (a few old filings shouldn't stretch the baseline).
        ds = sorted(t["d"] for t in tg)
        d0 = ds[len(ds) // 50]
        d1 = min(max(t["d"] for t in tg), dt.date.fromisoformat(today))
        span = (d1 - d0).days + 1
        if span < 120:
            continue
        # Daily buy and sell counts per industry (distinct person, ticker, day, side).
        buys = np.zeros((len(ind_keys), span)); sells = np.zeros((len(ind_keys), span))
        for who, tk, d, side, k in {(t["who"], t["tk"], t["d"], t["side"], t["ind"]) for t in tg}:
            j = (d - d0).days
            if 0 <= j < span:
                (buys if side > 0 else sells)[ii[k], j] += 1
        cb = np.concatenate([np.zeros((len(ind_keys), 1)), np.cumsum(buys, axis=1)], axis=1)
        cs = np.concatenate([np.zeros((len(ind_keys), 1)), np.cumsum(sells, axis=1)], axis=1)

        def window(k_idx, end):           # trades in [end-WINDOW, end) for arrays of industries and end offsets
            lo = np.clip(end - WINDOW, 0, span); hi = np.clip(end, 0, span)
            return cb[k_idx, hi] - cb[k_idx, lo], cs[k_idx, hi] - cs[k_idx, lo]

        obs = []
        for ev in events:
            d = _day(ev["date"])
            if not d:
                continue
            end = (d - d0).days
            if end - WINDOW < 0 or end > span:
                continue
            for t in ev["cls"]["targets"]:
                if t["ind"] in ii and t["dir"] in ("Stimulus", "Restrictive"):
                    obs.append((ii[t["ind"]], end, 1 if t["dir"] == "Stimulus" else -1, ev, t))
        if len(obs) < 10:
            res["groups"][g] = {"n": len(obs), "from": d0.isoformat(), "to": d1.isoformat()}
            continue
        # Normal aligned trading per industry: average over every 30-day window in the period.
        ends = np.arange(WINDOW, span + 1)
        k_all = np.array([o[0] for o in obs]); e_all = np.array([o[1] for o in obs]); sg = np.array([o[2] for o in obs])

        def measure(kk, ee, ss):
            b, s = window(kk, ee)
            aligned = np.where(ss > 0, b, s); against = np.where(ss > 0, s, b)
            tot = aligned + against
            share = np.where(tot > 0, aligned / np.maximum(tot, 1), np.nan)
            return aligned.mean(), against.mean(), np.nanmean(share) if (tot > 0).any() else np.nan, (tot > 0).sum()

        out = {"from": d0.isoformat(), "to": d1.isoformat(), "by": {}}
        for label, mask in (("all", np.ones(len(obs), bool)), ("Stimulus", sg > 0), ("Restrictive", sg < 0)):
            if mask.sum() < 10:
                continue
            kk, ee, ss = k_all[mask], e_all[mask], sg[mask]
            al, ag, sh, nt = measure(kk, ee, ss)
            # Baseline: same industries and labels, random 30-day windows in the period.
            pal = psh = 1
            base_al, base_sh = [], []
            for _ in range(SHIFTS):
                re = RNG.choice(ends, size=len(ee))
                bal, _, bsh, _ = measure(kk, re, ss)
                base_al.append(bal); base_sh.append(bsh)
                pal += bal >= al
                psh += (not np.isnan(bsh)) and not np.isnan(sh) and bsh >= sh
            out["by"][label] = {"n": int(mask.sum()), "with_trades": int(nt), "aligned": round(float(al), 3),
                                "against": round(float(ag), 3),
                                "share": None if np.isnan(sh) else round(float(sh), 3),
                                "normal_aligned": round(float(np.mean(base_al)), 3),
                                "normal_share": round(float(np.nanmean(base_sh)), 3) if base_sh else None,
                                "p": round(pal / (SHIFTS + 1), 4), "p_share": round(psh / (SHIFTS + 1), 4)}
        res["groups"][g] = out
        # Examples: aligned trades in the 30 days before each event in the last 150 days.
        cutoff = dt.date.fromisoformat(today) - dt.timedelta(days=150)
        byind = {}
        for t in tg:
            byind.setdefault(t["ind"], []).append(t)
        for _, end, sgn, ev, tgt in obs:
            d = _day(ev["date"])
            if d < cutoff:
                continue
            hits = [t for t in byind.get(tgt["ind"], []) if d - dt.timedelta(days=WINDOW) <= t["d"] < d and t["side"] == sgn]
            if not hits:
                continue
            hits.sort(key=lambda t: -(t["size"] or 0))
            key = ev["id"]
            ex = res["examples"].setdefault(key, [])
            for t in hits[:5]:
                ex.append({"g": g, "who": t["who"], "tk": t["tk"], "ind": t["ind"], "d": t["d"].isoformat(),
                           "side": "Buy" if t["side"] > 0 else "Sell", "size": t["size"]})
            if len(hits) > 5:
                ex.append({"g": g, "more": len(hits) - 5, "ind": tgt["ind"]})
    return res
