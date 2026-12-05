import json, re, urllib.request, urllib.parse, collections, io, sys
UA = {"User-Agent": "InsiderAlert research (GitHub Actions)"}
API = "https://extapps2.oge.gov/201/Presiden.nsf/API.xsp/v3/rest"
def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120).read()
def page(search):
    out, start = [], 0
    while True:
        d = json.loads(get(API + "?" + urllib.parse.urlencode({"search[value]": search, "start": start, "length": 100})))
        out += d["data"]; start += 100
        if start >= d["recordsFiltered"] or not d["data"]: return out
rows = page("278 Transaction"); print("total got", len(rows))
direct = [r for r in rows if "$FILE" in r["type"]]
print("direct links", len(direct))
recent = [r for r in rows if r["docDate"] >= "2025-01-20"]
rd = [r for r in recent if "$FILE" in r["type"]]
print("since 2025-01-20:", len(recent), "direct:", len(rd))
print("direct by agency (recent):", collections.Counter(r["agency"] for r in rd).most_common(25))
print("all by agency (recent):", collections.Counter(r["agency"] for r in recent).most_common(25))
print("direct by docDate month:", sorted(collections.Counter(r["docDate"][:7] for r in direct).items())[-24:])
for r in sorted(rd, key=lambda r: r["docDate"])[-15:]:
    print(r["docDate"][:10], r["name"], "|", r["agency"], "|", r["title"])
# also whole collection: direct-link doc types
allr = page("")
print("whole collection", len(allr))
print(collections.Counter(re.sub(r"<[^>]+>|\(.*?\)|OGE-\S+", "", r["type"]).strip()[:30] + (" D" if "$FILE" in r["type"] else " R") for r in allr).most_common(30))
import pdfplumber
for r in sorted(rd, key=lambda r: r["docDate"])[-3:]:
    url = re.search(r"href='([^']+)'", r["type"]).group(1).replace("\\/", "/")
    pdf = pdfplumber.open(io.BytesIO(get(url)))
    t = "\n".join((p.extract_text() or "") for p in pdf.pages)
    print("=====", r["name"], url, "pages", len(pdf.pages), "chars", len(t)); print(t[:3500])
print("===== 201 form")
print(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", get("https://extapps2.oge.gov/201/Presiden.nsf/201%20Request?OpenForm&Filer=Kenny").decode("utf-8","replace")))[-6000:])
wh = [r for r in rows if r["agency"] == "White House Office" and r["docDate"] >= "2025-01-20"]
print("WH since 2025-01-20", len(wh), "direct", sum("$FILE" in r["type"] for r in wh))
print(collections.Counter(r["name"] for r in wh).most_common(40))
