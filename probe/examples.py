import json, os, sqlite3, bisect
import rules, policy, predict
con = sqlite3.connect(os.environ["INSIDER_DB"])
px = {}
for t, d, c in con.execute("SELECT ticker, day, close FROM etf_prices ORDER BY day"):
    px.setdefault(t, {})[d] = c
days = sorted(px["SPY"])
P = predict.Prices(days, px)
rows = con.execute("SELECT doc, pub, kind, title, agencies, url FROM fr_rules ORDER BY pub").fetchall()
texts = {r[0]: r[1:] for r in con.execute("SELECT doc, abstract, topics, priority FROM fr_rules")}
evs = rules.classified_events(con, rows, texts)
out = []
for ev in evs:
    if ev["src"] != "Rule":
        continue
    for t in ev["cls"]["targets"]:
        if t["ind"] == "utilities" and t["dir"] == "Restrictive":
            s = P.start(ev["date"])
            f = P.fi["XLU"]
            def ab(h):
                m = P.move("XLU", s, h)
                L = predict._len(h)
                return None if m is None else round(100 * (m - float(P.mean[L][f])), 2)
            out.append({"date": ev["date"], "stage": ev["stage"], "title": ev["title"], "who": ev["who"], "cues": ev["cls"]["cues"],
                        "pre20": ab(-20), "post5": ab(5), "post20": ab(20),
                        "bigdown_pre20": (P.move("XLU", s, -20) or 0) < float(P.lo[20][f]),
                        "bigup_post5": (P.move("XLU", s, 5) or 0) > float(P.hi[6][f])})
print("N", len(out))
for o in out:
    print("EX", json.dumps(o))
