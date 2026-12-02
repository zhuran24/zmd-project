# Source after setting root to the catalog directory.
repo=$(cd "$root/../../.." && pwd)
: "${CARGO_TARGET_DIR:=$HOME/zmd-work/build/规格清单}"
: "${SPEC_RUN_DIR:=$HOME/zmd-work/runs/规格清单}"
: "${ZMD_LIMIT:=$repo/工具/限内存}"
# 相对路径一律按调用者当时所在的目录算，编译和运行两个入口才对得上。
case "$CARGO_TARGET_DIR" in /*) ;; *) CARGO_TARGET_DIR="$PWD/$CARGO_TARGET_DIR" ;; esac
case "$SPEC_RUN_DIR" in /*) ;; *) SPEC_RUN_DIR="$PWD/$SPEC_RUN_DIR" ;; esac
export CARGO_TARGET_DIR SPEC_RUN_DIR ZMD_LIMIT
export TMPDIR="$SPEC_RUN_DIR/tmp"
mkdir -p "$TMPDIR"
