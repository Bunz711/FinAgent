#!/bin/sh
set -eu
out=$(mktemp -d)
python -m pytest --junitxml="$out/tests.xml"
python -m evals.v11.verify
python -m evals.evidence --out "$out/evidence.json"
python -m evals.baseline --repeat 5 --out "$out/offline.json"
python deploy/check.py "$out/tests.xml" "$out/offline.json"
