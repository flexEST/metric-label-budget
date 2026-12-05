"""Run both CLI scenarios and assert that each gives the expected result."""
import json
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent
for name, expected in (("healthy", 0), ("regression", 1)):
    run = subprocess.run(
        [sys.executable, str(HERE.parent / "metric_label_budget.py"),
         str(HERE / "baseline.prom"), str(HERE / f"{name}.prom"),
         "--budget", str(HERE / "budget.json"), "--require-budget"],
        capture_output=True, text=True, check=False,
    )
    if run.returncode != expected:
        raise SystemExit(f"{name}: unexpected exit {run.returncode}: {run.stderr or run.stdout}")
    result = json.loads(run.stdout)
    if result["passed"] != (expected == 0):
        raise SystemExit(f"{name}: unexpected report: {result}")
    row = next(metric for metric in result["metrics"] if metric["metric"] == "http_requests_total")
    constraints = {item["constraint"] for item in row["violations"]}
    if name == "regression" and (row["new_series"] != 4 or constraints != {
        "max_series", "max_new_series", "max_label_values",
    }):
        raise SystemExit(f"{name}: missing regression evidence: {row}")
    print(f"{name}: exit {expected}; HTTP series {row['baseline_series']} -> "
          f"{row['candidate_series']}, {row['new_series']} new")
