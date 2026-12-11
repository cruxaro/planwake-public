# Planwake v0.1.0

The release demo ran on an Apple M2 Mac with macOS 27.2.1 and the
Linux ARM64 PostgreSQL 18.7 image in Docker Desktop. It used fixture seed
314, five warmups per side, and 20 complete alternating pairs per case.
The values below are the baseline and candidate medians for that run.

| Case | Baseline | Candidate | Rows (baseline / candidate) | Result | Compare exit |
| --- | ---: | ---: | ---: | --- | ---: |
| Target loans | 0.488 ms | 0.498 ms | 96 / 96 | Match, same plan shape | 0 |
| Index removal | 0.643 ms | 15.454 ms | 96 / 96 | Match, changed plan | 0 |
| Duplicate return | 0.486 ms | 0.509 ms | 14 / 19 | Five row values gained a copy | 1 |

Index removal changed a bitmap heap scan with a bitmap index scan child into
a sequential scan. The candidate was slower in 20 of 20
pairs. The median paired increase was 14.865 ms and the median paired ratio
was 24.32×.
Timing gates were off. Measurements describe this machine and run.

The release demo archive contains the three standalone reports and their JSON
records, with every measured sample in execution order. Extract the archive
and open `index.html`.

## Version 0.2 candidate

The Python package supports 3.13, with 3.13.18 pinned in the repository. Build the wheel and source distribution from the reviewed clean revision with `uv sync --locked` and `uv build --no-build-isolation`. Install the wheel in a fresh environment and run `planwake check` outside the checkout to verify packaged SQL and templates. Run the index-removal example from the source distribution and inspect its gate result. Retain SHA-256 checksums for both artifacts and the source revision. Re-running the same build should reproduce them when the builder and inputs are identical. Runtime dependencies are resolved by the lockfile. Inspect its inventory with `uv export --locked --no-dev --format cyclonedx1.5`. Do not redistribute third-party wheels without their corresponding notices.

The original fixture schema and version 1 comparison JSON remain readable. New HTML links include a content digest and require the matching evidence directory. Existing fixtures undergo an ownership and dependency preflight before changes. A v0.1 binary cannot interpret offline snapshots or approvals. Keep those files separately when returning to v0.1. No general-purpose database migration is needed by the offline workflow.

The native regression suite used PostgreSQL 18.7 and synthetic data. In a separate 50,000-row fixture, removing a lookup index changed a one-row index scan to a sequential scan while preserving the exact result digest. Updating statistics changed a 1-row estimate to 12,500, equal to the observed count. Changing parameter cohorts produced 3 versus 37,497 rows with different access paths. An intentionally contended 20-pair run had a median increase of 37.704 ms but only 12 slower candidates. The timing policy correctly called that run inconclusive. These observations describe specific experiments on an Apple M2. They do not forecast production latency.
