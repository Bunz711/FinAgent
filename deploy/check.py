"""CI acceptance: missing test dependencies and new offline failures must be visible."""
import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

tests = list(ET.parse(sys.argv[1]).iter("testcase"))
if not tests or any(case.find("skipped") is not None for case in tests):
    raise SystemExit("Empty or skipped tests. Check pgserver, Chromium and Playwright.")
required = {"test_account_web_replay", "test_twenty_tasks_six_processes", "test_replay_and_exports",
            "test_all_prompts_and_stored_result_are_scoped",
            "test_worker_and_all_exports", "test_streaming_and_local_history"}
ran = {case.attrib["name"].split("[")[0] for case in tests}
if required - ran:
    raise SystemExit(f"Missing integration tests: {required - ran}")
report = json.loads(Path(sys.argv[2]).read_text())
cases = {"wrong_summary", "future", "normal", "empty", "mismatch", "unknown", "timeout", "bad_json", "retry"}
if Counter(row["case"] for row in report["runs"]) != {name: 5 for name in cases}:
    raise SystemExit("Expected five runs of each of the nine offline probes")
failures = Counter(row["case"] for row in report["runs"] if not row["passed"])
print("Executed", len(tests), "tests. Offline failures:", dict(failures))
if failures:
    raise SystemExit("New offline failures")
