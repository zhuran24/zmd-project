#!/usr/bin/env bash
set -eu
set -o pipefail
cd "$(dirname "$0")/../.."
log=审查/第三阶段-对账审查/九关.log
exec > >(tee "$log") 2>&1
cargo clean
cargo build --locked --release
# site_golden 内部调用前三道步进验收。
for name in site_golden site_interfaces site_random; do
  echo "$name"
  python3 -Bu "验收/$name.py"
done
cargo test --locked --release --test empty_rect -- --ignored --nocapture
python3 -Bu 验收/probe_diff.py
cargo test --locked --release --test probe_baseline -- --ignored --nocapture
