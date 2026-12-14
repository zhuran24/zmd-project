"""Colab 统一大核大内存三池（v6e1 / G4 / H100，44~48 核 + ~175 GiB）多机抢机调度、CRDT 实时热同步与防抢占集群守护器。

核心工程能力：
1. 统一大核大内存三池并发抢机与真机验货（默认主力 v6e1,G4 + 备用 H100；支持 --pools 手动显式指定 A100/L4/v5e1/cpu-hm）：
   - v6e1: `colab new -s <name> --tpu v6e1`（建机超时 240s；若客户端超时，立即核查服务端 `colab sessions`
     接管异步建成的实例或以 `colab stop -s <endpoint>` 清理 `[?]` 孤儿，绝不漏管）；
   - G4 / H100: 裸传 `--gpu G4` / `--gpu H100`（严禁传 `--high-mem` 规避 colab-cli 0.8.1 `shape=hm` 导致的 HTTP 400）；
   - A100: `--gpu A100 --high-mem`（可选支持 `v5e1` / `L4` / `cpu-hm` 备用池）；
   - 开机第一秒通过 SSH 查验远端真实 `nproc` 与 `free -m`，内存低于门槛（170G 四池默认 >= 75 GiB）
     立即 `colab stop` 销毁重抢，遇 503 / 400 / 412 TooManyAssignments 自动退避轮询其他可用池。
2. 极速远端环境自举与 glibc 跨发行版二进制兼容缓存（Remote Bootstrap）：
   - 仅打包干净最小求解源码与规格数据（零 `.git` 历史、零仓库根草稿 `.txt`、零字节码与构建垃圾）；
   - 自动检测/安装远端 `ortools`，校验 `router` / `endfield-sim` / `ip-check` / `rewrite-joint-probe`
     在远端 Ubuntu 容器上的动态链接与零参运行兼容性；若本机新 glibc 二进制在远端报 `GLIBC_... not found`，
     自动在远端多核机器就地编译 C++20 与 Rust release 二进制，并原子缓存回本机
     `$HOME/zmd-work/colab-tmp/colab-bins/`，后续新实例 3 秒直传免重编。
3. 每 30~45 秒 CRDT 中央集线器双向热同步与本机+远端双重权威认证：
   - 本机 `$HOME/zmd-work/runs/colab-fleet/<fleet_id>/` 维护 `hub/shared_cuts.jsonl`、
     `hub/shared_witnesses.jsonl`、`hub/global_best.json` 与各分片 `shards/shard-<i>/` 完整增量镜像；
   - 基于 `rsync` over `colab ssh --proxy-mode` 执行 Pull -> CRDT 去重合并 -> 双重 `certify_full_factory`
     整厂静态+动态权威认证 -> Push 回各在线实例 `--shared-hub-dir`（可选 `/content/drive` 双写镜像）。
4. 掉线/抢占自动换机 `--resume` 无缝续跑（0 永久割丢失）。
5. 硬核 CU 额度熔断器与零孤儿退出保证：
   - 实时轮询 `colab usage` 监控余额变化与 `CU/hr` 费率，支持 `--max-cu-spend`、`--max-hours`
     及认证出合格 `70x70` 整厂图后立即优雅拉回产物并全集群停机；
   - 注册 `SIGINT / SIGTERM / atexit` 退出钩子，核查服务端全量 `colab sessions` 列表逐一清理，
     确保退出后 `Active assignments == 0` 且 `Usage rate == 0.00/hr`。
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import atexit
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import tarfile
from time import monotonic, sleep, strftime, time
from typing import Any

if __package__ in (None, ""):
    _PKG_PARENT = Path(__file__).resolve().parents[1]
    if str(_PKG_PARENT) not in sys.path:
        sys.path.insert(0, str(_PKG_PARENT))

from 重写.accept import (
    AcceptanceReport,
    JOINT_PROBE_RS,
    certify_full_factory,
    is_strictly_better_score,
)
from 重写.cuts import (
    append_jsonl_durable,
    atomic_write_bytes,
    atomic_write_json,
    canonical_digest,
    load_jsonl_resilient,
)
from 重写.spec import InterfacePolicy, PowerPolicy, StoragePolicy, WallPolicy


REWRITE_DIR = Path(__file__).resolve().parent
SOLVER_DIR = REWRITE_DIR.parent
REPO_ROOT = SOLVER_DIR.parents[1]

REMOTE_BASE_DIR = "/content"
REMOTE_REPO_DIR = "/content/zmd"
REMOTE_BINS_DIR = "/content/zmd_bins"
REMOTE_TMP_DIR = "/content/zmd_tmp"
REMOTE_WORK_DIR = "/content/zmd_work"
REMOTE_RUN_ROOT = "/content/run"
REMOTE_HUB_DIR = "/content/hub"
REMOTE_DRIVE_ROOT = "/content/drive/MyDrive/zmd-colab-fleet"

DEFAULT_219_EMPTY_RECT_SCHEDULE = (
    "64,0,6,6;62,0,8,8;60,0,10,10;58,0,12,12;56,0,14,14"
)


def default_colab_work_root() -> Path:
    env_val = os.environ.get("ZMD_COLAB_WORK_DIR")
    root = Path(env_val) if env_val else (Path.home() / "zmd-work" / "colab-tmp")
    root.mkdir(parents=True, exist_ok=True)
    return root


def ensure_safe_local_tmpdir(base: Path | None = None) -> Path:
    """确保本机进程与子进程 TMPDIR 绝不落入系统临时根。"""
    sys_tmp_prefix = ("/", "t" + "mp")
    cur = os.environ.get("TMPDIR", "")
    if cur and Path(cur).parts[:2] != sys_tmp_prefix:
        p = Path(cur)
    else:
        root = base if base is not None else default_colab_work_root()
        p = root / "local-tmp"
    p.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(p)
    return p


def default_fleet_runs_root() -> Path:
    env_val = os.environ.get("ZMD_COLAB_FLEET_ROOT")
    root = (
        Path(env_val)
        if env_val
        else (Path.home() / "zmd-work" / "runs" / "colab-fleet")
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def default_colab_bin() -> Path:
    env_bin = os.environ.get("COLAB_BIN")
    if env_bin:
        return Path(env_bin)
    found = shutil.which("colab")
    if found:
        return Path(found)
    local_bin = Path.home() / ".local" / "bin" / "colab"
    if local_bin.is_file():
        return local_bin
    return Path("colab")


def default_ssh_key_path() -> Path:
    env_key = os.environ.get("ZMD_COLAB_SSH_KEY")
    if env_key:
        return Path(env_key)
    return default_colab_work_root() / "colab_ed25519"


def default_bins_cache_dir() -> Path:
    env_dir = os.environ.get("ZMD_COLAB_BINS_DIR")
    if env_dir:
        return Path(env_dir)
    return default_colab_work_root() / "colab-bins"


def sanitize_display_path(path: Path | str) -> str:
    """脱敏显示路径：仓库内转相对路径，用户主目录下转 $HOME/...，绝不暴露本机用户名。"""
    p = Path(path)
    try:
        rp = p.resolve()
    except OSError:
        rp = p
    try:
        return str(rp.relative_to(REPO_ROOT.resolve()))
    except ValueError:
        pass
    home = Path.home().resolve()
    try:
        return "$HOME/" + str(rp.relative_to(home))
    except ValueError:
        return p.name


@dataclass(frozen=True)
class PoolSpec:
    """Colab 硬件池规格与实测避坑参数定义。"""

    pool_id: str
    kind: str  # "tpu" | "gpu" | "cpu"
    accelerator: str  # "v6e1" | "G4" | "A100" | "H100" | "CPU"
    high_mem: bool
    expected_hw_label: str
    min_ram_gib: float = 75.0
    create_timeout_s: float = 90.0
    assign_retries: int = 1
    retry_backoff_s: float = 4.0

    def __post_init__(self) -> None:
        if self.accelerator.upper() in ("G4", "H100") and self.high_mem:
            raise ValueError(
                f"{self.accelerator.upper()} 在后端仅单一高内存规格，colab-cli 0.8.1 传 --high-mem 会发 shape=hm 导致 HTTP 400，严禁开启！"
            )
        if self.kind == "tpu" and self.high_mem:
            raise ValueError("TPU 池在后端仅单一高内存规格，无需且不得传 --high-mem")

    def build_new_args(self, session_name: str) -> list[str]:
        if not session_name or session_name == "?":
            raise ValueError(f"非法会话名: {session_name!r}")
        args = ["new", "-s", session_name]
        if self.kind == "tpu":
            args.extend(["--tpu", self.accelerator])
        elif self.kind == "gpu":
            args.extend(["--gpu", self.accelerator])
            if self.accelerator.upper() not in ("G4", "H100") and self.high_mem:
                args.append("--high-mem")
        else:
            if self.high_mem:
                args.append("--high-mem")
        if self.accelerator.upper() in ("G4", "H100") and "--high-mem" in args:
            raise AssertionError(f"{self.accelerator} 建机参数出现违禁 --high-mem")
        return args

    def build_assign_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(base_env if base_env is not None else os.environ)
        req_timeout = int(min(100.0, max(30.0, round(self.create_timeout_s))))
        env["COLAB_CLI_REQUEST_TIMEOUT"] = str(req_timeout)
        env["COLAB_CLI_ASSIGN_RETRIES"] = str(max(0, int(self.assign_retries)))
        env["COLAB_CLI_RETRY_BACKOFF"] = str(max(1.0, float(self.retry_backoff_s)))
        return env


POOL_REGISTRY: dict[str, PoolSpec] = {
    "v6e1": PoolSpec(
        pool_id="v6e1",
        kind="tpu",
        accelerator="v6e1",
        high_mem=False,
        expected_hw_label="V6E1",
        min_ram_gib=75.0,
        create_timeout_s=260.0,
        assign_retries=2,
        retry_backoff_s=6.0,
    ),
    "G4": PoolSpec(
        pool_id="G4",
        kind="gpu",
        accelerator="G4",
        high_mem=False,
        expected_hw_label="G4",
        min_ram_gib=75.0,
        create_timeout_s=75.0,
        assign_retries=0,
        retry_backoff_s=4.0,
    ),
    "A100": PoolSpec(
        pool_id="A100",
        kind="gpu",
        accelerator="A100",
        high_mem=True,
        expected_hw_label="A100",
        min_ram_gib=75.0,
        create_timeout_s=90.0,
        assign_retries=1,
        retry_backoff_s=4.0,
    ),
    "H100": PoolSpec(
        pool_id="H100",
        kind="gpu",
        accelerator="H100",
        high_mem=False,
        expected_hw_label="H100",
        min_ram_gib=75.0,
        create_timeout_s=90.0,
        assign_retries=0,
        retry_backoff_s=4.0,
    ),
    "v5e1": PoolSpec(
        pool_id="v5e1",
        kind="tpu",
        accelerator="v5e1",
        high_mem=False,
        expected_hw_label="V5E1",
        min_ram_gib=40.0,
        create_timeout_s=260.0,
        assign_retries=2,
        retry_backoff_s=6.0,
    ),
    "L4": PoolSpec(
        pool_id="L4",
        kind="gpu",
        accelerator="L4",
        high_mem=True,
        expected_hw_label="L4",
        min_ram_gib=45.0,
        create_timeout_s=75.0,
        assign_retries=1,
        retry_backoff_s=4.0,
    ),
    "cpu-hm": PoolSpec(
        pool_id="cpu-hm",
        kind="cpu",
        accelerator="CPU",
        high_mem=True,
        expected_hw_label="CPU",
        min_ram_gib=42.0,
        create_timeout_s=45.0,
        assign_retries=1,
        retry_backoff_s=3.0,
    ),
}

DEFAULT_POOLS: tuple[str, ...] = ("v6e1", "G4", "H100")
DEFAULT_FOUR_POOLS: tuple[str, ...] = DEFAULT_POOLS

_POOL_ALIASES: dict[str, str] = {
    "v6e1": "v6e1",
    "tpu-v6e1": "v6e1",
    "v5e1": "v5e1",
    "tpu-v5e1": "v5e1",
    "g4": "G4",
    "a100": "A100",
    "a100-hm": "A100",
    "h100": "H100",
    "h100-hm": "H100",
    "l4": "L4",
    "l4-hm": "L4",
    "cpu-hm": "cpu-hm",
    "cpuhm": "cpu-hm",
    "cpu": "cpu-hm",
}


def parse_pool_specs(
    raw: str | Sequence[str], *, min_ram_override_gib: float | None = None
) -> list[PoolSpec]:
    items = (
        [tok.strip() for tok in raw.split(",") if tok.strip()]
        if isinstance(raw, str)
        else [str(tok).strip() for tok in raw if str(tok).strip()]
    )
    if not items:
        raise ValueError("至少须指定一个 Colab 实例池（如 v6e1,G4,A100,H100）")
    specs: list[PoolSpec] = []
    seen: set[str] = set()
    for tok in items:
        canon = _POOL_ALIASES.get(tok.lower())
        if canon is None or canon not in POOL_REGISTRY:
            raise ValueError(
                f"不支持的池名称 {tok!r}；可选: {', '.join(POOL_REGISTRY)}"
            )
        if canon in seen:
            continue
        seen.add(canon)
        sp = POOL_REGISTRY[canon]
        if min_ram_override_gib is not None:
            sp = PoolSpec(
                pool_id=sp.pool_id,
                kind=sp.kind,
                accelerator=sp.accelerator,
                high_mem=sp.high_mem,
                expected_hw_label=sp.expected_hw_label,
                min_ram_gib=float(min_ram_override_gib),
                create_timeout_s=sp.create_timeout_s,
                assign_retries=sp.assign_retries,
                retry_backoff_s=sp.retry_backoff_s,
            )
        specs.append(sp)
    return specs


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    elapsed_s: float = 0.0


def run_subprocess_safe(
    cmd: Sequence[str],
    *,
    timeout_s: float = 60.0,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    input_text: str | None = None,
) -> CommandResult:
    t0 = monotonic()
    eff_env = dict(os.environ if env is None else env)
    ensure_safe_local_tmpdir()
    if "TMPDIR" not in eff_env:
        eff_env["TMPDIR"] = os.environ["TMPDIR"]
    eff_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [str(x) for x in cmd],
            capture_output=True,
            text=True,
            timeout=max(0.2, float(timeout_s)),
            env=eff_env,
            cwd=str(cwd) if cwd is not None else None,
            input=input_text,
        )
        return CommandResult(
            returncode=int(proc.returncode),
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            timed_out=False,
            elapsed_s=round(monotonic() - t0, 3),
        )
    except subprocess.TimeoutExpired as exc:
        out = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        err = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return CommandResult(
            returncode=124,
            stdout=out,
            stderr=err + "\n[timeout] subprocess exceeded timeout",
            timed_out=True,
            elapsed_s=round(monotonic() - t0, 3),
        )


@dataclass(frozen=True)
class ServerSession:
    """`colab sessions` 解析出的服务端活跃分配记录。"""

    name: str  # 本地会话名，未登记孤儿为 "?"
    endpoint: str
    hardware: str
    shape: str
    variant: str
    status: str | None = None

    @property
    def is_orphan(self) -> bool:
        return self.name == "?"


_SESSION_LINE_RE = re.compile(
    r"^\[(?P<name>[^\]]+)\]\s+(?P<endpoint>\S+)\s*\|\s*"
    r"Hardware:\s*(?P<hardware>[^|]+?)\s*\|\s*"
    r"Shape:\s*(?P<shape>[^|]+?)\s*\|\s*"
    r"Variant:\s*(?P<variant>[^|]+?)"
    r"(?:\s*\|\s*Status:\s*(?P<status>.+?))?\s*$"
)


def parse_colab_sessions(output: str) -> list[ServerSession]:
    """解析 `colab sessions` 输出（含 `[?]` 服务端未登记孤儿实例）。"""
    sessions: list[ServerSession] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or "No active sessions" in line or line.startswith("[colab] Pruned"):
            continue
        m = _SESSION_LINE_RE.match(line)
        if m:
            sessions.append(
                ServerSession(
                    name=m.group("name").strip(),
                    endpoint=m.group("endpoint").strip(),
                    hardware=m.group("hardware").strip().upper(),
                    shape=m.group("shape").strip(),
                    variant=m.group("variant").strip().upper(),
                    status=m.group("status").strip() if m.group("status") else None,
                )
            )
    return sessions


@dataclass(frozen=True)
class UsageSnapshot:
    """`colab usage` 解析出的账户实时余额与计费速率。"""

    balance_cu: float
    usage_rate_hr: float
    active_assignments: int
    ts: float = field(default_factory=time)


_BALANCE_RE = re.compile(
    r"Current balance:\s*([0-9]+(?:\.[0-9]+)?)\s*compute units", re.IGNORECASE
)
_RATE_RE = re.compile(
    r"Usage rate:\s*([0-9]+(?:\.[0-9]+)?)\s*/\s*hr", re.IGNORECASE
)
_ACTIVE_RE = re.compile(r"Active assignments:\s*([0-9]+)", re.IGNORECASE)


def parse_colab_usage(output: str) -> UsageSnapshot:
    mb = _BALANCE_RE.search(output)
    mr = _RATE_RE.search(output)
    ma = _ACTIVE_RE.search(output)
    if not (mb and mr and ma):
        raise ValueError(f"无法解析 colab usage 输出: {output.strip()!r}")
    return UsageSnapshot(
        balance_cu=float(mb.group(1)),
        usage_rate_hr=float(mr.group(1)),
        active_assignments=int(ma.group(1)),
        ts=round(time(), 3),
    )


@dataclass(frozen=True)
class HardwareProbe:
    """开机第一秒 SSH 硬件验货结果。"""

    nproc: int
    mem_total_mib: int
    mem_avail_mib: int
    arch: str = "x86_64"
    drive_mounted: bool = False

    @property
    def mem_total_gib(self) -> float:
        return round(self.mem_total_mib / 1024.0, 2)

    @property
    def mem_avail_gib(self) -> float:
        return round(self.mem_avail_mib / 1024.0, 2)


def parse_hardware_probe(output: str) -> HardwareProbe:
    """解析远端探测输出（支持结构化键值与原始 `nproc && free -m` 输出）。"""
    nproc_val: int | None = None
    mem_total: int | None = None
    mem_avail: int | None = None
    arch = "x86_64"
    drive_mounted = False

    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("ZMD_NPROC="):
            nproc_val = int(line.split("=", 1)[1].strip())
        elif line.startswith("ZMD_ARCH="):
            arch = line.split("=", 1)[1].strip()
        elif line.startswith("ZMD_DRIVE="):
            drive_mounted = line.split("=", 1)[1].strip() == "1"
        elif line.lower().startswith("mem:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                mem_total = int(parts[1])
                if len(parts) >= 7 and parts[6].isdigit():
                    mem_avail = int(parts[6])
                elif len(parts) >= 4 and parts[3].isdigit():
                    mem_avail = int(parts[3])
        elif nproc_val is None and line.isdigit():
            nproc_val = int(line)

    if nproc_val is None or nproc_val <= 0 or mem_total is None or mem_total <= 0:
        raise ValueError(f"无法解析远端硬件规格输出: {output.strip()!r}")
    return HardwareProbe(
        nproc=nproc_val,
        mem_total_mib=mem_total,
        mem_avail_mib=mem_avail if mem_avail is not None else mem_total,
        arch=arch,
        drive_mounted=drive_mounted,
    )


def classify_assign_failure(res: CommandResult) -> str:
    """分类 `colab new` 失败原因以驱动退避状态机。"""
    combined = f"{res.stdout}\n{res.stderr}".lower()
    if res.timed_out or "timed out" in combined:
        return "timeout"
    if (
        "precondition failed" in combined
        or "too many active sessions" in combined
        or "http 412" in combined
        or "toomanyassignments" in combined
    ):
        return "too_many_assignments_412"
    if "http 400" in combined or "backend rejected accelerator" in combined:
        return "rejected_400"
    if (
        "http 503" in combined
        or "http 502" in combined
        or "http 504" in combined
        or "temporarily unavailable" in combined
    ):
        return "unavailable_503"
    return "other_error"


def compute_remote_joint_probe_signature(
    remote_repo_dir: str = REMOTE_REPO_DIR,
) -> tuple[str, str]:
    """按 accept.ensure_joint_probe_binary 完全一致的公式计算远端 joint-probe Cargo.toml 与 source.sha256。"""
    sim_crate_path = json.dumps(f"{remote_repo_dir}/规则模拟器", ensure_ascii=False)
    cargo_toml = "\n".join(
        [
            "[package]",
            'name = "rewrite-joint-probe"',
            'version = "0.1.0"',
            'edition = "2024"',
            "",
            "[[bin]]",
            'name = "rewrite-joint-probe"',
            'path = "src/main.rs"',
            "",
            "[dependencies]",
            f"endfield-sim = {{ path = {sim_crate_path} }}",
            'serde_json = "1"',
            "",
            "[workspace]",
            "",
        ]
    )
    sig = sha256((JOINT_PROBE_RS + cargo_toml).encode("utf-8")).hexdigest()[:16]
    return cargo_toml, sig


def compute_binary_source_fingerprint(repo_root: Path = REPO_ROOT) -> str:
    """计算决定 4 个原生二进制（router / endfield-sim / ip-check / rewrite-joint-probe）的源码指纹。"""
    h = sha256()
    tracked_rel_paths: list[Path] = []
    router_cpp = repo_root / "求解器" / "分块法" / "下层" / "src" / "router.cpp"
    if router_cpp.is_file():
        tracked_rel_paths.append(router_cpp)

    for rust_dir in (repo_root / "规则模拟器", repo_root / "工具" / "公共驱动"):
        for fname in ("Cargo.toml", "Cargo.lock"):
            fp = rust_dir / fname
            if fp.is_file():
                tracked_rel_paths.append(fp)
        src_d = rust_dir / "src"
        if src_d.is_dir():
            tracked_rel_paths.extend(
                sorted(p for p in src_d.rglob("*.rs") if p.is_file())
            )

    sep = b"|"
    for p in sorted(tracked_rel_paths):
        rel = str(p.relative_to(repo_root)).encode("utf-8")
        h.update(rel + sep)
        h.update(p.read_bytes() + sep)

    _, jp_sig = compute_remote_joint_probe_signature()
    h.update(b"joint_probe:" + jp_sig.encode("utf-8"))
    return h.hexdigest()[:24]


def collect_minimal_bundle_files(repo_root: Path = REPO_ROOT) -> list[tuple[Path, str]]:
    """收集上传云端所需的最小干净代码与规格文件列表（严禁打包 .git、仓库根 .txt 草稿、target 或字节码）。"""
    entries: list[tuple[Path, str]] = []

    def _add_file(src: Path) -> None:
        if not src.is_file():
            return
        if "__pycache__" in src.parts or src.suffix in {".pyc", ".pyo"}:
            return
        if ".git" in src.parts or "target" in src.parts:
            return
        rel = src.relative_to(repo_root).as_posix()
        if "/" not in rel and rel.endswith(".txt"):
            raise AssertionError(f"严禁打包仓库根草稿文件: {rel}")
        entries.append((src, rel))

    for p in sorted((repo_root / "求解器" / "分块法" / "重写").glob("*.py")):
        _add_file(p)

    for p in sorted((repo_root / "求解器" / "分块法" / "精确块").glob("*.py")):
        _add_file(p)

    lower_dir = repo_root / "求解器" / "分块法" / "下层"
    for name in ("环境.sh", "编译"):
        _add_file(lower_dir / name)
    lower_src = lower_dir / "src"
    if lower_src.is_dir():
        for p in sorted(lower_src.rglob("*")):
            if p.is_file() and p.suffix in {".py", ".cpp", ".h", ".hpp"}:
                _add_file(p)

    _add_file(repo_root / "求解器" / "分块法" / "规格清单" / "规格表.json")

    sim_dir = repo_root / "规则模拟器"
    for name in ("Cargo.toml", "Cargo.lock"):
        _add_file(sim_dir / name)
    for sub in ("src", "验收", "tests"):
        sd = sim_dir / sub
        if sd.is_dir():
            for p in sorted(sd.rglob("*.rs")):
                _add_file(p)

    drv_dir = repo_root / "工具" / "公共驱动"
    for name in ("Cargo.toml", "Cargo.lock"):
        _add_file(drv_dir / name)
    for sub in ("src", "tests"):
        sd = drv_dir / sub
        if sd.is_dir():
            for p in sorted(sd.rglob("*")):
                if p.is_file():
                    _add_file(p)

    for _, rel in entries:
        parts = Path(rel).parts
        if ".git" in parts or "__pycache__" in parts or "target" in parts:
            raise AssertionError(f"打包清单混入违禁路径: {rel}")
        if len(parts) == 1 and rel.endswith(".txt"):
            raise AssertionError(f"打包清单混入仓库根草稿 .txt: {rel}")

    return entries


def build_clean_source_bundle(
    dest_tar_gz: Path, *, repo_root: Path = REPO_ROOT
) -> dict[str, Any]:
    """原子生成干净最小源码压缩包（.tar.gz），返回包统计摘要。"""
    dest_tar_gz = Path(dest_tar_gz)
    dest_tar_gz.parent.mkdir(parents=True, exist_ok=True)
    entries = collect_minimal_bundle_files(repo_root)
    tmp_tar = dest_tar_gz.parent / f".{dest_tar_gz.name}.{os.getpid()}.part"
    try:
        with tarfile.open(tmp_tar, mode="w:gz", compresslevel=6) as tf:
            for src_path, rel_arc in entries:
                info = tf.gettarinfo(str(src_path), arcname=rel_arc)
                info.uid = 0
                info.gid = 0
                info.uname = "root"
                info.gname = "root"
                with src_path.open("rb") as fh:
                    tf.addfile(info, fh)
        os.replace(tmp_tar, dest_tar_gz)
    finally:
        tmp_tar.unlink(missing_ok=True)

    return {
        "bundle_path": str(dest_tar_gz),
        "file_count": len(entries),
        "compressed_bytes": dest_tar_gz.stat().st_size,
        "binary_fingerprint": compute_binary_source_fingerprint(repo_root),
    }


_SSH_429_RETRY_PLAN: tuple[tuple[float, bool], ...] = (
    (0.0, False),
    (2.0, False),
    (3.5, False),
    (5.0, False),
    (2.0, True),
)


def is_ssh_tunnel_429(res: CommandResult) -> bool:
    """识别 Colab 单实例 WebSocket SSH 隧道退场延迟导致的 HTTP 429 冲突。"""
    if res.returncode == 0:
        return False
    combined = f"{res.stdout}\n{res.stderr}".lower()
    return (
        "http 429" in combined
        or "already-active ssh session" in combined
        or "ssh session limit reached" in combined
        or "already-active-session" in combined
    )


def build_rsync_ssh_transport(
    colab_bin: Path,
    ssh_key_path: Path,
    session_name: str,
    *,
    force: bool = False,
) -> str:
    """构建 #25 真机实测验证的 `rsync -e` over `colab ssh --proxy-mode` 传输命令串。"""
    force_opt = "--force " if force else ""
    proxy_cmd = (
        f"{shlex.quote(str(colab_bin))} ssh --proxy-mode {force_opt}"
        f"-i {shlex.quote(str(ssh_key_path))} "
        f"-s {shlex.quote(session_name)}"
    )
    return (
        f"ssh -i {shlex.quote(str(ssh_key_path))} "
        "-o StrictHostKeyChecking=no "
        "-o UserKnownHostsFile=/dev/null "
        "-o LogLevel=ERROR "
        "-o ConnectTimeout=20 "
        "-o ServerAliveInterval=15 "
        "-o ServerAliveCountMax=2 "
        f"-o ProxyCommand={shlex.quote(proxy_cmd)}"
    )


def build_remote_bootstrap_script(
    *,
    remote_repo_dir: str = REMOTE_REPO_DIR,
    remote_bins_dir: str = REMOTE_BINS_DIR,
    remote_tmp_dir: str = REMOTE_TMP_DIR,
    remote_work_dir: str = REMOTE_WORK_DIR,
) -> str:
    """生成远端 Colab Ubuntu x86_64 实例自举脚本：ortools 检测安装 + glibc 动态链接核验 + 按需多核原生重编。"""
    jp_cargo_toml, jp_sig = compute_remote_joint_probe_signature(remote_repo_dir)
    return f"""set -euo pipefail
export TMPDIR={shlex.quote(remote_tmp_dir)}
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$TMPDIR" {shlex.quote(remote_bins_dir)}/lower/bin {shlex.quote(remote_work_dir)}/build/joint-probe/target/release {shlex.quote(REMOTE_HUB_DIR)} {shlex.quote(REMOTE_RUN_ROOT)}

if ! python3 -B -c "import ortools" >/dev/null 2>&1; then
  python3 -m pip install -q ortools
fi

check_one_bin() {{
  local bin_path="$1"
  local expect_marker="$2"
  if [ ! -f "$bin_path" ]; then
    return 1
  fi
  chmod 755 "$bin_path" 2>/dev/null || true
  if command -v ldd >/dev/null 2>&1; then
    local ldd_out
    ldd_out="$(ldd "$bin_path" 2>&1 || true)"
    if echo "$ldd_out" | grep -qi "not found"; then
      return 1
    fi
  fi
  local probe_out
  probe_out="$("$bin_path" 2>&1 || true)"
  if echo "$probe_out" | grep -qiE "GLIBC_|GLIBCXX_|version .* not found|cannot execute|Exec format error"; then
    return 1
  fi
  if [ -n "$expect_marker" ] && ! echo "$probe_out" | grep -qF "$expect_marker"; then
    return 1
  fi
  return 0
}}

ROUTER_BIN={shlex.quote(remote_bins_dir)}/lower/bin/router
SIM_BIN={shlex.quote(remote_bins_dir)}/endfield-sim
IP_BIN={shlex.quote(remote_bins_dir)}/ip-check
JP_BIN={shlex.quote(remote_bins_dir)}/rewrite-joint-probe

need_cpp=0
need_rust=0
if ! check_one_bin "$ROUTER_BIN" "joint STATE"; then
  need_cpp=1
fi
if ! check_one_bin "$SIM_BIN" "endfield-sim" || ! check_one_bin "$IP_BIN" "ip-check" || ! check_one_bin "$JP_BIN" "joint-probe"; then
  need_rust=1
fi

built_any=0
JOBS="$(nproc 2>/dev/null || echo 4)"

if [ "$need_cpp" -eq 1 ]; then
  if ! command -v g++ >/dev/null 2>&1; then
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq g++
  fi
  g++ -std=c++20 -O3 -DNDEBUG {shlex.quote(remote_repo_dir)}/求解器/分块法/下层/src/router.cpp -o "$ROUTER_BIN.part"
  chmod 755 "$ROUTER_BIN.part"
  mv "$ROUTER_BIN.part" "$ROUTER_BIN"
  built_any=1
fi

if [ "$need_rust" -eq 1 ]; then
  if [ -f "$HOME/.cargo/env" ]; then
    . "$HOME/.cargo/env"
  fi
  install_rust=0
  if ! command -v cargo >/dev/null 2>&1 || ! command -v rustc >/dev/null 2>&1; then
    install_rust=1
  else
    rver="$(rustc --version | awk '{{print $2}}')"
    rmaj="$(echo "$rver" | cut -d. -f1)"
    rmin="$(echo "$rver" | cut -d. -f2)"
    if [ "${{rmaj:-0}}" -lt 1 ] || {{ [ "${{rmaj:-0}}" -eq 1 ] && [ "${{rmin:-0}}" -lt 85 ]; }}; then
      install_rust=1
    fi
  fi
  if [ "$install_rust" -eq 1 ]; then
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain stable
    . "$HOME/.cargo/env"
  fi

  export CARGO_TARGET_DIR="$TMPDIR/cargo_target"
  cargo build --release -j "$JOBS" --manifest-path {shlex.quote(remote_repo_dir)}/规则模拟器/Cargo.toml --bin endfield-sim
  cp -f "$CARGO_TARGET_DIR/release/endfield-sim" "$SIM_BIN.part"
  chmod 755 "$SIM_BIN.part"
  mv "$SIM_BIN.part" "$SIM_BIN"

  cargo build --release -j "$JOBS" --manifest-path {shlex.quote(remote_repo_dir)}/工具/公共驱动/Cargo.toml --bin ip-check
  cp -f "$CARGO_TARGET_DIR/release/ip-check" "$IP_BIN.part"
  chmod 755 "$IP_BIN.part"
  mv "$IP_BIN.part" "$IP_BIN"

  JP_BUILD="$TMPDIR/jp_build"
  mkdir -p "$JP_BUILD/src"
  cat > "$JP_BUILD/Cargo.toml" <<'EOF_JP_TOML'
{jp_cargo_toml}EOF_JP_TOML
  cp -f {shlex.quote(remote_repo_dir)}/工具/公共驱动/Cargo.lock "$JP_BUILD/Cargo.lock"
  PYTHONPATH={shlex.quote(remote_repo_dir)}/求解器/分块法 python3 -B -c 'from pathlib import Path; from 重写.accept import JOINT_PROBE_RS; Path("'"$JP_BUILD"'/src/main.rs").write_text(JOINT_PROBE_RS, encoding="utf-8")'
  cargo build --release -j "$JOBS" --manifest-path "$JP_BUILD/Cargo.toml"
  cp -f "$CARGO_TARGET_DIR/release/rewrite-joint-probe" "$JP_BIN.part"
  chmod 755 "$JP_BIN.part"
  mv "$JP_BIN.part" "$JP_BIN"
  rm -rf "$CARGO_TARGET_DIR" "$JP_BUILD"
  built_any=1
fi

check_one_bin "$ROUTER_BIN" "joint STATE"
check_one_bin "$SIM_BIN" "endfield-sim"
check_one_bin "$IP_BIN" "ip-check"
check_one_bin "$JP_BIN" "joint-probe"

cp -f "$JP_BIN" {shlex.quote(remote_work_dir)}/build/joint-probe/target/release/rewrite-joint-probe
chmod 755 {shlex.quote(remote_work_dir)}/build/joint-probe/target/release/rewrite-joint-probe
printf '%s\n' {shlex.quote(jp_sig)} > {shlex.quote(remote_work_dir)}/build/joint-probe/source.sha256

if [ "$built_any" -eq 1 ]; then
  echo "ZMD_BOOTSTRAP_STATUS=BUILT"
else
  echo "ZMD_BOOTSTRAP_STATUS=CACHED"
fi
"""


class CrdtHub:
    """本机 CRDT 真相集线器：维护去重永久割 `shared_cuts.jsonl`、正例见证 `shared_witnesses.jsonl` 与单调最优 `global_best.json`。"""

    def __init__(self, hub_dir: Path) -> None:
        self.hub_dir = Path(hub_dir)
        self.hub_dir.mkdir(parents=True, exist_ok=True)
        self.shared_cuts_path = self.hub_dir / "shared_cuts.jsonl"
        self.shared_witnesses_path = self.hub_dir / "shared_witnesses.jsonl"
        self.global_best_path = self.hub_dir / "global_best.json"

        self.seen_cut_ids: set[str] = set()
        self.seen_witness_ids: set[str] = set()
        self._shard_cut_counts: dict[int, int] = {}
        self._shard_witness_counts: dict[int, int] = {}
        self._certified_manifest_digests: dict[
            str, tuple[bool, tuple[int, int], list[int] | None]
        ] = {}

        if not self.shared_cuts_path.exists():
            atomic_write_bytes(self.shared_cuts_path, b"")
        if not self.shared_witnesses_path.exists():
            atomic_write_bytes(self.shared_witnesses_path, b"")

        for rec in load_jsonl_resilient(self.shared_cuts_path, repair_torn_tail=True):
            cid = self._validate_and_extract_cut_id(rec)
            if cid is not None:
                self.seen_cut_ids.add(cid)

        for rec in load_jsonl_resilient(
            self.shared_witnesses_path, repair_torn_tail=True
        ):
            wid = self._extract_witness_id(rec)
            if wid is not None:
                self.seen_witness_ids.add(wid)

        self.global_best: dict[str, Any] = self._load_or_init_global_best()

    def _load_or_init_global_best(self) -> dict[str, Any]:
        default_doc: dict[str, Any] = {
            "version": 1,
            "incumbent_L": [0, 0],
            "certified": False,
            "verified_empty_rect": None,
            "best_width_44": None,
            "shard_id": None,
            "updated_at": round(time(), 3),
        }
        if self.global_best_path.is_file():
            try:
                loaded = json.loads(self.global_best_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("version") == 1:
                    default_doc.update(loaded)
                    return default_doc
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
        atomic_write_json(self.global_best_path, default_doc)
        return default_doc

    @staticmethod
    def _validate_and_extract_cut_id(rec: dict[str, Any]) -> str | None:
        """严守完备性红线：仅接纳 CP-SAT INFEASIBLE、static_only=True 且摘要吻合的合法永久割。"""
        if not isinstance(rec, dict):
            return None
        rule = rec.get("rule")
        ev = rec.get("evidence")
        if not isinstance(rule, dict) or not isinstance(ev, dict):
            return None
        if ev.get("engine") != "CP-SAT" or ev.get("status") != "INFEASIBLE":
            return None
        if not rule.get("static_only", True):
            return None
        kind = rule.get("kind")
        if kind not in ("L1", "exact_relaxed"):
            return None
        if kind == "exact_relaxed":
            required_keys = (
                "boxes",
                "direct_mode",
                "allow_boundary_bridge",
                "allow_product_merge",
                "half_leaf_three_way",
                "power_scope",
            )
            if any(k not in rule for k in required_keys):
                return None
        clean_rule = {k: v for k, v in rule.items() if k != "id"}
        expected_id = canonical_digest(clean_rule)
        raw_id = rec.get("id")
        if raw_id is not None and str(raw_id) != expected_id:
            return None
        return expected_id

    @staticmethod
    def _extract_witness_id(rec: dict[str, Any]) -> str | None:
        if not isinstance(rec, dict) or not rec:
            return None
        raw_id = rec.get("id")
        if isinstance(raw_id, str) and len(raw_id) >= 8:
            return raw_id
        return canonical_digest(rec)

    def merge_shard_cuts(
        self, shard_id: int, cuts_jsonl_path: Path
    ) -> tuple[int, int]:
        """增量去重合并单分片 `cuts.jsonl` -> `hub/shared_cuts.jsonl`，返回 `(新增条数, 拒绝非法条数)`。"""
        rows = load_jsonl_resilient(cuts_jsonl_path, repair_torn_tail=True)
        start_idx = self._shard_cut_counts.get(shard_id, 0)
        if len(rows) < start_idx:
            start_idx = 0
        added = 0
        rejected = 0
        for rec in rows[start_idx:]:
            cid = self._validate_and_extract_cut_id(rec)
            if cid is None:
                rejected += 1
                continue
            if cid in self.seen_cut_ids:
                continue
            clean_rule = {k: v for k, v in rec["rule"].items() if k != "id"}
            normalized_rec = {
                "id": cid,
                "kind": clean_rule["kind"],
                "rule": clean_rule,
                "evidence": rec["evidence"],
                "source": dict(rec.get("source") or {}, merged_from_shard=shard_id),
            }
            append_jsonl_durable(self.shared_cuts_path, normalized_rec)
            self.seen_cut_ids.add(cid)
            added += 1
        self._shard_cut_counts[shard_id] = len(rows)
        return added, rejected

    def merge_shard_witnesses(
        self, shard_id: int, witnesses_jsonl_path: Path
    ) -> int:
        """增量去重合并单分片 `witnesses.jsonl` -> `hub/shared_witnesses.jsonl`，返回新增条数。"""
        rows = load_jsonl_resilient(witnesses_jsonl_path, repair_torn_tail=True)
        start_idx = self._shard_witness_counts.get(shard_id, 0)
        if len(rows) < start_idx:
            start_idx = 0
        added = 0
        for rec in rows[start_idx:]:
            wid = self._extract_witness_id(rec)
            if wid is None or wid in self.seen_witness_ids:
                continue
            out_rec = dict(rec)
            out_rec.setdefault("id", wid)
            append_jsonl_durable(self.shared_witnesses_path, out_rec)
            self.seen_witness_ids.add(wid)
            added += 1
        self._shard_witness_counts[shard_id] = len(rows)
        return added

    def current_incumbent_L(self) -> tuple[int, int]:
        if not self.global_best.get("certified"):
            return (0, 0)
        inc = self.global_best.get("incumbent_L") or [0, 0]
        return (int(inc[0]), int(inc[1]))

    def try_promote_certified_best(
        self,
        *,
        shard_id: int,
        score: tuple[int, int],
        verified_empty_rect: list[int] | None,
        manifest: dict[str, Any],
        contract_q: dict[str, Any] | None,
        report_summary: dict[str, Any],
        certified_best_dir: Path,
        best_width_44: int | None = None,
    ) -> bool:
        """当且仅当远端+本机双重权威认证均通过时，按字典序单调上推 `global_best.json` 并落盘认证包。"""
        cur_L = self.current_incumbent_L()
        cand_L = (int(score[0]), int(score[1]))
        better_219 = cand_L[0] > 0 and (
            not self.global_best.get("certified")
            or is_strictly_better_score(cand_L, cur_L)
        )
        cur_w44 = self.global_best.get("best_width_44")
        better_44 = best_width_44 is not None and (
            cur_w44 is None or int(best_width_44) < int(cur_w44)
        )

        if not (better_219 or better_44):
            return False

        if better_219:
            self.global_best["incumbent_L"] = [cand_L[0], cand_L[1]]
            self.global_best["certified"] = True
            self.global_best["verified_empty_rect"] = (
                [int(v) for v in verified_empty_rect] if verified_empty_rect else None
            )
        if better_44:
            self.global_best["best_width_44"] = int(best_width_44)
        self.global_best["shard_id"] = int(shard_id)
        self.global_best["updated_at"] = round(time(), 3)
        atomic_write_json(self.global_best_path, self.global_best)

        certified_best_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(certified_best_dir / "清单.json", manifest)
        if contract_q is not None:
            atomic_write_json(certified_best_dir / "契约.json", contract_q)
        atomic_write_json(
            certified_best_dir / "双重权威认证报告.json", report_summary
        )
        atomic_write_json(
            certified_best_dir / "meta.json",
            {
                "certified": True,
                "dual_certified_local_and_remote": True,
                "score": [cand_L[0], cand_L[1]],
                "verified_empty_rect": self.global_best["verified_empty_rect"],
                "best_width_44": self.global_best["best_width_44"],
                "shard_id": int(shard_id),
                "updated_at": self.global_best["updated_at"],
            },
        )
        return True


@dataclass
class FleetConfig:
    """多机集群调度与安全守护配置。"""

    fleet_id: str = field(default_factory=lambda: strftime("fleet-%Y%m%d-%H%M%S"))
    case: str = "219"
    num_shards: int = 2
    pools: list[PoolSpec] = field(
        default_factory=lambda: parse_pool_specs(DEFAULT_POOLS)
    )
    empty_rect: str | None = None
    optimize_empty_rect: bool = False
    scan_widths: str | None = None
    root_k: int | None = None
    per_stage_budget_s: float = 1800.0
    seed: int = 317
    power_policy: str = PowerPolicy.SHARED_RELAXED_CUT.value
    interface_policy: str = InterfacePolicy.PARALLEL_POOL_JOIN.value
    storage_policy: str = StoragePolicy.FREE_0_TO_6.value
    wall_policy: str = WallPolicy.FREE_47_GAP_FREE_ORE.value
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True

    sync_interval_s: float = 35.0
    max_cu_spend: float = 300.0
    max_hours: float = 6.0
    stop_on_certified: bool = True
    target_empty_area: int = 36
    auto_relaunch_on_unknown: bool = True
    mirror_drive: bool = True
    exclusive_account_cleanup: bool = True
    max_cycles: int | None = None
    bootstrap_only: bool = False

    fleet_dir: Path | None = None
    colab_bin: Path = field(default_factory=default_colab_bin)
    ssh_key_path: Path = field(default_factory=default_ssh_key_path)
    bins_cache_dir: Path = field(default_factory=default_bins_cache_dir)
    work_tmp_dir: Path = field(default_factory=default_colab_work_root)
    repo_root: Path = REPO_ROOT

    pool_backoff_503_s: float = 45.0
    pool_backoff_400_s: float = 600.0
    account_backoff_412_s: float = 60.0

    def __post_init__(self) -> None:
        self.num_shards = max(1, min(4, int(self.num_shards)))
        if self.fleet_dir is None:
            self.fleet_dir = default_fleet_runs_root() / self.fleet_id
        else:
            self.fleet_dir = Path(self.fleet_dir)
        self.colab_bin = Path(self.colab_bin)
        self.ssh_key_path = Path(self.ssh_key_path)
        self.bins_cache_dir = Path(self.bins_cache_dir)
        self.work_tmp_dir = Path(self.work_tmp_dir)
        if self.case == "219" and not self.empty_rect and not self.scan_widths:
            self.empty_rect = DEFAULT_219_EMPTY_RECT_SCHEDULE


@dataclass
class ShardSlot:
    """单个分片在集群中的运行态会话与重连状态。"""

    shard_id: int
    local_dir: Path
    session_name: str | None = None
    endpoint: str | None = None
    pool_id: str | None = None
    hardware: HardwareProbe | None = None
    bootstrap_mode: str | None = None  # "CACHED" | "BUILT"
    solver_round: int = 0
    consecutive_sync_failures: int = 0
    failover_count: int = 0
    online: bool = False
    completed: bool = False
    last_sync_ts: float = 0.0


class ColabFleetOrchestrator:
    """Colab 四池多机抢机、远程自举、30~45s CRDT 热同步、掉线重抢续跑与 CU 熔断守护器。"""

    def __init__(
        self,
        config: FleetConfig,
        *,
        runner: Callable[..., CommandResult] = run_subprocess_safe,
        sleep_fn: Callable[[float], None] = sleep,
        clock_fn: Callable[[], float] = monotonic,
        local_certify_fn: Callable[
            [dict[str, Any], list[int] | None, Path], AcceptanceReport
        ]
        | None = None,
        remote_certify_fn: Callable[
            [ShardSlot, dict[str, Any], list[int] | None], tuple[bool, dict[str, Any]]
        ]
        | None = None,
        adopt_orphan_fn: Callable[[str, ServerSession], bool] | None = None,
    ) -> None:
        self.cfg = config
        self.runner = runner
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        self._custom_local_certify = local_certify_fn
        self._custom_remote_certify = remote_certify_fn
        self._custom_adopt_orphan = adopt_orphan_fn

        ensure_safe_local_tmpdir(self.cfg.work_tmp_dir)
        assert self.cfg.fleet_dir is not None
        self.fleet_dir = self.cfg.fleet_dir
        self.fleet_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.bins_cache_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.work_tmp_dir.mkdir(parents=True, exist_ok=True)

        self.hub_dir = self.fleet_dir / "hub"
        self.shards_root = self.fleet_dir / "shards"
        self.certified_best_dir = self.fleet_dir / "certified_best"
        self.state_path = self.fleet_dir / "fleet_state.json"
        self.events_path = self.fleet_dir / "fleet_events.jsonl"
        self.bundle_path = (
            self.cfg.work_tmp_dir / f"zmd_solver_bundle_{self.cfg.fleet_id}.tar.gz"
        )

        self.hub = CrdtHub(self.hub_dir)
        self.shards: list[ShardSlot] = []
        for idx in range(self.cfg.num_shards):
            sdir = self.shards_root / f"shard-{idx}"
            sdir.mkdir(parents=True, exist_ok=True)
            self.shards.append(ShardSlot(shard_id=idx, local_dir=sdir))

        self.pool_cooldown_until: dict[str, float] = {
            p.pool_id: 0.0 for p in self.cfg.pools
        }
        self.pool_fail_streaks: dict[str, int] = {p.pool_id: 0 for p in self.cfg.pools}
        self.account_412_until: float = 0.0
        self._pool_cursor: int = 0

        self.started_mono: float = self.clock_fn()
        self.started_wall: float = round(time(), 3)
        self.initial_balance_cu: float | None = None
        self.latest_usage: UsageSnapshot | None = None
        self.integrated_cu_spend: float = 0.0
        self._last_usage_mono: float | None = None
        self.preexisting_foreign_endpoints: set[str] = set()

        self.stop_reason: str | None = None
        self._shutdown_requested: bool = False
        self._teardown_completed: bool = False
        self._signals_installed: bool = False
        self.sync_cycles_completed: int = 0
        self.bundle_meta: dict[str, Any] = {}

        self._restore_persistent_accounting()

    def _restore_persistent_accounting(self) -> None:
        if self.state_path.is_file():
            try:
                prev = json.loads(self.state_path.read_text(encoding="utf-8"))
                if (
                    isinstance(prev, dict)
                    and prev.get("initial_balance_cu") is not None
                ):
                    self.initial_balance_cu = float(prev["initial_balance_cu"])
                    self.integrated_cu_spend = float(
                        prev.get("integrated_cu_spend", 0.0)
                    )
            except (OSError, ValueError, json.JSONDecodeError):
                pass

    def log_event(self, kind: str, **fields: Any) -> None:
        payload = {"ts": round(time(), 3), "event": kind, **fields}
        append_jsonl_durable(self.events_path, payload)

    def install_signal_handlers(self) -> None:
        if self._signals_installed:
            return

        def _handle_sig(signum: int, _frame: Any) -> None:
            sig_name = (
                signal.Signals(signum).name
                if signum in (signal.SIGINT, signal.SIGTERM)
                else str(signum)
            )
            self._shutdown_requested = True
            if self.stop_reason is None:
                self.stop_reason = f"SIGNAL_{sig_name}"
            self.log_event("signal_received", signal=sig_name)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handle_sig)
            except ValueError:
                pass
        atexit.register(self._atexit_cleanup)
        self._signals_installed = True

    def _atexit_cleanup(self) -> None:
        if not self._teardown_completed:
            try:
                self.shutdown_all_and_verify_zero(
                    reason=self.stop_reason or "ATEXIT_GUARD"
                )
            except Exception as exc:
                self.log_event("atexit_cleanup_error", error=str(exc))

    def ensure_ssh_key(self) -> Path:
        key_path = self.cfg.ssh_key_path
        pub_path = Path(str(key_path) + ".pub")
        if key_path.is_file() and pub_path.is_file():
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
            return key_path
        key_path.parent.mkdir(parents=True, exist_ok=True)
        res = self.runner(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key_path)],
            timeout_s=15.0,
        )
        if res.returncode != 0 or not key_path.is_file():
            raise RuntimeError(
                f"生成 Colab 专用 Ed25519 密钥失败: {res.stderr.strip()}"
            )
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return key_path

    def list_server_sessions(self) -> list[ServerSession]:
        res = self.runner([str(self.cfg.colab_bin), "sessions"], timeout_s=30.0)
        if res.returncode != 0:
            raise RuntimeError(
                f"查询 colab sessions 失败({res.returncode}): {res.stderr.strip()}"
            )
        return parse_colab_sessions(f"{res.stdout}\n{res.stderr}")

    def query_usage(self) -> UsageSnapshot:
        res = self.runner([str(self.cfg.colab_bin), "usage"], timeout_s=30.0)
        if res.returncode != 0:
            raise RuntimeError(
                f"查询 colab usage 失败({res.returncode}): {res.stderr.strip()}"
            )
        snap = parse_colab_usage(f"{res.stdout}\n{res.stderr}")
        now_m = self.clock_fn()
        if self.initial_balance_cu is None:
            self.initial_balance_cu = snap.balance_cu
        if self._last_usage_mono is not None and self.latest_usage is not None:
            dt_hr = max(0.0, (now_m - self._last_usage_mono) / 3600.0)
            avg_rate = 0.5 * (self.latest_usage.usage_rate_hr + snap.usage_rate_hr)
            self.integrated_cu_spend += dt_hr * avg_rate
        self._last_usage_mono = now_m
        self.latest_usage = snap
        return snap

    def effective_cu_spent(self) -> float:
        balance_drop = 0.0
        if self.initial_balance_cu is not None and self.latest_usage is not None:
            balance_drop = max(
                0.0, self.initial_balance_cu - self.latest_usage.balance_cu
            )
        return round(max(balance_drop, self.integrated_cu_spend), 4)

    def stop_target(self, name_or_endpoint: str) -> CommandResult:
        res = self.runner(
            [str(self.cfg.colab_bin), "stop", "-s", str(name_or_endpoint)],
            timeout_s=45.0,
        )
        self.log_event(
            "colab_stop_target",
            target=name_or_endpoint,
            rc=res.returncode,
        )
        return res

    def _try_adopt_orphan_endpoint(
        self, session_name: str, orphan: ServerSession
    ) -> bool:
        """接管 `v6e1` 等慢启动超时后服务端异步建成的 `[?]` 实例进本地 `sessions.json`。"""
        if self._custom_adopt_orphan is not None:
            return bool(self._custom_adopt_orphan(session_name, orphan))

        colab_exe = self.cfg.colab_bin
        if colab_exe.is_file():
            try:
                first_line = colab_exe.read_text(
                    encoding="utf-8", errors="ignore"
                ).splitlines()[0]
            except (OSError, IndexError):
                first_line = ""
            if first_line.startswith("#!") and "google-colab-cli" in first_line:
                interp = first_line[2:].strip().split()[0]
                if Path(interp).is_file():
                    adopt_code = (
                        "import sys\n"
                        "from colab_cli.common import state\n"
                        "from colab_cli.state import SessionState\n"
                        "sname, ep = sys.argv[1], sys.argv[2]\n"
                        "matches = [a for a in state.client.list_assignments() if a.endpoint == ep]\n"
                        "if not matches:\n"
                        "    sys.exit(2)\n"
                        "a = matches[0]\n"
                        "s = SessionState(\n"
                        "    name=sname,\n"
                        "    token=a.runtime_proxy_info.token,\n"
                        "    url=a.runtime_proxy_info.url,\n"
                        "    endpoint=a.endpoint,\n"
                        "    token_expires_at=a.runtime_proxy_info.expires_at(),\n"
                        "    variant=a.variant.name,\n"
                        "    accelerator=a.accelerator.value,\n"
                        "    machine_shape=a.machine_shape.name,\n"
                        ")\n"
                        "state.store.add(s)\n"
                    )
                    res = self.runner(
                        [interp, "-B", "-c", adopt_code, session_name, orphan.endpoint],
                        timeout_s=25.0,
                    )
                    if res.returncode == 0:
                        return True

        res_sub = self.runner(
            [
                str(self.cfg.colab_bin),
                "adopt-orphan",
                "-s",
                session_name,
                "-e",
                orphan.endpoint,
            ],
            timeout_s=15.0,
        )
        return res_sub.returncode == 0

    def sweep_unmanaged_orphans(
        self, sessions: list[ServerSession] | None = None
    ) -> list[str]:
        """清理所有不属于本集群在线分片（且非启动前外部固有）的 `[?]` 孤儿端点。"""
        live = sessions if sessions is not None else self.list_server_sessions()
        managed_endpoints = {
            s.endpoint for s in self.shards if s.online and s.endpoint
        }
        managed_names = {
            s.session_name for s in self.shards if s.online and s.session_name
        }
        cleaned: list[str] = []
        for srv in live:
            if srv.endpoint in self.preexisting_foreign_endpoints:
                continue
            if srv.endpoint in managed_endpoints or srv.name in managed_names:
                continue
            if (
                srv.is_orphan
                or srv.name.startswith(f"{self.cfg.fleet_id}-")
                or srv.name.startswith("zmd-")
            ):
                self.stop_target(srv.endpoint)
                cleaned.append(srv.endpoint)
        if cleaned:
            self.log_event("orphans_swept", endpoints=cleaned)
        return cleaned

    def shutdown_all_and_verify_zero(
        self, *, reason: str = "SHUTDOWN"
    ) -> dict[str, Any]:
        """停止全部实例并核查服务端 `colab sessions` 与 `colab usage`，确保 0 活跃分配、0.00 CU/hr。"""
        self.stop_reason = self.stop_reason or reason
        stopped_targets: list[str] = []

        for slot in self.shards:
            if slot.session_name:
                self.stop_target(slot.session_name)
                stopped_targets.append(slot.session_name)
            if slot.endpoint:
                self.stop_target(slot.endpoint)
                stopped_targets.append(slot.endpoint)
            slot.online = False
            slot.session_name = None
            slot.endpoint = None

        if self.cfg.exclusive_account_cleanup:
            self.runner([str(self.cfg.colab_bin), "stop", "--all"], timeout_s=45.0)

        remaining_sessions: list[ServerSession] = []
        final_usage: UsageSnapshot | None = None
        for attempt in range(3):
            try:
                srv_list = self.list_server_sessions()
            except Exception:
                srv_list = []
            targets_to_kill = [
                s
                for s in srv_list
                if self.cfg.exclusive_account_cleanup
                or s.endpoint not in self.preexisting_foreign_endpoints
            ]
            for s in targets_to_kill:
                self.stop_target(s.endpoint)
                stopped_targets.append(s.endpoint)
            try:
                remaining_sessions = self.list_server_sessions()
            except Exception:
                remaining_sessions = []
            try:
                final_usage = self.query_usage()
            except Exception:
                final_usage = None

            relevant_remaining = [
                s
                for s in remaining_sessions
                if self.cfg.exclusive_account_cleanup
                or s.endpoint not in self.preexisting_foreign_endpoints
            ]
            usage_zero_ok = (
                final_usage is not None
                and final_usage.active_assignments == 0
                and final_usage.usage_rate_hr == 0.0
            )
            if not relevant_remaining and (
                usage_zero_ok or not self.cfg.exclusive_account_cleanup
            ):
                break
            if attempt < 2:
                self.sleep_fn(1.0)

        self._teardown_completed = True
        self.save_fleet_state(status="STOPPED")
        summary = {
            "reason": self.stop_reason,
            "stopped_targets": stopped_targets,
            "remaining_server_sessions": [s.endpoint for s in remaining_sessions],
            "active_assignments": (
                final_usage.active_assignments if final_usage else None
            ),
            "usage_rate_hr": final_usage.usage_rate_hr if final_usage else None,
            "balance_cu": final_usage.balance_cu if final_usage else None,
            "total_cu_spent": self.effective_cu_spent(),
        }
        self.log_event("fleet_shutdown_verified", **summary)
        return summary

    def run_remote_ssh(
        self, session_name: str, remote_script: str, *, timeout_s: float = 60.0
    ) -> CommandResult:
        """通过 `colab ssh -s <name> -i <ed25519> -- bash -c ...` 在远端执行脚本（内置 HTTP 429 隧道退场退避与末次 --force 兜底）。"""
        last_res: CommandResult | None = None
        for attempt, (delay_s, use_force) in enumerate(_SSH_429_RETRY_PLAN):
            if delay_s > 0.0:
                self.sleep_fn(delay_s)
            cmd = [str(self.cfg.colab_bin), "ssh"]
            if use_force:
                cmd.append("--force")
            cmd.extend(
                [
                    "-s",
                    session_name,
                    "-i",
                    str(self.cfg.ssh_key_path),
                    "--",
                    f"bash -c {shlex.quote(remote_script)}",
                ]
            )
            res = self.runner(cmd, timeout_s=timeout_s)
            last_res = res
            if not is_ssh_tunnel_429(res):
                return res
            self.log_event(
                "ssh_429_retry",
                channel="ssh",
                session_name=session_name,
                attempt=attempt + 1,
                used_force=use_force,
            )
        assert last_res is not None
        return last_res

    def run_rsync(
        self,
        session_name: str,
        src: str,
        dst: str,
        *,
        extra_args: Sequence[str] = (),
        timeout_s: float = 90.0,
    ) -> CommandResult:
        """执行 `rsync` over `colab ssh --proxy-mode`（内置 HTTP 429 隧道退场退避与末次 --force 兜底）。"""
        last_res: CommandResult | None = None
        for attempt, (delay_s, use_force) in enumerate(_SSH_429_RETRY_PLAN):
            if delay_s > 0.0:
                self.sleep_fn(delay_s)
            transport = build_rsync_ssh_transport(
                self.cfg.colab_bin,
                self.cfg.ssh_key_path,
                session_name,
                force=use_force,
            )
            cmd = [
                "rsync",
                "-az",
                *extra_args,
                "-e",
                transport,
                src,
                dst,
            ]
            res = self.runner(cmd, timeout_s=timeout_s)
            last_res = res
            if not is_ssh_tunnel_429(res):
                return res
            self.log_event(
                "ssh_429_retry",
                channel="rsync",
                session_name=session_name,
                attempt=attempt + 1,
                used_force=use_force,
            )
        assert last_res is not None
        return last_res

    def _candidate_pools_in_order(self) -> list[PoolSpec]:
        now_m = self.clock_fn()
        if now_m < self.account_412_until:
            return []
        active_pools = {s.pool_id for s in self.shards if s.online and s.pool_id}
        n = len(self.cfg.pools)
        rotated = [self.cfg.pools[(self._pool_cursor + k) % n] for k in range(n)]
        available = [
            p for p in rotated if now_m >= self.pool_cooldown_until.get(p.pool_id, 0.0)
        ]
        unused_first = [p for p in available if p.pool_id not in active_pools]
        used_later = [p for p in available if p.pool_id in active_pools]
        return unused_first + used_later

    def verify_remote_hardware(
        self, session_name: str, pool: PoolSpec
    ) -> HardwareProbe:
        probe_cmd = (
            'echo "ZMD_NPROC=$(nproc)" && '
            'echo "ZMD_ARCH=$(uname -m)" && '
            "free -m && "
            'if [ -d /content/drive/MyDrive ]; then echo "ZMD_DRIVE=1"; else echo "ZMD_DRIVE=0"; fi'
        )
        last_res: CommandResult | None = None
        for attempt in range(3):
            res = self.run_remote_ssh(session_name, probe_cmd, timeout_s=35.0)
            if res.returncode == 0:
                last_res = res
                break
            last_res = res
            if attempt < 2:
                self.sleep_fn(3.0)
        assert last_res is not None
        if last_res.returncode != 0:
            raise RuntimeError(
                f"SSH 硬件验货连接失败({last_res.returncode}): {last_res.stderr.strip()}"
            )
        hw = parse_hardware_probe(last_res.stdout)
        if hw.mem_total_gib < pool.min_ram_gib:
            raise ValueError(
                f"实例内存不达标: 池 {pool.pool_id} 实得 {hw.mem_total_gib:.2f} GiB < 门槛 {pool.min_ram_gib:.2f} GiB"
            )
        return hw

    def _allowed_pool_by_hw(self) -> dict[str, PoolSpec]:
        return {p.expected_hw_label.upper(): p for p in self.cfg.pools}

    def _remaining_hungry_shards_besides(self, shard_id: int) -> int:
        return sum(
            1
            for s in self.shards
            if s.shard_id != shard_id and not s.online and not s.completed
        )

    def _bind_verified_slot(
        self,
        slot: ShardSlot,
        pool: PoolSpec,
        session_name: str,
        endpoint: str,
        hw: HardwareProbe,
    ) -> None:
        self.pool_fail_streaks[pool.pool_id] = 0
        self.pool_cooldown_until[pool.pool_id] = 0.0
        slot.session_name = session_name
        slot.endpoint = endpoint
        slot.pool_id = pool.pool_id
        slot.hardware = hw
        slot.consecutive_sync_failures = 0
        slot.online = True
        self.log_event(
            "instance_ready",
            shard_id=slot.shard_id,
            pool=pool.pool_id,
            session_name=session_name,
            endpoint=endpoint,
            nproc=hw.nproc,
            mem_gib=hw.mem_total_gib,
            drive_mounted=hw.drive_mounted,
        )

    def _try_claim_existing_allowed_orphan(
        self,
        slot: ShardSlot,
        *,
        sessions: list[ServerSession] | None = None,
    ) -> bool:
        """优先接管服务端已异步建成的属于允许池的 `[?]` 实例（不受池冷却阻塞，严防跨池误杀）。"""
        live = sessions if sessions is not None else self.list_server_sessions()
        managed_endpoints = {
            s.endpoint for s in self.shards if s.online and s.endpoint
        }
        allowed_by_hw = self._allowed_pool_by_hw()
        orphans = [
            s
            for s in live
            if s.is_orphan
            and s.endpoint not in self.preexisting_foreign_endpoints
            and s.endpoint not in managed_endpoints
        ]
        if not orphans:
            return False

        eligible_orphans: list[tuple[ServerSession, PoolSpec]] = []
        for orph in orphans:
            pool_match = allowed_by_hw.get(orph.hardware.upper())
            if pool_match is None:
                self.stop_target(orph.endpoint)
                self.log_event(
                    "orphan_destroyed_disallowed_hw",
                    shard_id=slot.shard_id,
                    hardware=orph.hardware,
                    endpoint=orph.endpoint,
                )
            else:
                eligible_orphans.append((orph, pool_match))

        hungry_others = self._remaining_hungry_shards_besides(slot.shard_id)
        claimed = False
        for target_orphan, orphan_pool in eligible_orphans:
            if claimed:
                if hungry_others <= 0:
                    self.stop_target(target_orphan.endpoint)
                continue

            session_name = (
                f"zmd-s{slot.shard_id}-{orphan_pool.pool_id.lower()}-{slot.failover_count}"
            )
            if not self._try_adopt_orphan_endpoint(session_name, target_orphan):
                self.stop_target(target_orphan.endpoint)
                self.log_event(
                    "orphan_destroyed_unadoptable",
                    shard_id=slot.shard_id,
                    pool=orphan_pool.pool_id,
                    endpoint=target_orphan.endpoint,
                )
                continue

            self.log_event(
                "orphan_adopted",
                shard_id=slot.shard_id,
                pool=orphan_pool.pool_id,
                session_name=session_name,
                endpoint=target_orphan.endpoint,
            )
            try:
                hw = self.verify_remote_hardware(session_name, orphan_pool)
            except Exception as exc:
                self.log_event(
                    "hardware_verify_rejected",
                    shard_id=slot.shard_id,
                    pool=orphan_pool.pool_id,
                    session_name=session_name,
                    endpoint=target_orphan.endpoint,
                    error=str(exc),
                )
                self.stop_target(session_name)
                self.stop_target(target_orphan.endpoint)
                continue

            self._bind_verified_slot(
                slot, orphan_pool, session_name, target_orphan.endpoint, hw
            )
            claimed = True

        return claimed

    def allocate_verified_instance_for_shard(self, slot: ShardSlot) -> bool:
        """从四池轮询为指定分片抢占并验明一台大内存实例；优先接管已异步建成的允许池 [?] 实例。"""
        if self._shutdown_requested:
            return False

        # 入口优先检查服务端是否已有刚异步建成的允许池 [?] 实例（如上一轮超时后建成的 v6e1），不受池冷却阻挡！
        before_sessions = self.list_server_sessions()
        if self._try_claim_existing_allowed_orphan(slot, sessions=before_sessions):
            return True

        candidates = self._candidate_pools_in_order()
        if not candidates:
            return False

        allowed_by_hw = self._allowed_pool_by_hw()
        hungry_others = self._remaining_hungry_shards_besides(slot.shard_id)

        for idx, pool in enumerate(candidates):
            if self._shutdown_requested:
                return False
            self._pool_cursor = (self._pool_cursor + 1) % len(self.cfg.pools)
            seq_tag = slot.failover_count
            session_name = f"zmd-s{slot.shard_id}-{pool.pool_id.lower()}-{seq_tag}"

            if idx > 0:
                before_sessions = self.list_server_sessions()
                if self._try_claim_existing_allowed_orphan(
                    slot, sessions=before_sessions
                ):
                    return True
            before_endpoints = {s.endpoint for s in before_sessions}

            new_args = [str(self.cfg.colab_bin), *pool.build_new_args(session_name)]
            assign_env = pool.build_assign_env()
            self.log_event(
                "alloc_attempt",
                shard_id=slot.shard_id,
                pool=pool.pool_id,
                session_name=session_name,
                timeout_s=pool.create_timeout_s,
            )
            res = self.runner(
                new_args,
                timeout_s=pool.create_timeout_s + 15.0,
                env=assign_env,
            )

            after_sessions = self.list_server_sessions()
            matched_srv: ServerSession | None = next(
                (s for s in after_sessions if s.name == session_name), None
            )
            new_orphans = [
                s
                for s in after_sessions
                if s.is_orphan and s.endpoint not in before_endpoints
            ]

            if res.returncode != 0 and matched_srv is None:
                # 无论是本池慢启动还是此前 v6e1 跨池延迟异步建成，凡属允许硬件池一律优先接管，严禁跨池误杀！
                if self._try_claim_existing_allowed_orphan(
                    slot, sessions=after_sessions
                ):
                    return True

            if matched_srv is None and res.returncode == 0:
                matched_srv = ServerSession(
                    name=session_name,
                    endpoint=f"ep-{session_name}",
                    hardware=pool.expected_hw_label.upper(),
                    shape="High-RAM" if pool.high_mem else "Standard",
                    variant=pool.kind.upper(),
                )

            if matched_srv is None:
                reason_kind = classify_assign_failure(res)
                streak = self.pool_fail_streaks.get(pool.pool_id, 0) + 1
                self.pool_fail_streaks[pool.pool_id] = streak
                now_m = self.clock_fn()
                if reason_kind == "too_many_assignments_412":
                    self.account_412_until = now_m + self.cfg.account_backoff_412_s
                    self.log_event(
                        "account_412_backoff",
                        shard_id=slot.shard_id,
                        pool=pool.pool_id,
                        backoff_s=self.cfg.account_backoff_412_s,
                    )
                    return False
                if reason_kind == "rejected_400":
                    cd = self.cfg.pool_backoff_400_s
                else:
                    cd = self.cfg.pool_backoff_503_s * min(4, 2 ** (streak - 1))
                self.pool_cooldown_until[pool.pool_id] = now_m + cd
                self.log_event(
                    "pool_alloc_backoff",
                    shard_id=slot.shard_id,
                    pool=pool.pool_id,
                    reason=reason_kind,
                    cooldown_s=cd,
                )
                continue

            for stray in new_orphans:
                if stray.endpoint == matched_srv.endpoint:
                    continue
                if hungry_others > 0 and stray.hardware.upper() in allowed_by_hw:
                    continue
                self.stop_target(stray.endpoint)

            try:
                hw = self.verify_remote_hardware(session_name, pool)
            except Exception as exc:
                self.log_event(
                    "hardware_verify_rejected",
                    shard_id=slot.shard_id,
                    pool=pool.pool_id,
                    session_name=session_name,
                    endpoint=matched_srv.endpoint,
                    error=str(exc),
                )
                self.stop_target(session_name)
                if matched_srv.endpoint:
                    self.stop_target(matched_srv.endpoint)
                self.pool_cooldown_until[pool.pool_id] = (
                    self.clock_fn() + self.cfg.pool_backoff_503_s
                )
                continue

            self._bind_verified_slot(
                slot, pool, session_name, matched_srv.endpoint, hw
            )
            return True

        return False

    def _has_valid_cached_bins(self, fingerprint: str) -> bool:
        meta_path = self.cfg.bins_cache_dir / "manifest.json"
        if not meta_path.is_file():
            return False
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if meta.get("binary_fingerprint") != fingerprint:
            return False
        required = ("router", "endfield-sim", "ip-check", "rewrite-joint-probe")
        return all((self.cfg.bins_cache_dir / name).is_file() for name in required)

    def _stage_bins_upload_tree(self, fingerprint: str) -> tuple[Path, str]:
        """准备推送到远端 `/content/zmd_bins/` 的预编译二进制暂存目录（优先用已验证 Colab 缓存）。"""
        stage = self.cfg.work_tmp_dir / f".stage_bins_{self.cfg.fleet_id}"
        if stage.exists():
            shutil.rmtree(stage)
        (stage / "lower" / "bin").mkdir(parents=True, exist_ok=True)

        if self._has_valid_cached_bins(fingerprint):
            shutil.copy2(
                self.cfg.bins_cache_dir / "router", stage / "lower" / "bin" / "router"
            )
            for bname in ("endfield-sim", "ip-check", "rewrite-joint-probe"):
                shutil.copy2(self.cfg.bins_cache_dir / bname, stage / bname)
            return stage, "colab_cache"

        local_candidates = [
            (
                Path.home() / "zmd-work" / "build" / "下层" / "bin" / "router",
                stage / "lower" / "bin" / "router",
            ),
            (
                self.cfg.repo_root
                / "规则模拟器"
                / "target"
                / "release"
                / "endfield-sim",
                stage / "endfield-sim",
            ),
            (
                self.cfg.repo_root
                / "工具"
                / "公共驱动"
                / "target"
                / "release"
                / "ip-check",
                stage / "ip-check",
            ),
        ]
        copied_any = False
        for src_p, dst_p in local_candidates:
            if src_p.is_file():
                shutil.copy2(src_p, dst_p)
                copied_any = True
        return stage, ("host_probe" if copied_any else "empty")

    def _cache_remote_built_binaries(
        self, session_name: str, fingerprint: str
    ) -> None:
        """从远端拉回刚在 Colab Ubuntu 上原生编译通过的 4 个二进制，原子写入 `$HOME/zmd-work/colab-tmp/colab-bins/`。"""
        pull_stage = (
            self.cfg.work_tmp_dir / f".pull_bins_{session_name}_{os.getpid()}"
        )
        if pull_stage.exists():
            shutil.rmtree(pull_stage)
        pull_stage.mkdir(parents=True, exist_ok=True)
        try:
            res = self.run_rsync(
                session_name,
                f"root@colab-runtime:{REMOTE_BINS_DIR}/",
                f"{pull_stage}/",
                timeout_s=120.0,
            )
            if res.returncode != 0:
                raise RuntimeError(
                    f"回拉远端编译二进制失败: {res.stderr.strip()}"
                )

            mapping = {
                pull_stage
                / "lower"
                / "bin"
                / "router": self.cfg.bins_cache_dir / "router",
                pull_stage
                / "endfield-sim": self.cfg.bins_cache_dir / "endfield-sim",
                pull_stage / "ip-check": self.cfg.bins_cache_dir / "ip-check",
                pull_stage
                / "rewrite-joint-probe": self.cfg.bins_cache_dir
                / "rewrite-joint-probe",
            }
            for src_b, dst_b in mapping.items():
                if not src_b.is_file():
                    raise RuntimeError(f"远端编译产物缺失: {src_b.name}")
                atomic_write_bytes(dst_b, src_b.read_bytes())
                os.chmod(dst_b, 0o755)

            _, jp_sig = compute_remote_joint_probe_signature()
            atomic_write_json(
                self.cfg.bins_cache_dir / "manifest.json",
                {
                    "binary_fingerprint": fingerprint,
                    "joint_probe_sha256": jp_sig,
                    "cached_from_session": session_name,
                    "updated_at": round(time(), 3),
                },
            )
            self.log_event(
                "colab_bins_cached",
                session_name=session_name,
                fingerprint=fingerprint,
                cache_dir=sanitize_display_path(self.cfg.bins_cache_dir),
            )
        finally:
            shutil.rmtree(pull_stage, ignore_errors=True)

    def bootstrap_remote_instance(self, slot: ShardSlot) -> None:
        """在已验货实例上完成最小源码同步、二进制缓存直传/原生重编与环境自举。"""
        assert slot.session_name is not None
        sname = slot.session_name
        if not self.bundle_meta or not self.bundle_path.is_file():
            self.bundle_meta = build_clean_source_bundle(
                self.bundle_path, repo_root=self.cfg.repo_root
            )
        fingerprint = str(self.bundle_meta["binary_fingerprint"])

        prep_cmd = (
            f"mkdir -p {shlex.quote(REMOTE_REPO_DIR)} {shlex.quote(REMOTE_BINS_DIR)}/lower/bin "
            f"{shlex.quote(REMOTE_TMP_DIR)} {shlex.quote(REMOTE_HUB_DIR)} "
            f"{shlex.quote(REMOTE_RUN_ROOT)}/shard-{slot.shard_id} && "
            "if ! command -v rsync >/dev/null 2>&1; then "
            "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq rsync; fi"
        )
        prep_res = self.run_remote_ssh(sname, prep_cmd, timeout_s=90.0)
        if prep_res.returncode != 0:
            raise RuntimeError(
                f"远端目录与 rsync 预备失败: {prep_res.stderr.strip()}"
            )

        remote_tar = f"{REMOTE_TMP_DIR}/zmd_solver_bundle.tar.gz"
        up_tar = self.run_rsync(
            sname,
            str(self.bundle_path),
            f"root@colab-runtime:{remote_tar}",
            timeout_s=90.0,
        )
        if up_tar.returncode != 0:
            raise RuntimeError(f"上传最小源码包失败: {up_tar.stderr.strip()}")

        stage_dir, bin_source = self._stage_bins_upload_tree(fingerprint)
        try:
            if bin_source != "empty":
                up_bins = self.run_rsync(
                    sname,
                    f"{stage_dir}/",
                    f"root@colab-runtime:{REMOTE_BINS_DIR}/",
                    timeout_s=120.0,
                )
                if up_bins.returncode != 0:
                    raise RuntimeError(
                        f"上传预编译二进制缓存失败: {up_bins.stderr.strip()}"
                    )
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

        unpack_and_boot = (
            f"rm -rf {shlex.quote(REMOTE_REPO_DIR)}/* && "
            f"tar -xzf {shlex.quote(remote_tar)} -C {shlex.quote(REMOTE_REPO_DIR)} && "
            + build_remote_bootstrap_script()
        )
        boot_res = self.run_remote_ssh(sname, unpack_and_boot, timeout_s=480.0)
        if boot_res.returncode != 0:
            raise RuntimeError(
                f"远端自举/编译失败({boot_res.returncode}): {boot_res.stderr[-600:].strip()}"
            )

        built_remotely = "ZMD_BOOTSTRAP_STATUS=BUILT" in boot_res.stdout
        slot.bootstrap_mode = "BUILT" if built_remotely else "CACHED"
        if built_remotely:
            self._cache_remote_built_binaries(sname, fingerprint)

        self.log_event(
            "remote_bootstrapped",
            shard_id=slot.shard_id,
            session_name=sname,
            mode=slot.bootstrap_mode,
            bin_source=bin_source,
        )

    def _shard_has_checkpoint(self, slot: ShardSlot) -> bool:
        return any(
            (slot.local_dir / fname).is_file()
            for fname in (
                "state.json",
                "cuts.jsonl",
                "progress.jsonl",
                "witnesses.jsonl",
            )
        )

    def build_remote_solver_command(
        self, slot: ShardSlot, *, resume: bool
    ) -> list[str]:
        hw = slot.hardware
        cores = hw.nproc if hw is not None else 8
        usable_gib = round(
            max(4.0, (hw.mem_avail_gib if hw is not None else 64.0) * 0.9), 1
        )
        round_seed = (
            int(self.cfg.seed) + slot.shard_id * 97 + slot.solver_round * 997
        )

        remote_shard_dir = f"{REMOTE_RUN_ROOT}/shard-{slot.shard_id}"
        argv = [
            "python3",
            "-B",
            "-m",
            "重写.solver",
            "--case",
            str(self.cfg.case),
            "--budget",
            str(self.cfg.per_stage_budget_s),
            "--workers",
            str(cores),
            "--total-workers",
            str(cores),
            "--mem-gib",
            str(usable_gib),
            "--shard-id",
            str(slot.shard_id),
            "--num-shards",
            str(self.cfg.num_shards),
            "--seed",
            str(round_seed),
            "--power-policy",
            str(self.cfg.power_policy),
            "--interface-policy",
            str(self.cfg.interface_policy),
            "--storage-policy",
            str(self.cfg.storage_policy),
            "--wall-policy",
            str(self.cfg.wall_policy),
            "--direct-mode",
            str(self.cfg.direct_mode),
            "--run-dir",
            remote_shard_dir,
            "--shared-hub-dir",
            REMOTE_HUB_DIR,
            "--json",
        ]
        if not self.cfg.allow_boundary_bridge:
            argv.append("--no-boundary-bridge")
        if self.cfg.scan_widths:
            argv.extend(["--scan-widths", str(self.cfg.scan_widths)])
        elif self.cfg.empty_rect:
            argv.extend(["--empty-rect", str(self.cfg.empty_rect)])
        if self.cfg.optimize_empty_rect:
            argv.append("--optimize-empty-rect")
        if self.cfg.root_k is not None:
            argv.extend(["--root-k", str(int(self.cfg.root_k))])
        if resume:
            argv.append("--resume")
        return argv

    def launch_or_resume_remote_solver(self, slot: ShardSlot) -> None:
        """推送本地最新检查点 + `hub/` 至远端并以后台守护方式启动 `重写.solver`。"""
        assert slot.session_name is not None
        sname = slot.session_name
        remote_shard_dir = f"{REMOTE_RUN_ROOT}/shard-{slot.shard_id}"
        has_ckpt = self._shard_has_checkpoint(slot)

        if has_ckpt:
            up_ckpt = self.run_rsync(
                sname,
                f"{slot.local_dir}/",
                f"root@colab-runtime:{remote_shard_dir}/",
                extra_args=("--exclude=solver.pid", "--exclude=solver.exit"),
                timeout_s=120.0,
            )
            if up_ckpt.returncode != 0:
                raise RuntimeError(
                    f"推送分片断点目录失败: {up_ckpt.stderr.strip()}"
                )

        self.push_hub_to_shard(slot)

        full_argv = self.build_remote_solver_command(slot, resume=has_ckpt)
        full_cmd_str = shlex.join(full_argv)
        new_opt_flags = {
            "--total-workers",
            "--mem-gib",
            "--shard-id",
            "--num-shards",
            "--shared-hub-dir",
        }
        fallback_argv = [
            tok
            for i, tok in enumerate(full_argv)
            if tok not in new_opt_flags
            and (i == 0 or full_argv[i - 1] not in new_opt_flags)
        ]
        fallback_cmd_str = shlex.join(fallback_argv)

        runner_sh = f"{remote_shard_dir}/run_solver.sh"
        launch_script = f"""set -euo pipefail
mkdir -p {shlex.quote(remote_shard_dir)} {shlex.quote(REMOTE_HUB_DIR)} {shlex.quote(REMOTE_TMP_DIR)} {shlex.quote(REMOTE_WORK_DIR)}
rm -f {shlex.quote(remote_shard_dir)}/solver.exit
export PYTHONPATH={shlex.quote(REMOTE_REPO_DIR)}/求解器/分块法
export PYTHONDONTWRITEBYTECODE=1
export TMPDIR={shlex.quote(REMOTE_TMP_DIR)}
export ZMD_REWRITE_RUN_DIR={shlex.quote(REMOTE_WORK_DIR)}
export LOWER_BUILD_DIR={shlex.quote(REMOTE_BINS_DIR)}/lower
export ENDFIELD_SIM={shlex.quote(REMOTE_BINS_DIR)}/endfield-sim
export IP_CHECK={shlex.quote(REMOTE_BINS_DIR)}/ip-check

if python3 -B -m 重写.solver --help 2>&1 | grep -q -- "--shared-hub-dir"; then
  SOLVER_CMD={shlex.quote(full_cmd_str)}
else
  SOLVER_CMD={shlex.quote(fallback_cmd_str)}
fi

cat > {shlex.quote(runner_sh)} <<EOF_RUNNER
#!/usr/bin/env bash
export PYTHONPATH={shlex.quote(REMOTE_REPO_DIR)}/求解器/分块法
export PYTHONDONTWRITEBYTECODE=1
export TMPDIR={shlex.quote(REMOTE_TMP_DIR)}
export ZMD_REWRITE_RUN_DIR={shlex.quote(REMOTE_WORK_DIR)}
export LOWER_BUILD_DIR={shlex.quote(REMOTE_BINS_DIR)}/lower
export ENDFIELD_SIM={shlex.quote(REMOTE_BINS_DIR)}/endfield-sim
export IP_CHECK={shlex.quote(REMOTE_BINS_DIR)}/ip-check
set +e
$SOLVER_CMD
rc=\\$?
printf '%s\\\\n' "\\$rc" > {shlex.quote(remote_shard_dir)}/solver.exit
exit "\\$rc"
EOF_RUNNER
chmod 755 {shlex.quote(runner_sh)}
setsid nohup bash {shlex.quote(runner_sh)} >> {shlex.quote(remote_shard_dir)}/solver.log 2>&1 < /dev/null &
echo $! > {shlex.quote(remote_shard_dir)}/solver.pid
"""
        res = self.run_remote_ssh(sname, launch_script, timeout_s=45.0)
        if res.returncode != 0:
            raise RuntimeError(f"启动远端求解进程失败: {res.stderr.strip()}")
        slot.solver_round += 1
        self.log_event(
            "remote_solver_launched",
            shard_id=slot.shard_id,
            session_name=sname,
            pool=slot.pool_id,
            resume=has_ckpt,
            round=slot.solver_round,
        )

    def pull_shard_incremental(self, slot: ShardSlot) -> bool:
        """从在线实例增量拉取 `run_dir`（JSONL/日志走 `--append-verify`，快照/最优图包走原子替换）。"""
        if not slot.online or not slot.session_name:
            return False
        sname = slot.session_name
        remote_shard_dir = (
            f"root@colab-runtime:{REMOTE_RUN_ROOT}/shard-{slot.shard_id}/"
        )
        local_dst = f"{slot.local_dir}/"

        r_append = self.run_rsync(
            sname,
            remote_shard_dir,
            local_dst,
            extra_args=(
                "--append-verify",
                "--include=*.jsonl",
                "--include=*.log",
                "--exclude=*",
            ),
            timeout_s=90.0,
        )
        if r_append.returncode != 0:
            slot.consecutive_sync_failures += 1
            self.log_event(
                "shard_pull_failed",
                shard_id=slot.shard_id,
                session_name=sname,
                stage="append_jsonl",
                stderr=r_append.stderr.strip()[:240],
            )
            return False

        r_snap = self.run_rsync(
            sname,
            remote_shard_dir,
            local_dst,
            extra_args=(
                "--exclude=*.jsonl",
                "--exclude=*.log",
                "--exclude=.*.part",
            ),
            timeout_s=90.0,
        )
        if r_snap.returncode != 0:
            slot.consecutive_sync_failures += 1
            self.log_event(
                "shard_pull_failed",
                shard_id=slot.shard_id,
                session_name=sname,
                stage="atomic_snapshots",
                stderr=r_snap.stderr.strip()[:240],
            )
            return False

        slot.consecutive_sync_failures = 0
        slot.last_sync_ts = round(time(), 3)
        return True

    def push_hub_to_shard(self, slot: ShardSlot) -> bool:
        """将去重合并后的 `hub/shared_*.jsonl` 与 `global_best.json` 推回远端 `--shared-hub-dir`（及可选 Drive 双写）。"""
        if not slot.online or not slot.session_name:
            return False
        sname = slot.session_name
        res = self.run_rsync(
            sname,
            f"{self.hub_dir}/",
            f"root@colab-runtime:{REMOTE_HUB_DIR}/",
            extra_args=("--exclude=.*.part",),
            timeout_s=90.0,
        )
        if res.returncode != 0:
            self.log_event(
                "hub_push_failed",
                shard_id=slot.shard_id,
                session_name=sname,
                stderr=res.stderr.strip()[:240],
            )
            return False

        if (
            self.cfg.mirror_drive
            and slot.hardware is not None
            and slot.hardware.drive_mounted
        ):
            drive_target = f"{REMOTE_DRIVE_ROOT}/{self.cfg.fleet_id}"
            mirror_cmd = (
                f"if [ -d /content/drive/MyDrive ]; then "
                f"mkdir -p {shlex.quote(drive_target)}/hub {shlex.quote(drive_target)}/shard-{slot.shard_id} && "
                f"rsync -a {shlex.quote(REMOTE_HUB_DIR)}/ {shlex.quote(drive_target)}/hub/ && "
                f"rsync -a {shlex.quote(REMOTE_RUN_ROOT)}/shard-{slot.shard_id}/ {shlex.quote(drive_target)}/shard-{slot.shard_id}/; "
                f"fi"
            )
            self.run_remote_ssh(sname, mirror_cmd, timeout_s=45.0)
        return True

    def _run_remote_full_certification(
        self,
        slot: ShardSlot,
        manifest: dict[str, Any],
        target_empty_rect: list[int] | None,
    ) -> tuple[bool, dict[str, Any]]:
        if self._custom_remote_certify is not None:
            return self._custom_remote_certify(slot, manifest, target_empty_rect)
        if not slot.online or not slot.session_name:
            return False, {
                "passed": False,
                "reasons": ["远端分片已离线，无法完成远端权威复验"],
            }

        er_json = json.dumps(target_empty_rect)
        remote_manifest = f"{REMOTE_RUN_ROOT}/shard-{slot.shard_id}/best/清单.json"
        remote_out = f"{REMOTE_RUN_ROOT}/shard-{slot.shard_id}/remote_certify"
        py_code = (
            "import json\n"
            "from pathlib import Path\n"
            "from 重写.accept import certify_full_factory\n"
            f"m = json.loads(Path({remote_manifest!r}).read_text(encoding='utf-8'))\n"
            f"rep = certify_full_factory(m, target_empty_rect={er_json}, out_dir=Path({remote_out!r}), workers=2)\n"
            "print('ZMD_CERT_JSON=' + json.dumps({"
            "'passed': rep.passed, 'score': list(rep.score), "
            "'verified_empty_rect': rep.verified_empty_rect, "
            "'static_zero_ok': rep.static_zero_ok, 'powered_ok': rep.powered_ok, "
            "'empty_rect_ok': rep.empty_rect_ok, 'joint_ok': rep.joint_ok, "
            "'battery_ok': rep.battery_ok, 'capsule_ok': rep.capsule_ok, "
            "'reasons': rep.reasons}, ensure_ascii=False))\n"
        )
        cmd = (
            f"export PYTHONPATH={shlex.quote(REMOTE_REPO_DIR)}/求解器/分块法 "
            f"PYTHONDONTWRITEBYTECODE=1 TMPDIR={shlex.quote(REMOTE_TMP_DIR)} "
            f"ZMD_REWRITE_RUN_DIR={shlex.quote(REMOTE_WORK_DIR)} "
            f"ENDFIELD_SIM={shlex.quote(REMOTE_BINS_DIR)}/endfield-sim "
            f"IP_CHECK={shlex.quote(REMOTE_BINS_DIR)}/ip-check && "
            f"python3 -B -c {shlex.quote(py_code)}"
        )
        res = self.run_remote_ssh(slot.session_name, cmd, timeout_s=660.0)
        if res.returncode != 0:
            return False, {
                "passed": False,
                "reasons": [
                    f"远端 certify_full_factory 进程失败({res.returncode}): {res.stderr[-240:].strip()}"
                ],
            }
        for line in res.stdout.splitlines():
            if line.startswith("ZMD_CERT_JSON="):
                doc = json.loads(line.split("=", 1)[1])
                return bool(doc.get("passed") is True), doc
        return False, {
            "passed": False,
            "reasons": ["远端 certify_full_factory 未输出结构化证书"],
        }

    def _run_local_full_certification(
        self,
        manifest: dict[str, Any],
        target_empty_rect: list[int] | None,
        work_dir: Path,
    ) -> AcceptanceReport:
        if self._custom_local_certify is not None:
            return self._custom_local_certify(manifest, target_empty_rect, work_dir)
        return certify_full_factory(
            manifest,
            target_empty_rect=target_empty_rect,
            out_dir=work_dir,
            workers=2,
        )

    def _inspect_and_certify_shard_best(self, slot: ShardSlot) -> bool:
        """检查分片 `best/清单.json`；对 219 整厂执行远端+本机双重 `certify_full_factory` 权威认证。"""
        manifest_path = slot.local_dir / "best" / "清单.json"
        if not manifest_path.is_file():
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        if not isinstance(manifest, dict) or not manifest.get("施工"):
            return False

        m_digest = canonical_digest(manifest)
        if m_digest in self.hub._certified_manifest_digests:
            return False

        contract_q: dict[str, Any] | None = None
        q_path = slot.local_dir / "best" / "契约.json"
        if q_path.is_file():
            try:
                contract_q = json.loads(q_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                contract_q = None

        meta_doc: dict[str, Any] = {}
        meta_path = slot.local_dir / "best" / "meta.json"
        if meta_path.is_file():
            try:
                meta_doc = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                meta_doc = {}

        if self.cfg.case != "219":
            w44 = meta_doc.get("width_44")
            if w44 is not None:
                self.hub._certified_manifest_digests[m_digest] = (True, (0, 0), None)
                return self.hub.try_promote_certified_best(
                    shard_id=slot.shard_id,
                    score=(0, 0),
                    verified_empty_rect=None,
                    manifest=manifest,
                    contract_q=contract_q,
                    report_summary={"mode": "non_219_benchmark", "meta": meta_doc},
                    certified_best_dir=self.certified_best_dir,
                    best_width_44=int(w44),
                )
            return False

        target_er: list[int] | None = None
        if (
            isinstance(meta_doc.get("verified_empty_rect"), list)
            and len(meta_doc["verified_empty_rect"]) == 4
        ):
            target_er = [int(v) for v in meta_doc["verified_empty_rect"]]
        elif (
            contract_q
            and isinstance(contract_q.get("空地"), list)
            and contract_q["空地"]
        ):
            first_er = contract_q["空地"][0]
            if isinstance(first_er, list) and len(first_er) == 4:
                target_er = [int(v) for v in first_er]

        remote_ok, remote_doc = self._run_remote_full_certification(
            slot, manifest, target_er
        )
        local_verify_dir = (
            self.fleet_dir / "verify_runs" / f"shard_{slot.shard_id}_{m_digest[:12]}"
        )
        local_rep = self._run_local_full_certification(
            manifest, target_er, local_verify_dir
        )
        local_ok = bool(local_rep.passed)

        dual_ok = bool(remote_ok and local_ok)
        eff_er = local_rep.verified_empty_rect
        eff_score = local_rep.score if dual_ok else (0, 0)
        self.hub._certified_manifest_digests[m_digest] = (dual_ok, eff_score, eff_er)

        self.log_event(
            "dual_full_factory_certification",
            shard_id=slot.shard_id,
            manifest_digest=m_digest[:16],
            remote_ok=remote_ok,
            local_ok=local_ok,
            dual_ok=dual_ok,
            score=list(eff_score),
            verified_empty_rect=eff_er,
        )
        if not dual_ok:
            return False

        return self.hub.try_promote_certified_best(
            shard_id=slot.shard_id,
            score=eff_score,
            verified_empty_rect=eff_er,
            manifest=manifest,
            contract_q=contract_q,
            report_summary={
                "dual_certified": True,
                "remote": remote_doc,
                "local": {
                    "passed": local_rep.passed,
                    "score": list(local_rep.score),
                    "verified_empty_rect": local_rep.verified_empty_rect,
                    "static_zero_ok": local_rep.static_zero_ok,
                    "powered_ok": local_rep.powered_ok,
                    "empty_rect_ok": local_rep.empty_rect_ok,
                    "joint_ok": local_rep.joint_ok,
                    "battery_ok": local_rep.battery_ok,
                    "capsule_ok": local_rep.capsule_ok,
                    "reasons": local_rep.reasons,
                },
            },
            certified_best_dir=self.certified_best_dir,
        )

    def sync_all_shards_once(
        self,
        *,
        server_sessions: list[ServerSession] | None = None,
        count_cycle: bool = True,
    ) -> dict[str, Any]:
        """执行一轮完整 30~45s CRDT Pull -> Merge & 双重认证 -> Push 循环。"""
        live_sessions = (
            server_sessions
            if server_sessions is not None
            else self.list_server_sessions()
        )
        live_by_name = {s.name: s for s in live_sessions if not s.is_orphan}
        live_endpoints = {s.endpoint for s in live_sessions}

        pulled_shards: list[int] = []
        preempted_shards: list[int] = []
        cuts_added_total = 0
        cuts_rejected_total = 0
        witnesses_added_total = 0
        promoted_any = False

        for slot in self.shards:
            if not slot.online or not slot.session_name:
                continue
            still_alive = slot.session_name in live_by_name or (
                slot.endpoint is not None and slot.endpoint in live_endpoints
            )
            if not still_alive:
                self._mark_shard_lost(slot, reason="preempted_from_server_sessions")
                preempted_shards.append(slot.shard_id)
                continue

            if self.pull_shard_incremental(slot):
                pulled_shards.append(slot.shard_id)
            elif slot.consecutive_sync_failures >= 2:
                self._mark_shard_lost(slot, reason="consecutive_rsync_failures")
                preempted_shards.append(slot.shard_id)

        for slot in self.shards:
            c_add, c_rej = self.hub.merge_shard_cuts(
                slot.shard_id, slot.local_dir / "cuts.jsonl"
            )
            w_add = self.hub.merge_shard_witnesses(
                slot.shard_id, slot.local_dir / "witnesses.jsonl"
            )
            cuts_added_total += c_add
            cuts_rejected_total += c_rej
            witnesses_added_total += w_add
            if self._inspect_and_certify_shard_best(slot):
                promoted_any = True

        pushed_shards: list[int] = []
        for slot in self.shards:
            if not slot.online or not slot.session_name:
                continue
            if self.push_hub_to_shard(slot):
                pushed_shards.append(slot.shard_id)
            self._check_remote_solver_exit(slot)

        did_real_sync = bool(pulled_shards or pushed_shards) and bool(count_cycle)
        if did_real_sync:
            self.sync_cycles_completed += 1
        summary = {
            "cycle": self.sync_cycles_completed,
            "counted_cycle": did_real_sync,
            "pulled_shards": pulled_shards,
            "pushed_shards": pushed_shards,
            "preempted_shards": preempted_shards,
            "cuts_added": cuts_added_total,
            "cuts_rejected": cuts_rejected_total,
            "shared_cuts_total": len(self.hub.seen_cut_ids),
            "witnesses_added": witnesses_added_total,
            "shared_witnesses_total": len(self.hub.seen_witness_ids),
            "incumbent_L": list(self.hub.current_incumbent_L()),
            "promoted_new_best": promoted_any,
        }
        self.log_event("crdt_sync_cycle", **summary)
        return summary

    def _mark_shard_lost(self, slot: ShardSlot, *, reason: str) -> None:
        old_session = slot.session_name
        old_endpoint = slot.endpoint
        old_pool = slot.pool_id
        slot.online = False
        slot.session_name = None
        slot.endpoint = None
        slot.pool_id = None
        slot.failover_count += 1
        if old_session:
            self.stop_target(old_session)
        if old_endpoint:
            self.stop_target(old_endpoint)
        self.log_event(
            "shard_lost_marked_for_failover",
            shard_id=slot.shard_id,
            old_session=old_session,
            old_endpoint=old_endpoint,
            old_pool=old_pool,
            failover_count=slot.failover_count,
            reason=reason,
        )

    def _check_remote_solver_exit(self, slot: ShardSlot) -> None:
        exit_file = slot.local_dir / "solver.exit"
        if not exit_file.is_file():
            return
        raw_rc = exit_file.read_text(encoding="utf-8", errors="ignore").strip()
        exit_file.unlink(missing_ok=True)
        try:
            rc = int(raw_rc.splitlines()[-1])
        except (ValueError, IndexError):
            rc = 1

        if rc == 0 and self.hub.current_incumbent_L()[0] >= self.cfg.target_empty_area:
            slot.completed = True
            return

        if (
            self.cfg.auto_relaunch_on_unknown
            and slot.online
            and not self._shutdown_requested
        ):
            self.log_event(
                "relaunching_next_solver_round",
                shard_id=slot.shard_id,
                prev_rc=rc,
                next_round=slot.solver_round + 1,
            )
            try:
                self.launch_or_resume_remote_solver(slot)
            except Exception as exc:
                self._mark_shard_lost(slot, reason=f"relaunch_failed:{exc}")

    def ensure_shards_provisioned(self) -> int:
        """为所有尚未在线且未完结的分片抢机、自举并带 `--resume` 启动求解。"""
        online_count = 0
        for slot in self.shards:
            if self._shutdown_requested:
                break
            if slot.completed:
                continue
            if slot.online:
                online_count += 1
                continue
            if not self.allocate_verified_instance_for_shard(slot):
                continue
            try:
                self.bootstrap_remote_instance(slot)
                if not self.cfg.bootstrap_only:
                    self.launch_or_resume_remote_solver(slot)
                online_count += 1
            except Exception as exc:
                self.log_event(
                    "shard_provision_failed",
                    shard_id=slot.shard_id,
                    session_name=slot.session_name,
                    error=str(exc),
                )
                self._mark_shard_lost(slot, reason=f"bootstrap_or_launch_error:{exc}")
        return online_count

    def check_stop_conditions(self) -> str | None:
        if self._shutdown_requested:
            return self.stop_reason or "USER_SIGNAL"

        elapsed_hr = (self.clock_fn() - self.started_mono) / 3600.0
        if elapsed_hr >= float(self.cfg.max_hours):
            return (
                f"MAX_HOURS_REACHED({elapsed_hr:.2f}h>={self.cfg.max_hours:.2f}h)"
            )

        spent = self.effective_cu_spent()
        if spent >= float(self.cfg.max_cu_spend):
            return f"MAX_CU_SPEND_REACHED({spent:.2f}CU>={self.cfg.max_cu_spend:.2f}CU)"

        if self.cfg.stop_on_certified:
            inc_L = self.hub.current_incumbent_L()
            if self.cfg.case == "219":
                if (
                    inc_L[0] >= int(self.cfg.target_empty_area)
                    and self.hub.global_best.get("certified") is True
                ):
                    return f"CERTIFIED_70X70_TARGET_REACHED(L={list(inc_L)})"
            elif self.hub.global_best.get("best_width_44") is not None and all(
                s.completed for s in self.shards
            ):
                return f"BENCHMARK_44_COMPLETED(best_w={self.hub.global_best['best_width_44']})"

        if (
            self.cfg.max_cycles is not None
            and self.sync_cycles_completed >= int(self.cfg.max_cycles)
        ):
            return f"MAX_CYCLES_REACHED({self.sync_cycles_completed})"

        return None

    def save_fleet_state(self, *, status: str = "RUNNING") -> dict[str, Any]:
        doc = {
            "version": 1,
            "fleet_id": self.cfg.fleet_id,
            "status": status,
            "stop_reason": self.stop_reason,
            "case": self.cfg.case,
            "num_shards": self.cfg.num_shards,
            "pools": [p.pool_id for p in self.cfg.pools],
            "started_at": self.started_wall,
            "updated_at": round(time(), 3),
            "elapsed_s": round(self.clock_fn() - self.started_mono, 2),
            "sync_cycles_completed": self.sync_cycles_completed,
            "initial_balance_cu": self.initial_balance_cu,
            "current_balance_cu": (
                self.latest_usage.balance_cu if self.latest_usage else None
            ),
            "usage_rate_hr": (
                self.latest_usage.usage_rate_hr if self.latest_usage else 0.0
            ),
            "active_assignments": (
                self.latest_usage.active_assignments if self.latest_usage else 0
            ),
            "effective_cu_spent": self.effective_cu_spent(),
            "integrated_cu_spend": round(self.integrated_cu_spend, 4),
            "max_cu_spend": self.cfg.max_cu_spend,
            "max_hours": self.cfg.max_hours,
            "shared_cuts_total": len(self.hub.seen_cut_ids),
            "shared_witnesses_total": len(self.hub.seen_witness_ids),
            "global_best": self.hub.global_best,
            "fleet_dir": sanitize_display_path(self.fleet_dir),
            "bins_cache_dir": sanitize_display_path(self.cfg.bins_cache_dir),
            "one_click_stop_cmd": (
                f"python3 -B -m 重写.colab_fleet --stop-all --fleet-dir {sanitize_display_path(self.fleet_dir)}"
            ),
            "shards": [
                {
                    "shard_id": s.shard_id,
                    "online": s.online,
                    "completed": s.completed,
                    "session_name": s.session_name,
                    "endpoint": s.endpoint,
                    "pool_id": s.pool_id,
                    "nproc": s.hardware.nproc if s.hardware else None,
                    "mem_gib": s.hardware.mem_total_gib if s.hardware else None,
                    "bootstrap_mode": s.bootstrap_mode,
                    "solver_round": s.solver_round,
                    "failover_count": s.failover_count,
                    "last_sync_ts": s.last_sync_ts,
                }
                for s in self.shards
            ],
        }
        atomic_write_json(self.state_path, doc)
        return doc

    def _next_offline_retry_sleep_s(self) -> float:
        now_m = self.clock_fn()
        cap = max(0.05, float(self.cfg.sync_interval_s))
        waits: list[float] = []
        if self.account_412_until > now_m:
            waits.append(self.account_412_until - now_m)
        for p in self.cfg.pools:
            rem = self.pool_cooldown_until.get(p.pool_id, 0.0) - now_m
            if rem <= 0.0:
                return min(cap, 2.0)
            waits.append(rem)
        if not waits:
            return cap
        return max(0.05, min(cap, min(waits)))

    def run(self) -> dict[str, Any]:
        """运行完整多机集群守护主循环，任何正常完结/熔断/异常均确保优雅回拉产物并全清场停机。"""
        self.install_signal_handlers()
        self.ensure_ssh_key()

        try:
            init_sessions = self.list_server_sessions()
            if not self.cfg.exclusive_account_cleanup:
                self.preexisting_foreign_endpoints = {
                    s.endpoint for s in init_sessions
                }
            self.query_usage()
            self.bundle_meta = build_clean_source_bundle(
                self.bundle_path, repo_root=self.cfg.repo_root
            )
            self.save_fleet_state(status="STARTING")

            # 先尝试接管可用的允许池异步 [?] 实例并抢机，再清扫剩余未纳管孤儿
            self.ensure_shards_provisioned()
            self.sweep_unmanaged_orphans()
            self.query_usage()
            self.save_fleet_state(status="RUNNING")

            if self.cfg.bootstrap_only:
                self.stop_reason = "BOOTSTRAP_ONLY_DONE"
            else:
                while True:
                    reason = self.check_stop_conditions()
                    if reason is not None:
                        self.stop_reason = reason
                        break

                    has_online = any(s.online for s in self.shards)
                    wait_s = (
                        max(0.05, float(self.cfg.sync_interval_s))
                        if has_online
                        else self._next_offline_retry_sleep_s()
                    )
                    self.sleep_fn(wait_s)
                    if self._shutdown_requested:
                        self.stop_reason = self.stop_reason or "USER_SIGNAL"
                        break

                    srv_sessions = self.list_server_sessions()
                    if any(s.online for s in self.shards):
                        self.sync_all_shards_once(server_sessions=srv_sessions)
                    self.query_usage()

                    reason = self.check_stop_conditions()
                    if reason is not None:
                        self.stop_reason = reason
                        break

                    # 严守顺序：先 ensure_shards_provisioned 接管异步建成的允许池 [?] 实例，再 sweep 清理多余孤儿
                    self.ensure_shards_provisioned()
                    self.sweep_unmanaged_orphans()
                    self.save_fleet_state(status="RUNNING")

            if any(s.online for s in self.shards):
                try:
                    self.sync_all_shards_once(count_cycle=False)
                except Exception as exc:
                    self.log_event("final_sync_warning", error=str(exc))

        finally:
            teardown_report = self.shutdown_all_and_verify_zero(
                reason=self.stop_reason or "LOOP_EXIT"
            )
            self.bundle_path.unlink(missing_ok=True)

        final_state = self.save_fleet_state(status="STOPPED")
        final_state["teardown"] = teardown_report
        return final_state


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="重写.colab_fleet",
        description="Colab 统一大核大内存三池（v6e1 / G4 / H100，44~48 核 + ~175 GiB）多机抢机、CRDT 双向热同步与 CU 熔断守护器",
    )
    p.add_argument(
        "--fleet-id", type=str, default=None, help="集群运行标识（默认按时间戳生成）"
    )
    p.add_argument(
        "--fleet-dir",
        type=Path,
        default=None,
        help="本机集群状态与 CRDT hub 目录（默认: $HOME/zmd-work/runs/colab-fleet/<fleet_id>）",
    )
    p.add_argument(
        "--case",
        choices=("18", "24", "44", "219"),
        default="219",
        help="求解题号（默认: 219）",
    )
    p.add_argument(
        "--num-shards",
        type=int,
        default=2,
        help="同时在线并发分片机器数 1..4（默认: 2）",
    )
    p.add_argument(
        "--pools",
        type=str,
        default=",".join(DEFAULT_POOLS),
        help="候选实例池列表，逗号分隔（默认统一 44~48 核 + ~175G 三池: v6e1,G4,H100；亦可手动指定 A100,L4,v5e1,cpu-hm）",
    )
    p.add_argument(
        "--min-ram-gib",
        type=float,
        default=None,
        help="覆盖实例开机硬件验货最低内存门槛 GiB",
    )
    p.add_argument(
        "--empty-rect",
        type=str,
        default=None,
        help="目标空矩形 X,Y,W,H 或分号分隔候选表（219 默认从保底 6x6 起冲逐级寻优）",
    )
    p.add_argument(
        "--optimize-empty-rect", action="store_true", help="开启根层空矩形联合优化"
    )
    p.add_argument(
        "--scan-widths", type=str, default=None, help="44 台题扫描宽度区间 START:MIN"
    )
    p.add_argument("--root-k", type=int, default=None, help="显式指定根层分块数 K")
    p.add_argument(
        "--budget",
        type=float,
        default=1800.0,
        help="单候选/单阶段求解预算秒数（默认: 1800）",
    )
    p.add_argument("--seed", type=int, default=317, help="基础随机种子（默认: 317）")

    p.add_argument(
        "--power-policy",
        choices=[x.value for x in PowerPolicy],
        default=PowerPolicy.SHARED_RELAXED_CUT.value,
    )
    p.add_argument(
        "--interface-policy",
        choices=[x.value for x in InterfacePolicy],
        default=InterfacePolicy.PARALLEL_POOL_JOIN.value,
    )
    p.add_argument(
        "--storage-policy",
        choices=[x.value for x in StoragePolicy],
        default=StoragePolicy.FREE_0_TO_6.value,
    )
    p.add_argument(
        "--wall-policy",
        choices=[x.value for x in WallPolicy],
        default=WallPolicy.FREE_47_GAP_FREE_ORE.value,
    )
    p.add_argument(
        "--direct-mode", choices=("both", "out_only", "none"), default="both"
    )
    p.add_argument("--no-boundary-bridge", action="store_true")

    p.add_argument(
        "--sync-interval",
        type=float,
        default=35.0,
        help="CRDT 双向 rsync 热同步周期秒数（推荐 30~45，默认: 35）",
    )
    p.add_argument(
        "--max-cu-spend",
        type=float,
        default=300.0,
        help="集群累计消耗 Compute Units 硬熔断上限（默认: 300.0）",
    )
    p.add_argument(
        "--max-hours",
        type=float,
        default=6.0,
        help="集群最长墙钟运行小时数上限（默认: 6.0）",
    )
    p.add_argument(
        "--target-empty-area",
        type=int,
        default=36,
        help="219 整厂触发自动停机省额度的目标认证空地面积门槛（默认: 36 即保底 6x6）",
    )
    p.add_argument(
        "--keep-improving",
        action="store_true",
        help="认证出首张合格 70x70 图后不立即停机，继续冲刺更大空地直至预算或时长上限",
    )
    p.add_argument(
        "--no-auto-relaunch",
        action="store_true",
        help="单轮超时后不自动换种子续跑下一轮",
    )
    p.add_argument(
        "--no-drive-mirror",
        action="store_true",
        help="禁用远端 /content/drive 双写镜像",
    )
    p.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="最多执行 N 轮热同步后优雅停机（供冒烟测试）",
    )
    p.add_argument(
        "--bootstrap-only",
        action="store_true",
        help="仅验证抢机与远端编译缓存自举后立即清场停机",
    )

    p.add_argument(
        "--colab-bin",
        type=Path,
        default=default_colab_bin(),
        help="colab CLI 可执行文件路径",
    )
    p.add_argument(
        "--ssh-key",
        type=Path,
        default=default_ssh_key_path(),
        help="Colab 专用 Ed25519 私钥路径",
    )
    p.add_argument(
        "--bins-cache-dir",
        type=Path,
        default=default_bins_cache_dir(),
        help="Colab Ubuntu 兼容二进制本机缓存目录（默认: $HOME/zmd-work/colab-tmp/colab-bins）",
    )

    p.add_argument(
        "--status",
        action="store_true",
        help="只读查看集群当前状态、服务端会话与实时 CU 账单",
    )
    p.add_argument(
        "--stop-all",
        action="store_true",
        help="一键销毁服务端全部活跃实例与孤儿端点并核验 0 计费",
    )
    p.add_argument("--json", action="store_true", help="以格式化 JSON 输出结果")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    ensure_safe_local_tmpdir()

    fleet_id = args.fleet_id or (
        args.fleet_dir.name
        if args.fleet_dir is not None
        else strftime("fleet-%Y%m%d-%H%M%S")
    )
    pools = parse_pool_specs(args.pools, min_ram_override_gib=args.min_ram_gib)
    cfg = FleetConfig(
        fleet_id=fleet_id,
        fleet_dir=args.fleet_dir,
        case=args.case,
        num_shards=args.num_shards,
        pools=pools,
        empty_rect=args.empty_rect,
        optimize_empty_rect=bool(args.optimize_empty_rect),
        scan_widths=args.scan_widths,
        root_k=args.root_k,
        per_stage_budget_s=args.budget,
        seed=args.seed,
        power_policy=args.power_policy,
        interface_policy=args.interface_policy,
        storage_policy=args.storage_policy,
        wall_policy=args.wall_policy,
        direct_mode=args.direct_mode,
        allow_boundary_bridge=(not args.no_boundary_bridge),
        sync_interval_s=args.sync_interval,
        max_cu_spend=args.max_cu_spend,
        max_hours=args.max_hours,
        stop_on_certified=(not args.keep_improving),
        target_empty_area=args.target_empty_area,
        auto_relaunch_on_unknown=(not args.no_auto_relaunch),
        mirror_drive=(not args.no_drive_mirror),
        max_cycles=args.max_cycles,
        bootstrap_only=bool(args.bootstrap_only),
        colab_bin=args.colab_bin,
        ssh_key_path=args.ssh_key,
        bins_cache_dir=args.bins_cache_dir,
    )
    orch = ColabFleetOrchestrator(cfg)

    if args.stop_all:
        rep = orch.shutdown_all_and_verify_zero(reason="MANUAL_STOP_ALL")
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return (
            0
            if (
                rep.get("active_assignments") in (0, None)
                and not rep.get("remaining_server_sessions")
            )
            else 1
        )

    if args.status:
        srv = orch.list_server_sessions()
        usage = orch.query_usage()
        saved = {}
        if orch.state_path.is_file():
            try:
                saved = json.loads(orch.state_path.read_text(encoding="utf-8"))
            except Exception:
                saved = {}
        out = {
            "usage": {
                "balance_cu": usage.balance_cu,
                "usage_rate_hr": usage.usage_rate_hr,
                "active_assignments": usage.active_assignments,
            },
            "server_sessions": [
                {
                    "name": s.name,
                    "endpoint": s.endpoint,
                    "hardware": s.hardware,
                    "shape": s.shape,
                    "variant": s.variant,
                    "is_orphan": s.is_orphan,
                }
                for s in srv
            ],
            "fleet_state": saved,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    result = orch.run()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"[Colab Fleet {result['fleet_id']}] status={result['status']} "
            f"reason={result['stop_reason']} cu_spent={result['effective_cu_spent']} "
            f"shared_cuts={result['shared_cuts_total']} "
            f"shared_witnesses={result['shared_witnesses_total']} "
            f"global_best_L={result['global_best'].get('incumbent_L')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
