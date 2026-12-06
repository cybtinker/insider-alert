set -x
pip install --quiet numpy
python rules.py --years 5
python bills.py --budget 7000
mkdir -p probe-out
python probe/dump.py
