#!/usr/bin/env bash
set -euo pipefail
audit=$(realpath "$(dirname "$0")")
sim=$(realpath "$audit/../..")
# 可以指向已有的临时目录以保留脚本和输出，默认新建。
export AUDIT_WORK=${AUDIT_WORK:-$(mktemp -d)}
echo "临时目录 $AUDIT_WORK"
mkdir -p "$AUDIT_WORK/pkg/验收"
cp -r "$sim/src" "$sim/Cargo.toml" "$sim/Cargo.lock" "$AUDIT_WORK/pkg/"
cp "$sim"/验收/*.rs "$AUDIT_WORK/pkg/验收/"
cp "$audit/场地读数.rs" "$AUDIT_WORK/pkg/src/rect_audit.rs"
cp "$audit/复现/跨布局.rs" "$AUDIT_WORK/pkg/验收/"
cp "$audit/探针记录.rs" "$AUDIT_WORK/pkg/验收/probe_audit.rs"
echo '#[cfg(test)] mod rect_audit { include!("rect_audit.rs"); }' >> "$AUDIT_WORK/pkg/src/site_input.rs"
echo '#[cfg(test)] mod probe_audit { include!("probe_audit.rs"); }' >> "$AUDIT_WORK/pkg/验收/probe_replay.rs"
python3 -B "$audit/空矩形.py" generate
cd "$AUDIT_WORK/pkg"
cargo test --locked --release --lib '_audit::' -- --nocapture
python3 -B "$audit/空矩形.py" check
python3 -B "$audit/轨迹核账.py"
