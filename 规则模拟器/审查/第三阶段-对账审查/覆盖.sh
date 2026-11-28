#!/usr/bin/env bash
set -eu
set -o pipefail
audit=$(realpath "$(dirname "$0")")
cd "${AUDIT_WORK:?先运行独立重跑.sh 并指定同一 AUDIT_WORK}/pkg"
export CARGO_TARGET_DIR="$AUDIT_WORK/instrumented"
export RUSTC_BOOTSTRAP=1 RUSTFLAGS='-C instrument-coverage -Zcoverage-options=branch'
profiles=$(mktemp -d)
export LLVM_PROFILE_FILE="$profiles/%m.profraw"
cargo test --locked --lib probe:: -- --include-ignored
cargo test --locked --lib rect_audit::
cargo test --locked --test empty_rect -- --ignored
llvm-profdata merge -sparse "$profiles"/*.profraw -o "$AUDIT_WORK/merged"
binaries=()
while read -r file; do binaries+=(-object "$file"); done < <(find "$CARGO_TARGET_DIR/debug" -type f -executable \( -name 'endfield_sim-*' -o -name 'empty_rect-*' \))
llvm-cov show "${binaries[1]}" "${binaries[@]:2}" -instr-profile="$AUDIT_WORK/merged" --show-branches=count src/probe.rs src/site/empty_rect.rs > "$audit/覆盖.log"
