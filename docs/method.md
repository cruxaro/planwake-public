# Experiment method

The seeded campus fixture has 480,000 synthetic loans. Each comparison opens
two named databases in a disposable PostgreSQL 18.7 cluster. The setup role
checks for the lab marker before creating or rebuilding a fixture. The separate
query role has SELECT grants on the fixture and metadata tables. Planwake connects
over TCP to `127.0.0.1` and checks the server patch, role, fixture seed and variant.
It takes a shared fixture lock before starting a read-only, repeatable-read
transaction. Setup takes the corresponding exclusive lock when replacing a
fixture. The comparison checks that the recorded session settings match.

Use reviewed workload files on the dedicated lab. The validator parses a single
SELECT, rejects known unsupported constructs, and checks positional parameter
references. Psycopg binds parameter values separately. SQL files must resolve
to regular `.sql` files inside the manifest directory. Planwake limits the
manifest and each SQL source to 64 KiB. SQL validation is a contract for this
fixture, with no isolation guarantee for hostile queries.

The result check compares projected column names, type codes and exact counts
of typed rows, ignoring row order. Text, booleans, integers, finite numeric values,
dates, timestamps and NULL have explicit representations. It rejects results
above 10,000 rows or 8 MiB of canonical value data per side and reports up to 12
changed row values with their counts. These limits apply to accepted results.
The driver can fetch a batch before the result check applies its limit. A match
covers the fixture and parameters used in that run.

Timing includes ordinary query execution and client row consumption. The two
sides run serially with alternating order and equal warmups. The CLI caps
warmups at 30 and measured pairs at 100. PostgreSQL applies a statement timeout
(default 5 seconds) and a lock timeout (2 seconds) to the comparison sessions.
There is no single wall-clock deadline across all statements in a run.

JSON records every measured sample, including the order within each pair.
The default timing decision requires 20 complete pairs, a median of paired
ratios of at least 1.20, a median paired increase of at least 2 ms, and at
least 75 percent slower pairs to classify a regression. If both median
thresholds are met and too few pairs are slower, timing is inconclusive.
Timings describe a warmed shared host. Enforce the timing decision explicitly
where a controlled runner makes it meaningful.

A separate PostgreSQL EXPLAIN pass captures operators, row estimates, actual
rows per loop and inclusive buffers. Planwake caps normalized plans at 512
nodes and a depth of 40. The fingerprint includes operator choices and ordered
children. It excludes estimates, costs and runtime counters. The matcher uses
unique relation aliases and scope under matched parents and leaves ambiguous
nodes unmatched.

## Credits

The initial idea came from [Duck Duck Goose](https://devpost.com/software/duck-duck-goose-jelxr9).
Related work on plan comparison includes [pgplan](https://github.com/JacobArthurs/pgplan).

The result oracle also limits each side to 128 projected columns and 160,000 cells, including NULL cells. The timed statement runs the same reviewed query in the same repeatable-read snapshot after it passed that oracle. It checks cardinality again and includes transfer in the sample. A non-deterministic projection remains outside the supported workload.
