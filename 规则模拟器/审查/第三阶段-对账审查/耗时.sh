#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
audit=审查/第三阶段-对账审查
log=$(mktemp -d)
exe=$(cargo test --locked --release --test probe_baseline --no-run --message-format=json | python3 -c 'import sys,json; print(next(v["executable"] for v in map(json.loads, sys.stdin) if v.get("executable")))')
{
  rustc -V
  lscpu | rg 'Model name'
  for n in 1 2 3 4 5; do "$exe" --ignored --nocapture; done
} > "$audit/耗时.log"
bash "$audit/剖析.sh" "$exe" "$log"
