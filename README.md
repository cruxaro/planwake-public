# Planwake

PostgreSQL query regression workbench.

Planwake runs baseline and candidate queries against a disposable PostgreSQL
fixture. It compares projected columns and exact row counts, including
duplicates, then records paired timings and execution plans in a static HTML
report with JSON evidence.

## Check a migration offline

From a checkout, install the locked toolchain with `uv sync --locked`. The following example uses two real PostgreSQL 18.7 plans captured on a synthetic 50,000-row table. It needs no database connection.

```sh
uv run --locked sh examples/index-removal/capture.sh review-example
uv run --locked planwake gate --store review-example/query.planwake.json \
  --snapshot review-example/candidate.snapshot.json --expect "$(cat review-example/approval.txt)" \
  --policy new-sequential-scan --output review-example/decision.json --summary
```

The last command exits 1 because the index scan became a sequential scan. Both queries returned the same single row. An exit of 2 means the evidence could not support a decision. In CI, obtain the approved ID from trusted configuration. See [approvals and CI](docs/approvals.md), [snapshot fields](docs/snapshots.md), and [the original lab method](docs/method.md). The example review directory must be new.

## See the v0.1.0 demo

Extract the archive and open `index.html` in a browser. The reports and raw JSON
are included. [Download the demo archive](https://github.com/orivstelq/planwake-public/releases/download/v0.1.0/planwake-v0.1.0-demo.zip)

| Case | What you'll see |
| --- | --- |
| Target loans | The unchanged query returns 96 matching rows and the same plan shape. |
| Index removal | Both sides return the same 96 rows. Removing the account index changes a bitmap scan to a sequential scan. |
| Duplicate return | The candidate returns 19 rows instead of 14. The report shows the five row values that went from one copy to two. |

## Run the demo locally

From the repository root, with Docker running and uv installed:

```sh
uv sync --locked
test -f .env || uv run --locked planwake init-env
docker compose up -d --wait
uv run --locked planwake demo
```

Open `.planwake/demo/index.html`. The demo uses synthetic campus equipment
checkout data and exits successfully when it sees the expected outcomes,
including the duplicate-row mismatch. Docker Compose starts the pinned
PostgreSQL 18.7 image on loopback. Keep the generated `.env` with the local
fixture. Use `docker compose down` to stop the lab and retain the volume.

## Compare a case

```sh
uv run --locked planwake setup --case index-removal
uv run --locked planwake compare --case index-removal
```

Open `.planwake/runs/index-removal/report.html` or read `comparison.json` in
the same directory. Use `--output` to choose another directory. Use `setup
--reset` to rebuild the selected fixtures.

Read the result verdict first. If the results match, use the plan differences
and timing samples to investigate performance. Plan changes alone do not fail
a comparison. The default timing policy needs 20 complete pairs. A shorter
run with `--pairs 3` still compares results and plans. Add
`--enforce-performance` to gate on timing for a controlled machine.

| `compare` exit | Meaning |
| --- | --- |
| 0 | Results match and any enabled timing gate passed. |
| 1 | Projected columns or row counts differ, or the enabled timing gate found a regression. |
| 2 | The comparison could not complete, or the enabled timing gate was inconclusive. |

## Verify locally

```sh
uv run --locked planwake check
uv run --locked ruff format --check .
uv run --locked ruff check .
PLANWAKE_TEST_DB=1 uv run --locked pytest
```

`planwake check` validates the workload without connecting to PostgreSQL.
Use reviewed SQL and disposable fixtures. The HTML and JSON include the SQL,
parameters, and any reported row values. See the [experiment method](docs/method.md)
and [macOS release measurements](docs/release.md).

[Read the operator view](docs/report-reading.md) and [the fixture recovery guide](docs/fixture-safety.md). The diagram below summarizes the two review paths.

```mermaid
flowchart LR
    R[Reviewed SQL on isolated fixtures] --> C[Typed result comparison]
    C --> T[Paired timings and actual plans]
    T --> H[HTML with digest-linked JSON]
    P[Externally captured plan and SQL] --> S[Offline snapshot]
    S --> A[Explicit baseline approval]
    A --> G[Gate pinned to an approval]
    S --> G
    G --> D[JSON decision and CI summary]
```

![Static operator review for a synthetic index removal](docs/images/operator-review.png)
