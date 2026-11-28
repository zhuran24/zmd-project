#!/usr/bin/env bash
set -euo pipefail
audit=$(realpath "$(dirname "$0")")
repo=$(realpath "$audit/../../..")
tmp=$(mktemp -d)
model="$tmp/规则模型"
sim="$tmp/规则模拟器"
mkdir -p "$model" "$sim/审查/第三阶段-对账审查"
cp -r "$repo/规则模型"/{Endfield,Endfield.lean,对拍,lakefile.toml,lake-manifest.json,lean-toolchain} "$model/"
(cd "$repo/规则模拟器" && tar --exclude=验收/随机输入 -cf - Cargo.toml Cargo.lock src tests 验收) | tar -xf - -C "$sim/"
cp "$audit/九关.sh" "$sim/审查/第三阶段-对账审查/"
(cd "$model" && lake build 对拍库 对拍 '+Endfield.«合法基地»')
bash "$sim/审查/第三阶段-对账审查/九关.sh"
