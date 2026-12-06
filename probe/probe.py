import json, os, sqlite3, urllib.request, urllib.parse
out = {}
con = sqlite3.connect(os.environ["INSIDER_DB"])
for q in ["SELECT COUNT(*), MIN(pub), MAX(pub) FROM fr_rules", "SELECT kind, COUNT(*) FROM fr_rules GROUP BY kind",
          "SELECT ticker, COUNT(*), MIN(day), MAX(day) FROM etf_prices GROUP BY ticker",
          "SELECT name FROM sqlite_master WHERE type='table'", "SELECT COUNT(*) FROM committee_meetings"]:
    try: out[q] = con.execute(q).fetchall()
    except Exception as e: out[q] = str(e)
key = os.environ.get("CONGRESS_API_KEY", "")
def get(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 InsiderAlert", "Accept": "application/json"}), timeout=60) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": str(e)}
def trim(x, n=4):
    if isinstance(x, list): return [trim(i, n) for i in x[:n]]
    if isinstance(x, dict): return {k: trim(v, n) for k, v in x.items()}
    return x
cg = "https://api.congress.gov/v3"
out["bill_list"] = trim(get(f"{cg}/bill/118?format=json&limit=3&api_key={key}"))
out["bill_detail"] = trim(get(f"{cg}/bill/118/hr/2882?format=json&api_key={key}"))
out["bill_subjects"] = trim(get(f"{cg}/bill/118/hr/2882/subjects?format=json&api_key={key}"), 6)
out["bill_actions"] = trim(get(f"{cg}/bill/118/hr/2882/actions?format=json&limit=250&api_key={key}"), 40)
out["law_list"] = trim(get(f"{cg}/law/118?format=json&limit=3&api_key={key}"))
out["summaries"] = trim(get(f"{cg}/bill/118/hr/2882/summaries?format=json&api_key={key}"), 2)
p = [("per_page", "3"), ("conditions[type][]", "RULE"), ("conditions[significant]", "1")] + [("fields[]", f) for f in ("document_number", "title", "abstract", "action", "topics", "regulation_id_number_info", "significant", "cfr_references", "dates")]
out["fr"] = trim(get("https://www.federalregister.gov/api/v1/documents.json?" + urllib.parse.urlencode(p)), 3)
os.makedirs("probe-out", exist_ok=True)
json.dump(out, open("probe-out/probe.json", "w"), indent=1, default=str)
