from pathlib import Path
import tempfile
import subprocess
import sys
import unittest

from metric_label_budget import build_report, parse_sample, read_budgets, read_inventory


HERE = Path(__file__).resolve().parents[1]


class MetricLabelBudgetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def fixture(self, content):
        path = self.directory / "fixture"
        path.write_text(content, encoding="utf-8")
        return path

    def test_escaping_and_timestamps(self):
        name, labels = parse_sample(r'requests{route="quote\"slash\\newline\n", zone="Bakü",} +1.03e-2 123')
        self.assertEqual(name, "requests")
        self.assertEqual(labels, (("route", 'quote"slash\\newline\n'), ("zone", "Bakü")))

    def test_dedup_order_empty_labels_and_timestamp(self):
        path = self.fixture('# TYPE x gauge\nx{z="q",a="v"} 3\nx{a="v",z="q",other=""} 4 123\nx{} NaN\nx +Inf\n')
        self.assertEqual(read_inventory(path), {"x": {(), (("a", "v"), ("z", "q"))}})

    def test_bad_exposition_reports_actual_line(self):
        path = self.fixture('# comment\nx 2\nx{a="x",a="y"} 1\n')
        with self.assertRaisesRegex(ValueError, r":3: invalid or duplicate label"):
            read_inventory(path)

    def test_unsupported_exemplars_fail_instead_of_partial_inventory(self):
        with self.assertRaisesRegex(ValueError, "invalid sample value"):
            parse_sample('x 1 # {trace_id="abcd"} 1')

    def test_invalid_budget_rejects_typos_booleans_and_duplicates(self):
        for text in ('{"metrics":{"x":{"max_serires":2}}}',
                     '{"metrics":{"x":{"max_series":true}}}',
                     '{"metrics":{"x":{"max_label_values":{"__name__":2}}}}',
                     '{"metrics":{"x":{"max_series":1,"max_series":2}}}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                read_budgets(self.fixture(text))

    def test_churn_counts_even_when_net_growth_is_zero(self):
        baseline = {"x": {(("item", "old-secret-value"),)}}
        candidate = {"x": {(("item", "new-secret-value"),)}}
        result = build_report(baseline, candidate, {"x": {"max_new_series": 0}})
        row = result["metrics"][0]
        self.assertEqual((row["series_delta"], row["new_series"], row["removed_series"]), (0, 1, 1))
        self.assertEqual(row["violations"], [{"constraint": "max_new_series", "observed": 1, "limit": 0}])
        self.assertNotIn("secret-value", repr(result))

    def test_unbudgeted_metric_gate_and_removed_metrics(self):
        result = build_report({"gone": {()}}, {"new": {()}}, {"gone": {"max_series": 0}},
                              require_budget=True)
        gone, new = result["metrics"]
        self.assertEqual(gone["removed_series"], 1)
        self.assertFalse(gone["violations"])
        self.assertEqual(new["violations"], [{"constraint": "missing_budget"}])

    def test_missing_budgeted_label_counts_zero(self):
        result = build_report({}, {"x": {()}}, {"x": {"max_label_values": {"region": 0}}})
        self.assertTrue(result["passed"])
        self.assertEqual(result["metrics"][0]["labels"]["region"],
                         {"baseline": 0, "candidate": 0, "delta": 0})

    def test_cli_demo_passes_and_catches_regression(self):
        run = subprocess.run([sys.executable, str(HERE / "demo/run_demo.py")],
                             capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("healthy: exit 0", run.stdout)
        self.assertIn("regression: exit 1; HTTP series 4 -> 6, 4 new", run.stdout)

    def test_invalid_cli_input_exits_two_without_report(self):
        path = self.fixture("not real exposition\n")
        run = subprocess.run(
            [sys.executable, str(HERE / "metric_label_budget.py"), str(path), str(path),
             "--budget", str(HERE / "demo/budget.json")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(run.returncode, 2)
        self.assertFalse(run.stdout)
        self.assertIn(":1:", run.stderr)
