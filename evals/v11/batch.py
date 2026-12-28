import csv
import hashlib
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from evals import annual
from evals.live import run

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]
with (BASE/"new.csv").open() as f:
    DATA = {**annual.DATA, **{(r["code"], int(r["year"])):r for r in csv.DictReader(f)}}
TEST = [("000651",2023), ("000651",2024), ("600690",2024)]
CASES = annual.KEYS + TEST


def freeze():
    paths = [BASE/"PROTOCOL.md", BASE/"new.csv", BASE/"batch.py",
             *[REPO/"evals"/n for n in ("annual.csv","annual.py","live.py","score.py")],
             *sorted((REPO/"src").rglob("*.py"))]
    return {str(p.relative_to(REPO)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def execute(job):
    code, year, rep = job
    dest = BASE/"runs"/f"{code}-{year}-{rep}"
    if dest.exists():
        raise FileExistsError(dest)
    with patch.object(annual, "DATA", DATA):
        wm = annual.sample(code, year)
    try:
        run(dest, wm=wm)
    except Exception as e:
        dest.mkdir(parents=True, exist_ok=True)
        (dest/"failure.txt").write_text(type(e).__name__)
    (dest/"finished.txt").write_text(datetime.now().astimezone().isoformat())


if __name__ == "__main__":
    lock = BASE/"protocol.lock.json"
    if sys.argv[1:] == ["--freeze"]:
        with lock.open("x") as f:
            json.dump(freeze(), f, indent=2)
    elif sys.argv[1:] == ["--live"]:
        if freeze() != json.loads(lock.read_text()):
            sys.exit("Protocol drift")
        env = dotenv_values(".env")
        if any(env[f"LLM_{k}_MODEL"] != "deepseek-flash" for k in "AB"):
            sys.exit("Model drift")
        with ProcessPoolExecutor(3) as pool:
            for rep in range(1,4):
                jobs = [(c,y,rep) for c,y in CASES]
                random.Random(711+rep).shuffle(jobs)
                list(pool.map(execute, jobs))
    else:
        sys.exit("Use --freeze or --live")
