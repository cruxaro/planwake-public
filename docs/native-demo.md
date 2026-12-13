# Run the demo with native PostgreSQL

Use PostgreSQL 18 and put `initdb`, `pg_ctl`, `createdb` and `psql` on PATH. Run
these commands from the repository root with uv installed. The lab uses a new
cluster on IPv4 loopback and a private socket. Use a free port on your Mac or
Linux system. The example stops the cluster after generating the reports.

```sh
(
  set -eu
  umask 077
  work=$(mktemp -d /tmp/planwake-demo.XXXXXX)
  export PLANWAKE_PORT=55433
  export PLANWAKE_SETUP_PASSWORD="$(openssl rand -hex 32)"
  export PLANWAKE_READER_PASSWORD="$(openssl rand -hex 32)"
  printf '%s\n' "$PLANWAKE_SETUP_PASSWORD" > "$work/postgres-password"

  uv sync --locked
  initdb -D "$work/pg" -U planwake_setup --locale=C --encoding=UTF8 \
    --auth-local=trust --auth-host=scram-sha-256 --pwfile="$work/postgres-password"
  pg_ctl -D "$work/pg" -l "$work/postgres.log" \
    -o "-h 127.0.0.1 -p $PLANWAKE_PORT -k $work" -w start
  trap 'pg_ctl -D "$work/pg" -m fast -w stop' EXIT
  createdb -h "$work" -p "$PLANWAKE_PORT" -U planwake_setup planwake_lab
  psql -X -h "$work" -p "$PLANWAKE_PORT" -U planwake_setup -d planwake_lab \
    -v ON_ERROR_STOP=1 -f infra/lab.sql
  uv run --locked planwake demo --output "$work/demo"
)
```

Open the demo index at the path printed by the command. The static reports are
available after the server stops. The reports, fixture and private local
configuration remain in the printed temporary workspace.
