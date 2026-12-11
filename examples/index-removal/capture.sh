#!/bin/sh
# Run with the installed planwake command. Writes only inside a new directory.
set -eu
: "${1:?supply a new output directory}"
out="$1"
mkdir -m 700 "$out"
example=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
for side in baseline candidate; do
  schema=indexed
  if [ "$side" = candidate ]; then schema=without-external-index; fi
  planwake capture --plan "$example/$side.json" --sql "$example/query.sql" \
    --server 18.7 --cohort one-key --settings serial-low-work-mem \
    --schema "$schema" --statistics after-analyze --output "$out/$side.snapshot.json"
done
planwake approve --store "$out/query.planwake.json" --snapshot "$out/baseline.snapshot.json" \
  --expect none --reason initial-fixture > "$out/approval.txt"
