#!/usr/bin/env bash
set -euo pipefail
audit=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$audit/../../.." && pwd)
work=$(mktemp -d)
echo "$work"
export SIM_ROOT="$work/规则模拟器" SIM_BIN="$work/规则模拟器/target/release/endfield-sim"
mkdir -p "$SIM_ROOT" "$work/规则模型" "$work/profiles"
cp -r "$repo/规则模型"/{Endfield,Endfield.lean,对拍,lakefile.toml,lake-manifest.json,lean-toolchain} "$work/规则模型/"
(cd "$work/规则模型" && lake build 对拍库 对拍 '+Endfield.«合法基地»')
(cd "$repo/规则模拟器" && tar --exclude=验收/随机输入 -cf - Cargo.toml Cargo.lock src tests 验收) | tar -xf - -C "$SIM_ROOT"
cd "$SIM_ROOT"
export RUSTC_BOOTSTRAP=1 RUSTFLAGS="-C instrument-coverage -Zcoverage-options=branch"
export LLVM_PROFILE_FILE="$work/profiles/%8m.profraw"
for gate in site_golden site_interfaces site_random; do python3 -Bu "验收/$gate.py"; done
cargo test --locked
python3 -Bu "$audit/独立对拍.py" 特殊 随机
python3 -Bu "$audit/独立串联.py"
python3 -Bu "$audit/边界对拍.py"
mkdir examples
cp "$audit/复现/跨朝向.rs" examples/
cargo run --release --locked --example 跨朝向
llvm-profdata merge -sparse "$work/profiles/"*.profraw -o "$work/data"
objects=()
while read -r bin; do objects+=(-object "$bin"); done < <(find target -type f -executable \( -name 'site-*' -o -name 'replay_input-*' -o -name 'legal_base-*' -o -name 'endfield_sim-*' \))
DEBUGINFOD_URLS='' llvm-cov export "$SIM_BIN" "${objects[@]}" -object target/release/examples/跨朝向 -instr-profile="$work/data" src > "$work/coverage.json"
python3 "$audit/覆盖摘要.py" "$work/coverage.json"
