set -x
export PYTHONPATH=.
pip install --quiet numpy
python bills.py --budget 9000 --minutes 150
python committees.py || true
mkdir -p probe-out
python probe/dump.py
