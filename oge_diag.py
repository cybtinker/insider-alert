import sqlite3, os, re, random, sys
con = sqlite3.connect(sys.argv[1]); dump = sys.argv[2]
q = lambda s: list(con.execute(s))
print("TOTAL", q("select count(*), sum(ticker!=''), sum(tx_type='Unclear'), sum(trade_date is null), sum(amount_min is null) from exec_trades"))
for r in q("select d.name, d.ocr, count(*), sum(t.ticker!=''), sum(tx_type='Unclear'), sum(trade_date is null), sum(amount_min is null), sum(amount_max is null) from exec_trades t join exec_docs d using(url) group by d.name order by 3 desc"): print("P", r)
random.seed(1)
rows = q("select d.name, t.asset, t.ticker, t.tx_type, t.trade_date, t.amount_min, t.amount_max from exec_trades t join exec_docs d using(url)")
for r in random.sample(rows, 60): print("S", r)
for r in q("select d.name, d.kind, d.ocr, count(h.seq) from exec_docs d left join exec_holdings h using(url) where d.kind not like '278 Trans%' group by d.url order by 4 desc"): print("H", r)
hs = q("select d.name, h.asset, h.ticker, h.value_min, h.value_max from exec_holdings h join exec_docs d using(url)")
for r in random.sample(hs, min(50, len(hs))): print("HS", r)
for r in q("select url, name, doc_date from exec_docs where rows=0 and ocr=1"):
    f = os.path.join(dump, re.sub(r"\W+", "_", r[0].split("$FILE/")[-1])[:120] + ".txt")
    t = open(f).read() if os.path.exists(f) else "(missing)"
    print("ZERO", r, len(t)); print(t[:2500].replace("\n", " | "))
