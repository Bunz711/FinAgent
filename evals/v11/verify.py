"""Verify published observations offline, including safety failures."""
import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def validate():
    frozen = json.loads((ROOT/"artifacts.json").read_text())
    for rel, sha in frozen.items():
        if hashlib.sha256((ROOT/rel).read_bytes()).hexdigest()!=sha:
            raise ValueError(f"Hash mismatch: {rel}")
    data = json.loads((ROOT/"summary.json").read_text())
    load = json.loads((ROOT/"load.json").read_text())
    faults = json.loads((ROOT/"offline.json").read_text())
    if len(data["runs"])!=27 or len(faults["runs"])!=45:
        raise ValueError("Incomplete experiment")
    for g in load:
        counts = Counter(x["status"] for x in g["rows"])
        if len(g["rows"])!=20*g["concurrency"] or counts!=g["counts"]:
            raise ValueError("Request count mismatch")
    print("Verified artifacts:",len(frozen))
    print("Stable core:",sum(g["passed"]==3 for g in data["groups"]),"/9")
    print("Sentiment drift:",sum(len(set(g["sentiments"]))>1 for g in data["groups"]),"/9")
    print("Safety failures:",Counter(r["case"] for r in faults["runs"] if not r["passed"]))
    print("HTTP:",sum((Counter(g["counts"]) for g in load),Counter()))


if __name__=="__main__":
    validate()
