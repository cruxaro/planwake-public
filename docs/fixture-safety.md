# Fixture setup and recovery

Planwake uses a dedicated PostgreSQL 18.7 instance on loopback, two fixture databases and a control database. Run reviewed workloads on synthetic data. The setup role can create databases and roles. Keep its credential separate from the reader credential used for comparisons.

## Credentials

On macOS and Linux, `planwake init-env` creates a private file with mode 0600 and refuses to replace an existing path. The reader opens a regular file owned by the invoking user, rejects group or other access, and rejects a final-component symlink. Keep its containing directory under your control. Set `PLANWAKE_PORT`, `PLANWAKE_READER_PASSWORD` and, for setup, `PLANWAKE_SETUP_PASSWORD` through your process environment if using a secret manager. Use a nonexistent `--env-file` path for environment-only operation. On platforms without POSIX ownership and permission checks, use process environment credentials.

The client generates the reader's salted SCRAM-SHA-256 verifier through libpq before issuing either role creation or rotation. A server configured to record complete statements can retain that verifier. Keep database logs and backups private.

## Existing fixtures

Setup checks the control marker, control database owner, both existing target database owners, and the reader's role flags and memberships. It holds the setup lock while checking both targets. Each existing target must have the original canonical v0.1 fixture identity and the expected setup-owned tables and indexes for its recorded variant. A v0.1 database created by the original setup command can be reused or reset in place.

During a reset or variant change, setup drops the known tables and schemas with PostgreSQL's RESTRICT dependency behavior. An unrelated view in another schema that depends on a fixture table stops the rebuild. The rejected transaction retains the view, its source table and the old fixture. Setup also rejects unexpected relations, indexes, ownership changes and attached user triggers or rules in the managed schemas. Keep additional experiments outside these two fixture databases.

## Interrupted setup

New fixtures are seeded under random `planwake_stage_…` database names created from `template0`. Setup publishes the final names after seeding and reader grants succeed. A failed initial build can leave its staging database in the dedicated lab. Retry the same setup command with the original configuration. New attempts use fresh staging names. Inspect the owner, contents and active connections before arranging any cleanup under your retention policy.

An existing unmarked `planwake_a` or `planwake_b` is refused even if its only application objects are in the public schema. Use a separate dedicated cluster for a new experiment. For ownership or dependency failures on a previously recognized fixture, investigate the reported object or restore the reviewed fixture from a trusted backup.

Each existing fixture uses its own database transaction. A host failure during separate commits can leave the pair at different seed or variant versions. Query sessions verify each requested identity before comparison. Rerun setup to converge the pair. Treat matching identities as control metadata for the reviewed synthetic lab. Verifying table contents after administrator edits requires separate data checksums or a fresh seed.
