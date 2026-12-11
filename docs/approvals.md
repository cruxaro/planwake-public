# Approve a plan and check a later revision

Use this workflow when a migration or changed statistics might alter how PostgreSQL reads a table. The offline commands accept PostgreSQL JSON plans produced by another tool. They never connect to a database or execute the SQL. An ordinary EXPLAIN is sufficient. EXPLAIN ANALYZE executes the statement and belongs in a controlled, disposable environment. The original lab remains available for comparing actual results and measuring repeated paired runtimes.

Capture the same parameterized query before and after the intended change. Obtain its SQL, server version and plan from the same trusted capture process. For example, psql can write a plan to a file with its unaligned tuples-only output mode and EXPLAIN (VERBOSE, FORMAT JSON). Review the plan and context before approving them. A snapshot cannot prove which server or query produced an input file.

```sh
planwake capture --plan before.json --sql account.sql --server 18.7 \
  --cohort rare-account --settings ci-default --schema before-index-change \
  --statistics analyzed --output before.snapshot.json
planwake approve --store account.planwake.json --snapshot before.snapshot.json \
  --expect none --reason initial-review
planwake history --store account.planwake.json
```

Copy the full approval ID printed by approve into the trusted CI configuration. Keep the history in version control and review changes. Git branch protection or an external approval process supplies reviewer identity. The hash chain detects accidental edits and allows a trusted pin to expose substitution. Anyone with write access can rewrite an unpinned file. Database identifiers and coarse cohort labels may still be sensitive.

```sh
planwake capture --plan after.json --sql account.sql --server 18.7 \
  --cohort rare-account --settings ci-default --schema after-index-change \
  --statistics analyzed --output after.snapshot.json
planwake gate --store account.planwake.json --snapshot after.snapshot.json \
  --expect "$APPROVED_HEAD" --policy new-sequential-scan --output decision.json --summary
```

The default policy observes structural changes. The sequential scan policy rejects a verified transition to a sequential scan for a matched scan that used an index. An ambiguous candidate fallback returns exit 2 when no definitive failure is available. Use EXPLAIN VERBOSE for schema-qualified identities. A new relation alone does not establish such a transition. Shape-change is stricter and can reject benign changes. PostgreSQL can prefer a sequential scan for good reasons. The decision describes a policy failure, never a measured slowdown. Use a workload with paired samples and matching results for a runtime claim.

| Exit | Meaning |
| --- | --- |
| 0 | The supplied policy passed for comparable inputs. |
| 1 | The supplied policy failed on specific evidence. |
| 2 | The check could not run, or the inputs did not support a decision. |

Each gate writes a fresh decision file. The record identifies the exact approval and both snapshot digests. Retain separate files in CI for historical comparisons. A decision does not modify the approved plan. Print the history to review former approvals. To replace the current baseline, repeat approve with the current ID as the expected head and supply a review reference. To revert, explicitly approve a previously retained snapshot with a new reason. Concurrent or stale approvals fail. An interrupted write can leave an owner-only temporary file. Reopen history and verify the pin before retrying. A post-rename filesystem error can occur after the new revision is visible.

Histories are scoped to a query and parameter cohort. The store accepts at most 128 revisions and 8 MiB. Archive a full store, retain its reviewed head and start a new history explicitly. Keep the directory private until its contents have been reviewed for sharing. Approval requires a trusted directory on a local POSIX filesystem with advisory locking and atomic rename. Do not use a distributed filesystem or remove the sibling lock file while reviewers are active. Lock files need no version control.

## GitHub Actions

Use the reusable action at a reviewed commit SHA from this repository. Check out your workload first, then supply snapshot, store, approval, policy and output as action inputs. Paths are relative to the caller workspace. Use an approval ID from trusted workflow configuration, separately from the proposed change. An action or approval ID loaded from a pull request can be changed in that same pull request. Grant contents read permission only. The action runs the locked CLI and writes a short decision to the job summary. It does not post pull request comments or upload reports. Full local reports can contain SQL, parameters, row values and database identifiers. CI should retain only the files the team has reviewed.
