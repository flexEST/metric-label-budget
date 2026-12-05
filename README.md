# Metric Label Budget

Catch Prometheus cardinality regressions before deployment. Compare two saved metric expositions with a checked-in budget, then get an auditable JSON report of which metric grew, which labels became more diverse, and which thresholds it broke. The CLI does not need a live Prometheus server, a network connection, or dependencies beyond Python 3.10+.

## Try it

    python demo/run_demo.py

The healthy fixture exits 0. The regression fixture exits 1: an inventory API accidentally labels requests with raw order URLs instead of a route template. It gains four series, retires two, grows overall from four to six, and breaches the budget for the number of distinct `route` values.

    python metric_label_budget.py demo/baseline.prom demo/regression.prom --budget demo/budget.json --require-budget

## Use in CI

1. Export Prometheus text format 0.0.4 from the approved build and the proposed build under the same representative workload.
2. Commit a budget keyed by exact metric name. Define one or more limits per metric:

        {
          "metrics": {
            "http_requests_total": {
              "max_series": 20,
              "max_new_series": 3,
              "max_label_values": {"route": 6, "status": 4}
            }
          }
        }

3. Compare the files locally or in CI:

        python metric_label_budget.py approved.prom proposed.prom --budget metric-budget.json --require-budget > report.json

The command returns 0 for a pass, 1 for budget violations (with a JSON report), or 2 for invalid input (with a diagnostic on stderr). Without `--require-budget`, new and unbudgeted metrics remain visible but do not independently fail the build.

## How the counts work

A series is a metric name with an exact set of label key/value pairs. Label order, sample value, repeated observations, and timestamp do not affect identity. Empty label values are counted as absent. `max_new_series` counts candidate identities not present in the baseline; unlike net growth, it catches replacements even if the total stays flat. `max_label_values` caps distinct candidate values for each specified label. Reports deliberately omit raw values, including the series identities used to calculate churn.

The input format is classic Prometheus text with legacy ASCII metric and label names and UTF-8 label values. Comments and metadata are ignored. Native histograms, quoted names and OpenMetrics exemplars are outside scope. Classic histogram suffixes such as `_bucket`, `_sum` and `_count` are treated as their individual metric names. Candidate input must contain at least one sample; an empty baseline represents zero prior series. The tool does not flag a disappeared metric by itself and does not estimate backend storage. For comparable snapshots, exercise the same test workload and include the same instances. Raw input snapshots may contain sensitive label values, so keep those files private.

## Tests

    python -m unittest discover -s tests -v
