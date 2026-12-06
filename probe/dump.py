import json, os, sqlite3, random
import rules, policy
con = sqlite3.connect(os.environ["INSIDER_DB"])
s = rules.study(con)
json.dump(s, open("probe-out/rules-study.json", "w"))
rows = con.execute("SELECT doc, pub, kind, title, abstract, topics, agencies, priority FROM fr_rules ORDER BY RANDOM() LIMIT 150").fetchall()
out = []
for doc, pub, kind, title, abstract, topics, ags, prio in rows:
    c = policy.classify(title, abstract or "", " ".join(json.loads(topics or "[]")), fallback=rules.sectors_for(json.loads(ags or "[]")))
    out.append({"title": title, "abstract": (abstract or "")[:300], "prio": prio, "dir": c["dir"], "conf": c["conf"], "cues": c["cues"],
                "t": [(t["ind"], t["dir"]) for t in c["targets"]]})
json.dump(out, open("probe-out/rule-samples.json", "w"), indent=1)
try:
    import bills
    ev = bills.events(con)
    random.seed(2); smp = random.sample(ev, min(120, len(ev)))
    json.dump([{"title": b["title"], "step": b["step"], "area": b["area"], "summary": b["summary"][:300],
                "c": policy.classify(b["title"], b["summary"], " ".join(b["subjects"]), policy_area=b["area"])} for b in smp],
              open("probe-out/bill-samples.json", "w"), indent=1)
    st = con.execute("SELECT stage, COUNT(*), SUM(detail_at IS NOT NULL) FROM bills GROUP BY stage").fetchall()
    json.dump({"stages": st, "events": con.execute("SELECT step, COUNT(*) FROM bill_events GROUP BY step").fetchall()}, open("probe-out/bill-counts.json", "w"))
except Exception as e:
    print("bills", e)
