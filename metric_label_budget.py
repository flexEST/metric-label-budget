"""Compare Prometheus text exposition against local cardinality budgets."""
import argparse
import json
from pathlib import Path
import re
import sys

METRIC = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
LABEL = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
SUFFIX = re.compile(
    r"[ \t]+(?:NaN|[+-]?Inf|[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"(?:[ \t]+[+-]?[0-9]+)?[ \t]*"
)
ESCAPES = {'"': '"', "\\": "\\", "n": "\n"}


def parse_sample(line):
    """Return (metric name, sorted nonempty labels), or raise ValueError."""
    head = METRIC.match(line)
    if head is None:
        raise ValueError("unsupported metric name or exposition format")
    i, labels = head.end(), {}

    def skip_space():
        nonlocal i
        while i < len(line) and line[i] in " \t":
            i += 1

    if line[i:i + 1] == "{":
        i += 1
        skip_space()
        while line[i:i + 1] != "}":
            match = LABEL.match(line, i)
            if match is None:
                raise ValueError("expected a label name or closing brace")
            name, i = match.group(), match.end()
            if name in labels or name == "__name__":
                raise ValueError(f"invalid or duplicate label: {name}")
            skip_space()
            if line[i:i + 1] != "=":
                raise ValueError("expected '=' after label name")
            i += 1
            skip_space()
            if line[i:i + 1] != '"':
                raise ValueError("expected a quoted label value")
            i += 1
            value = []
            while i < len(line) and line[i] != '"':
                char = line[i]
                i += 1
                if char == "\\":
                    escape = line[i:i + 1]
                    if escape not in ESCAPES:
                        raise ValueError("invalid label escape")
                    char = ESCAPES[escape]
                    i += 1
                value.append(char)
            if i == len(line):
                raise ValueError("unterminated label value")
            labels[name] = "".join(value)
            i += 1
            skip_space()
            if line[i:i + 1] == ",":
                i += 1
                skip_space()
            elif line[i:i + 1] != "}":
                raise ValueError("expected ',' or '}' after label value")
        i += 1
    if not SUFFIX.fullmatch(line[i:]):
        raise ValueError("invalid sample value or timestamp (only Prometheus text 0.0.4 supported)")
    # Prometheus treats empty label values as equivalent to absent labels.
    return head.group(), tuple(sorted((key, value) for key, value in labels.items() if value))


def read_inventory(path):
    data = {}
    with path.open(encoding="utf-8") as stream:
        for number, raw in enumerate(stream, 1):
            line = raw.rstrip("\n").lstrip(" \t")
            if not line or line.startswith("#"):
                continue
            try:
                name, labels = parse_sample(line)
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            data.setdefault(name, set()).add(labels)
    return data


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate budget key: {key}")
        result[key] = value
    return result


def valid_limit(value):
    return type(value) is int and value >= 0


def read_budgets(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not isinstance(data, dict) or set(data) != {"metrics"} or not isinstance(data["metrics"], dict):
        raise ValueError("budget must be an object with a 'metrics' object")
    accepted = {"max_series", "max_new_series", "max_label_values"}
    for metric, budget in data["metrics"].items():
        if not METRIC.fullmatch(metric) or not isinstance(budget, dict) or not budget or set(budget) - accepted:
            raise ValueError(f"invalid metric budget: {metric}")
        for field in ("max_series", "max_new_series"):
            if field in budget and not valid_limit(budget[field]):
                raise ValueError(f"{metric}: {field} must be a nonnegative integer")
        if "max_label_values" in budget:
            labels = budget["max_label_values"]
            if not isinstance(labels, dict) or not labels or any(
                not LABEL.fullmatch(key) or key == "__name__" or not valid_limit(limit)
                for key, limit in labels.items()
            ):
                raise ValueError(f"{metric}: invalid max_label_values mapping")
    if not data["metrics"]:
        raise ValueError("budget does not define any metrics")
    return data["metrics"]


def label_counts(series):
    values = {}
    for identity in series:
        for key, value in identity:
            values.setdefault(key, set()).add(value)
    return {key: len(values[key]) for key in sorted(values)}


def build_report(baseline, candidate, budgets, require_budget=False):
    reports = []
    for name in sorted(baseline.keys() | candidate.keys() | budgets.keys()):
        old, new = baseline.get(name, set()), candidate.get(name, set())
        budget = budgets.get(name, {})
        old_counts, new_counts = label_counts(old), label_counts(new)
        checks = {
            "max_series": len(new),
            "max_new_series": len(new - old),
        }
        violations = [
            {"constraint": key, "observed": checks[key], "limit": budget[key]}
            for key in checks if key in budget and checks[key] > budget[key]
        ]
        for key, limit in sorted(budget.get("max_label_values", {}).items()):
            actual = new_counts.get(key, 0)
            if actual > limit:
                violations.append({"constraint": "max_label_values", "label": key,
                                   "observed": actual, "limit": limit})
        if require_budget and name in candidate and name not in budgets:
            violations.append({"constraint": "missing_budget"})
        labels = {
            key: {"baseline": old_counts.get(key, 0), "candidate": new_counts.get(key, 0),
                  "delta": new_counts.get(key, 0) - old_counts.get(key, 0)}
            for key in sorted(old_counts.keys() | new_counts.keys()
                              | budget.get("max_label_values", {}).keys())
        }
        reports.append({
            "metric": name, "budgeted": name in budgets, "baseline_series": len(old),
            "candidate_series": len(new), "series_delta": len(new) - len(old),
            "new_series": len(new - old), "removed_series": len(old - new),
            "labels": labels, "violations": violations,
        })
    return {"passed": not any(row["violations"] for row in reports), "metrics": reports}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--budget", required=True, type=Path)
    parser.add_argument("--require-budget", action="store_true",
                        help="fail if any candidate metric lacks a budget")
    args = parser.parse_args(argv)
    try:
        baseline, candidate = read_inventory(args.baseline), read_inventory(args.candidate)
        budgets = read_budgets(args.budget)
    except (OSError, ValueError) as exc:
        print(f"metric-label-budget: {exc}", file=sys.stderr)
        return 2
    if not candidate:
        print("metric-label-budget: candidate contains no samples", file=sys.stderr)
        return 2
    report = build_report(baseline, candidate, budgets, args.require_budget)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
