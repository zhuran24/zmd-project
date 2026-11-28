#!/usr/bin/env bash
set -euo pipefail
exe=$1
tmp=$2
audit=$(realpath "$(dirname "$0")")
perf record -F 999 -e cpu-clock:u -T -o "$tmp/perf.data" -- "$exe" --ignored --nocapture > "$tmp/run.log"
perf script -i "$tmp/perf.data" -F time,period,ip,sym > "$tmp/samples"
python3 "$audit/采样窗口.py" "$tmp" > "$audit/热点.log"
