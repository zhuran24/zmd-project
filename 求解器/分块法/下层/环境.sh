# Source after setting root to the source directory. All paths can be overridden.
: "${LOWER_BUILD_DIR:=$HOME/zmd-work/build/下层}"
: "${LOWER_RUN_DIR:=$HOME/zmd-work/runs/下层}"
repo=$(cd "$root/../../.." && pwd)
: "${ZMD_LIMIT:=$repo/工具/限内存}"
: "${ENDFIELD_SIM:=$repo/规则模拟器/target/release/endfield-sim}"
: "${LOWER_CATALOG:=$root/../规格清单/规格表.json}"
: "${LOWER_REFERENCE_DIR:=$root/../参照图}"
export LOWER_BUILD_DIR LOWER_RUN_DIR ZMD_LIMIT ENDFIELD_SIM LOWER_CATALOG LOWER_REFERENCE_DIR
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$LOWER_BUILD_DIR/bin" "$LOWER_RUN_DIR/search" "$LOWER_BUILD_DIR/tmp" "$LOWER_RUN_DIR/tmp"
export TMPDIR="$LOWER_RUN_DIR/tmp"
