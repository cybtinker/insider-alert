set -x
pip install --quiet numpy
python macro.py --out site-probe
mkdir -p probe-macro-out
cp site-probe/macro.json probe-macro-out/
for f in site-probe/graph/*.csv; do head -c 4000 "$f" > "probe-macro-out/$(basename $f).head"; wc -l "$f" >> probe-macro-out/sizes.txt; done
sqlite3 "$INSIDER_DB" "select series, count(*), min(period), max(period), sum(released is not null) from macro_obs group by series" > probe-macro-out/series.txt || true
sqlite3 "$INSIDER_DB" "select * from macro_events order by day desc limit 30" > probe-macro-out/fomc.txt || true
# rerun 1796580312
