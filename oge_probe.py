import json, re, urllib.request, urllib.parse, io
import pdfplumber
UA = {"User-Agent": "InsiderAlert research (GitHub Actions)"}
API = "https://extapps2.oge.gov/201/Presiden.nsf/API.xsp/v3/rest"
def get(url): return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120).read()
def page(search):
    out, start = [], 0
    while True:
        d = json.loads(get(API + "?" + urllib.parse.urlencode({"search[value]": search, "start": start, "length": 100})))
        out += d["data"]; start += 100
        if start >= d["recordsFiltered"] or not d["data"]: return out
for who, kind, n in [("Trump, Donald", "278 Transaction", 2), ("Kratsios", "278 Transaction", 1), ("Warsh", "278 Transaction", 1), ("Lutnick", "Nominee 278", 1), ("Bessent", "", 3)]:
    rows = [r for r in page(who) if "$FILE" in r["type"] and kind in r["type"]]
    rows.sort(key=lambda r: r["docDate"], reverse=True)
    print("#####", who, [(r["docDate"][:10], re.sub("<[^>]+>", "", r["type"])) for r in rows][:8])
    for r in rows[:n]:
        url = re.search(r"href='([^']+)'", r["type"]).group(1).replace("\\/", "/")
        pdf = pdfplumber.open(io.BytesIO(get(url)))
        t = "\n".join((p.extract_text() or "") for p in pdf.pages)
        i = t.find("Transactions\n") if "278-T" in t[:300] else 0
        print("=====", r["name"], url, "pages", len(pdf.pages)); print(t[i:i+5000] if i else t[:9000])
