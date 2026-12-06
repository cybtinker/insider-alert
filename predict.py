"""Which features of rules and bills actually predict industry moves?

Every significant federal rule and every bill that moved in Congress is
classified by policy.py (stimulus / restrictive / mixed, target industries,
direction per industry). Each (event, industry) pair is an observation: the
industry fund's return minus SPY from two trading days before the event to
5, 20 and 60 trading days after, compared with what that fund normally does
over a window of the same length ("abnormal" move).

Patterns are groups of observations sharing features: direction, stage
(proposed rule, final rule, bill reported, passed a chamber, law), industry,
and combinations. For each pattern:

  * Average abnormal move, how often it went the expected way, and how often
    it was a BIG move (beyond the fund's own 5th / 95th percentile, so 5% each
    way by chance). Big-move rate / 5% = "tail lift", the early-warning number.
  * A placebo test: the same events shifted together to 300 random other
    dates (so clusters of rules stay clustered). The p-value is how often the
    placebo looks at least as strong. This avoids the overconfident t-stats
    you get when rules cluster in the same weeks.
  * An out-of-sample check: patterns are found on the first two thirds of the
    history and then checked on the last third. Only "Held up" patterns are
    worth watching. Benjamini-Hochberg q-values correct for testing hundreds
    of patterns at once.

Nothing here is a forecast or investment advice. The point is to show
honestly which patterns survive and which are noise.
"""
from __future__ import annotations

import bisect
import datetime as dt
import math

import numpy as np

import policy

H = (-60, -20, 5, 20, 60)     # negative: the run-up BEFORE the event (to two days before it)
TAIL = 0.05
SHIFTS = 300
MIN_UNITS = 15
RNG = np.random.default_rng(12866)
STAGE_ORDER = ["Rule: Proposed", "Rule: Final", "Bill: Reported", "Bill: Passed House", "Bill: Passed Senate",
               "Bill: Law", "Bill: Vetoed"]


def _len(h: int) -> int:
    """Window length in trading days: after = from 2 days before to h days after; before = the |h| days up to that start."""
    return h + 1 if h > 0 else -h


def _off(h: int) -> int:
    return 0 if h > 0 else h


BASELINES = {
    "beta": "Market-adjusted: fund return minus SPY's return times the fund's beta (how much it usually moves with the market)",
    "own60": "Own recent trend: fund return minus its own average drift over the prior 60 trading days, in units of its recent volatility",
    "beta60": "Recent market link: fund return minus SPY's return times a beta re-estimated over the prior 60 trading days, in units of recent volatility",
}
LOOKBACK = 60


class Prices:
    """Abnormal return for every fund, start day and window length, plus each fund's normal range.

    mode picks what "normal" means (see BASELINES). Displayed moves (move()) are always the
    market-adjusted percentage so the page shows returns; the tests use the chosen mode.
    """

    def __init__(self, days: list[str], px: dict[str, dict[str, float]], mode: str = "beta"):
        self.days = days
        self.mode = mode
        self.T = len(days)
        spy = np.array([px["SPY"].get(d, np.nan) for d in days], dtype=float)
        self.funds = sorted(t for t in px if t != "SPY")
        self.fi = {f: i for i, f in enumerate(self.funds)}
        P = np.array([[px[f].get(d, np.nan) for d in days] for f in self.funds], dtype=float)
        with np.errstate(all="ignore"):
            rf = P[:, 1:] / P[:, :-1] - 1             # daily return from day t to t+1, stored at t
            rm = spy[1:] / spy[:-1] - 1
            self.beta = np.ones(len(self.funds))
            for i in range(len(self.funds)):
                ok = ~np.isnan(rf[i]) & ~np.isnan(rm)
                if ok.sum() > 120:
                    self.beta[i] = float(np.cov(rf[i][ok], rm[ok])[0, 1] / np.var(rm[ok], ddof=1))
        Ls = sorted({_len(h) for h in H} | {2, 6, 21})
        self.disp = {}
        for L in Ls:
            e = np.full((len(self.funds), self.T), np.nan)
            if self.T > L:
                e[:, :self.T - L] = (P[:, L:] / P[:, :-L] - 1) - self.beta[:, None] * (spy[L:] / spy[:-L] - 1)
            self.disp[L] = e
        if mode == "beta":
            self.ex = self.disp
        else:
            self.ex = self._rolling(rf, rm, Ls, mode)
        self.mean, self.lo, self.hi = {}, {}, {}
        for L, e in self.ex.items():
            with np.errstate(all="ignore"):
                self.mean[L] = np.nanmean(e, axis=1)
                self.lo[L] = np.nanpercentile(e, 100 * TAIL, axis=1)
                self.hi[L] = np.nanpercentile(e, 100 * (1 - TAIL), axis=1)

    def _rolling(self, rf, rm, Ls, mode):
        """Window move judged against the prior LOOKBACK days only, as a z-score."""
        F, N = rf.shape
        rf = np.nan_to_num(rf); rmz = np.nan_to_num(rm)[None, :].repeat(F, 0)
        c = lambda x: np.concatenate([np.zeros((F, 1)), np.cumsum(x, axis=1)], axis=1)
        Sf, Sm, Sff, Smm, Sfm = c(rf), c(rmz), c(rf * rf), c(rmz * rmz), c(rf * rmz)
        out = {}
        s = np.arange(self.T)
        lo = s - LOOKBACK
        ok = lo >= 0
        lo_c = np.clip(lo, 0, N); s_c = np.clip(s, 0, N)
        n = LOOKBACK
        with np.errstate(all="ignore"):
            mf = (Sf[:, s_c] - Sf[:, lo_c]) / n
            mm = (Sm[:, s_c] - Sm[:, lo_c]) / n
            vf = (Sff[:, s_c] - Sff[:, lo_c]) / n - mf ** 2
            vm = (Smm[:, s_c] - Smm[:, lo_c]) / n - mm ** 2
            cv = (Sfm[:, s_c] - Sfm[:, lo_c]) / n - mf * mm
            if mode == "own60":
                drift, sd, b = mf, np.sqrt(np.maximum(vf, 1e-12)), np.zeros_like(mf)
            else:
                b = cv / np.maximum(vm, 1e-12)
                drift = mf - b * mm
                sd = np.sqrt(np.maximum(vf - 2 * b * cv + b * b * vm, 1e-12))
            for L in Ls:
                e = np.full((F, self.T), np.nan)
                hi = np.clip(s + L, 0, N)
                valid = ok & (s + L <= N)
                wf = Sf[:, hi] - Sf[:, s_c]
                wm = Sm[:, hi] - Sm[:, s_c]
                z = (wf - b * wm - drift * L) / (sd * np.sqrt(L))
                e[:, valid] = z[:, valid]
                out[L] = e
        return out

    def start(self, date: str) -> int:
        return bisect.bisect_left(self.days, date) - 2

    def move(self, fund: str, s: int, h: int):
        L, s = _len(h), s + _off(h)
        if fund not in self.fi or s < 0 or s + L >= self.T:
            return None
        x = self.disp[L][self.fi[fund], s]
        return None if np.isnan(x) else float(x)


def _stats(P: Prices, f: np.ndarray, s: np.ndarray, sign: np.ndarray, h: int, shifts: np.ndarray | None):
    """Observed stats for units (fund index f, start s), and placebo p-values from shifted starts."""
    L, off = _len(h), _off(h)
    valid_n = P.T - L - 1
    if valid_n < 50:
        return None

    def measure(ss):
        ss = ss + off
        x = np.where(ss >= 0, P.ex[L][f, np.clip(ss, 0, P.T - 1)], np.nan)
        ok = ~np.isnan(x)
        if ok.sum() < 5:
            return None
        xa = x[ok] - P.mean[L][f[ok]]
        sg = sign[ok]
        return (xa.mean(), (x[ok] < P.lo[L][f[ok]]).mean(), (x[ok] > P.hi[L][f[ok]]).mean(),
                ((np.sign(xa) == sg) & (sg != 0)).sum() / max(1, (sg != 0).sum()), int(ok.sum()),
                (xa * sg).mean() if (sg != 0).any() else 0.0)

    obs = measure(s)
    if obs is None:
        return None
    avg, down, up, hit, n, signed = obs
    out = {"n": n, "avg": round(float(avg), 5), "down": round(float(down), 3), "up": round(float(up), 3),
           "hit": round(float(hit), 3) if (sign != 0).any() else None}
    if shifts is not None:
        pa, pd, pu, ps = 1, 1, 1, 1
        for k in shifts:
            m = measure((s + k) % valid_n + (-off))
            if m is None:
                continue
            pa += abs(m[0]) >= abs(avg)
            pd += m[1] >= down
            pu += m[2] >= up
            ps += m[5] >= signed
        t = len(shifts) + 1
        out.update({"p": round(pa / t, 4), "pdown": round(pd / t, 4), "pup": round(pu / t, 4), "psigned": round(ps / t, 4)})
    return out


def _bh(ps: list[float]) -> list[float]:
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    q = [1.0] * m
    prev = 1.0
    for rank, i in reversed(list(enumerate(order, 1))):
        prev = min(prev, ps[i] * m / rank)
        q[i] = prev
    return q


def _verdict(full, early, late, kind):
    """kind: 'p' (average move), 'pdown' or 'pup' (big moves)."""
    if not early or not late or early["n"] < 8 or late["n"] < 5:
        return "Too few"
    e_sig = early.get(kind, 1) < 0.05
    if kind == "p":
        same = (late["avg"] > 0) == (early["avg"] > 0)
        l_ok = same and late.get(kind, 1) < 0.10
    else:
        rate = "down" if kind == "pdown" else "up"
        l_ok = late[rate] > TAIL * 1.2 and late.get(kind, 1) < 0.15
    if e_sig and l_ok:
        return "Held up"
    if e_sig:
        return "Faded"
    if l_ok and late.get(kind, 1) < 0.05:
        return "New, unconfirmed"
    return "No signal"


def analyze(P: Prices, events: list[dict], today: str) -> dict:
    """events: dicts with date, src ('Rule'/'Bill'), stage, title, url, who, econ, cls (policy.classify output)."""
    obs = []      # one per (event, target fund)
    for ev in events:
        s = P.start(ev["date"])
        if s < 0:
            continue
        for tg in ev["cls"]["targets"]:
            if tg["fund"] not in P.fi:
                continue
            obs.append({"f": P.fi[tg["fund"]], "s": s, "date": ev["date"], "dir": tg["dir"], "ind": tg["ind"],
                        "stage": f"{ev['src']}: {ev['stage']}", "src": ev["src"], "econ": ev.get("econ", False), "conf": ev["cls"]["conf"]})
    if not obs:
        return {}
    dates = sorted(o["date"] for o in obs)
    split = dates[int(len(dates) * 2 / 3)]

    def keys(o):
        d, st, ind = o["dir"], o["stage"], o["ind"]
        yield ("dir",), (d,)
        yield ("stage",), (st,)
        yield ("ind",), (ind,)
        yield ("dir", "stage"), (d, st)
        yield ("dir", "ind"), (d, ind)
        yield ("dir", "stage", "ind"), (d, st, ind)
        yield ("src", "dir"), (o["src"], d)
        yield ("src", "dir", "ind"), (o["src"], d, ind)
        if o["econ"]:
            yield ("dir", "econ"), (d, "Economically significant")
        if o["conf"] == "High":
            yield ("dir", "conf"), (d, "Clear wording")

    groups = {}
    for o in obs:
        for kf, kv in keys(o):
            groups.setdefault((kf, kv), set()).add((o["f"], o["s"], o["date"] >= split, o["dir"]))

    shifts = RNG.integers(60, max(61, P.T - 200), size=SHIFTS)
    out, pvals = [], []
    for (kf, kv), units in groups.items():
        if len(units) < MIN_UNITS:
            continue
        u = sorted(units)
        f = np.array([x[0] for x in u]); s = np.array([x[1] for x in u]); late = np.array([x[2] for x in u])
        sign = np.array([1 if x[3] == "Stimulus" else -1 if x[3] == "Restrictive" else 0 for x in u])
        row = {"k": dict(zip(kf, kv)), "n": len(u), "n_late": int(late.sum()), "h": {}}
        for h in H:
            full = _stats(P, f, s, sign, h, shifts)
            if not full:
                continue
            e = _stats(P, f[~late], s[~late], sign[~late], h, shifts) if (~late).sum() >= 5 else None
            lt = _stats(P, f[late], s[late], sign[late], h, shifts) if late.sum() >= 5 else None
            row["h"][h] = {"all": full, "early": e, "late": lt,
                           "v": {k: _verdict(full, e, lt, k) for k in ("p", "pdown", "pup")}}
            for k in ("p", "pdown", "pup"):
                pvals.append((len(out), h, k, full[k]))
        if row["h"]:
            out.append(row)
    qs = _bh([p for *_, p in pvals])
    for (i, h, k, _), q in zip(pvals, qs):
        out[i]["h"][h]["all"]["q" + k[1:] if k != "p" else "q"] = round(q, 4)

    # Headline: does the stimulus/restrictive label predict the sign of the move? (all, rules only, bills only)
    head = {}
    for src in ("", "Rule", "Bill"):
        signed = [o for o in obs if o["dir"] in ("Stimulus", "Restrictive") and (not src or o["src"] == src)]
        uu = sorted({(o["f"], o["s"], o["date"] >= split, o["dir"]) for o in signed})
        if len(uu) < MIN_UNITS:
            continue
        f = np.array([x[0] for x in uu]); s = np.array([x[1] for x in uu]); late = np.array([x[2] for x in uu])
        sign = np.array([1 if x[3] == "Stimulus" else -1 for x in uu])
        head[src] = {h: {"all": _stats(P, f, s, sign, h, shifts),
                         "early": _stats(P, f[~late], s[~late], sign[~late], h, shifts) if (~late).sum() >= 5 else None,
                         "late": _stats(P, f[late], s[late], sign[late], h, shifts) if late.sum() >= 5 else None}
                     for h in H}

    n_tests = len(pvals)
    n_q = sum(1 for q in qs if q < 0.10)
    held = {h: sum(1 for r in out if h in r["h"] and "Held up" in r["h"][h]["v"].values()) for h in H}
    return {"split": split, "horizons": list(H), "tail": TAIL, "shifts": SHIFTS, "min_units": MIN_UNITS,
            "groups": out, "headline": head, "tests": n_tests, "pass_q10": n_q, "held": held,
            "obs": len(obs), "funds": {f: policy.INDUSTRY_FUND_NAMES.get(f, f) for f in P.funds},
            "industries": {**{k: {"name": v[0], "fund": v[1]} for k, v in policy.INDUSTRIES.items()},
                           **{"sector:" + f: {"name": n + " sector", "fund": f} for f, n in policy.SECTOR_NAMES.items()}}, "stages": STAGE_ORDER}


def active(P: Prices, events: list[dict], result: dict, today: str, days: int = 75) -> list[dict]:
    """Recent events with the history of the patterns they belong to, strongest warning first."""
    if not result:
        return []
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=days)).isoformat()
    idx = {}
    for r in result["groups"]:
        idx[tuple(sorted(r["k"].items()))] = r
    out = []
    for ev in events:
        if ev["date"] < cutoff:
            continue
        st = f"{ev['src']}: {ev['stage']}"
        for tg in ev["cls"]["targets"]:
            best = None
            for k in ({"dir": tg["dir"], "stage": st, "ind": tg["ind"]}, {"dir": tg["dir"], "ind": tg["ind"]},
                      {"dir": tg["dir"], "stage": st}):
                r = idx.get(tuple(sorted(k.items())))
                if not r or 20 not in r["h"]:
                    continue
                a = r["h"][20]
                score = 0
                for kind, rate in (("pdown", "down"), ("pup", "up")):
                    if a["v"][kind] == "Held up":
                        score = max(score, a["all"][rate] / TAIL)
                if a["v"]["p"] == "Held up":
                    score = max(score, 1.2)
                if score and (not best or score > best[0]):
                    best = (score, k, a)
            if not best:
                continue
            score, k, a = best
            s = P.start(ev["date"])
            out.append({"date": ev["date"], "src": ev["src"], "stage": ev["stage"], "title": ev["title"], "url": ev["url"],
                        "who": ev.get("who", ""), "fund": tg["fund"], "ind": tg["ind"], "dir": tg["dir"],
                        "pattern": k, "hist": {"n": a["all"]["n"], "avg": a["all"]["avg"], "down": a["all"]["down"],
                                               "up": a["all"]["up"], "v": a["v"]},
                        "lift": round(score, 2), "level": "High" if score >= 3 else "Elevated" if score >= 2 else "Watch",
                        "so_far": [P.move(tg["fund"], s, h) for h in (1, 5, 20)]})
    out.sort(key=lambda r: (-r["lift"], r["date"]), reverse=False)
    return out[:80]


def round_or_none(x, n=5):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x, n)
