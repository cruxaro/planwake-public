# Supported boundaries

Planwake imports existing plans offline or executes reviewed SELECT workloads in a dedicated disposable PostgreSQL lab. Anyone who controls a lab owner, a workload file, the capture process, the review directory or CI configuration can influence the result. Do not point the lab credentials at a production database. The SQL parser does not isolate hostile SQL. The offline importer never connects to PostgreSQL. Version 0.2 is a local candidate pending release verification.

The setup and reader roles have different privileges. Setup may replace fixtures inside the marked lab. Protect the local credential file and database logs. Full lab reports contain SQL, parameters and sample row values. Offline snapshots omit these fields but can identify relations, indexes, cohorts and experimental conditions. A checksum is useful only relative to a separately trusted value. No signature, reviewer identity or third-party attestation is implied.

Report a suspected issue privately through the repository owner's GitHub security reporting channel if available. Do not include customer queries, credentials, row values or sensitive plans in public reports.
