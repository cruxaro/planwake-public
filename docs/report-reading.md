# Read a lab comparison

Open `report.html` locally. Start with the three outcomes at the top. The results section distinguishes changes to projected column names or types from changes to row values or duplicate counts. A timing verdict uses client measurements collected in alternating pairs. A plan change describes the normalized operator tree.

## Investigate an operator

Use **Operator review** to find up to three executed nodes on each side with the largest absolute difference between estimated and observed rows per loop. When several nodes inherit the same discrepancy, their position in this list does not identify which one caused it. Follow the node link and inspect its children.

For example, an estimate of 20 and a measured average of 2 across eight loops means the estimate was ten times the reported per-loop average. PostgreSQL can round the average. Multiplying the displayed 2 by 8 gives an approximate count across executions. A reported average of 0 can also be rounded. A loop count of 0 means that the node never executed. Missing metrics appear as unavailable.

Each plan tree links matched operators to the other tree and explains the matching basis. Two scans of the same relation may be ambiguous. Review the plan shape and the available relation or alias data before assigning a correspondence manually.

The root’s temporary read and write counters measure blocks. Read and write counts include child work and can cover the same blocks. At a node, expand **Inclusive buffers** for the captured counters. Use the separately measured paired samples to investigate query duration. SQL text, bound parameters, fixture identities, settings and timing thresholds are available under **Run evidence**.

## Preserve the matching JSON

**Download this run’s JSON** opens the evidence file whose name contains the SHA-256 displayed in the HTML. To check a downloaded file on macOS, run `shasum -a 256 path/to/file.json`. On Linux, use `sha256sum path/to/file.json`. Compare the full digest with the one displayed.

When copying a report, preserve its `evidence/` directory beside `report.html`. Older scripts can still read `comparison.json` at the top level. A later run in the same directory replaces that convenience file. The HTML links to the digest-specific file so a saved report can still retrieve its original evidence. The digest checks byte integrity against the retained HTML. Authenticating the publisher requires a separately trusted record.

Use Tab to reach the section links and operator matches. Enter opens links or expands a focused disclosure. At narrow widths the plan trees stack vertically and links to the corresponding operator continue to work.
