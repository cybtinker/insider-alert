set -x
export PYTHONPATH=.
pip install --quiet numpy pyyaml
python bills.py --minutes 90
mkdir -p probe-out
python probe/dump.py
