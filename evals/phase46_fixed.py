"""Paid fixed-workflow control using the same six document-linked snapshots."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from evals.evidence import KEYS, linked_sample
from evals.live import run


def fixed(job):
    path, code, year = job
    run(path / f"{code}-{year}", wm=linked_sample(code, year))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, required=True)
    args = parser.parse_args()
    args.live.mkdir()
    with ProcessPoolExecutor(2) as pool:
        list(pool.map(fixed, [(args.live, c, y) for c, y in KEYS]))
