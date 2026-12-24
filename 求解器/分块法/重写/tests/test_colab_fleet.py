"""colab_fleet.py 四池抢机、孤儿接管/清理、glibc 二进制缓存、CRDT 热同步、断点换机与 CU 熔断单测（0 真实扣费、0 猴子补丁）。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from dataclasses import dataclass, field
import io
import json
from pathlib import Path
import shlex
import shutil
import signal
import stat
import tarfile
from tempfile import TemporaryDirectory
import unittest
from contextlib import redirect_stdout
from typing import Any

from 重写.accept import AcceptanceReport, safe_tmpdir
from 重写.colab_fleet import (
    ColabFleetOrchestrator,
    CommandResult,
    CrdtHub,
    DEFAULT_FOUR_POOLS,
    DEFAULT_POOLS,
    FleetConfig,
    POOL_REGISTRY,
    build_arg_parser,
    PoolSpec,
    ServerSession,
    build_clean_source_bundle,
    build_remote_bootstrap_script,
    build_rsync_ssh_transport,
    compute_binary_source_fingerprint,
    compute_remote_joint_probe_signature,
    main as fleet_main,
    parse_colab_sessions,
    parse_colab_usage,
    parse_hardware_probe,
    parse_pool_specs,
    sanitize_display_path,
)
from 重写.cuts import atomic_write_json, canonical_digest, load_jsonl_resilient


def _make_valid_l1_cut_record(w: int, h: int, n3x3: int) -> dict[str, Any]:
    rule = {
        "kind": "L1",
        "static_only": True,
        "w": int(w),
        "h": int(h),
        "fixture": {"walls": [], "core": None, "reserves": []},
        "shapes": [int(n3x3), 0, 0],
    }
    cid = canonical_digest(rule)
    return {
        "id": cid,
        "kind": "L1",
        "rule": rule,
        "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "l1_test"},
        "source": {"engine": "CP-SAT", "test": True},
    }


def _make_valid_exact_cut_record(w: int, h: int, spec_count: int) -> dict[str, Any]:
    rule = {
        "kind": "exact_relaxed",
        "static_only": True,
        "w": int(w),
        "h": int(h),
        "fixture": {"walls": [], "wall_ore_quota": [0, 0], "core": None, "reserves": []},
        "shapes": [int(spec_count), 0, 0],
        "specs": {"炼蓝铁块": int(spec_count)},
        "boxes": [],
        "face": [],
        "pinned_segments": None,
        "power_scope": "relaxed_ignore",
        "direct_mode": "both",
        "allow_boundary_bridge": True,
        "allow_product_merge": True,
        "half_leaf_three_way": True,
    }
    cid = canonical_digest(rule)
    return {
        "id": cid,
        "kind": "exact_relaxed",
        "rule": rule,
        "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "exact_test"},
        "source": {"engine": "CP-SAT"},
    }


def _make_witness_record(tag: str, w: int = 9, h: int = 9) -> dict[str, Any]:
    core_fields = {
        "bucket_key": f"b_{w}x{h}_{tag}",
        "w": w,
        "h": h,
        "specs": {"炼蓝铁块": 2},
        "boxes": [],
        "power_mode": "relaxed_shared_pool",
        "direct_mode": "both",
        "allow_boundary_bridge": True,
        "half_leaf_three_way": True,
        "rel_pin_coords": [1, 4],
        "witness": {"施工": [{"种类": "供电桩", "矩形": [0, 0, 2, 2]}]},
    }
    rec = dict(core_fields)
    rec["id"] = canonical_digest(core_fields)
    rec["source"] = {"tag": tag}
    return rec


@dataclass
class FakeColabClusterHarness:
    """纯内存确定性 fake CLI 执行桩（零网络调用、零真实扣费、零运行期猴子补丁）。"""

    root: Path
    balance_cu: float = 2499.71
    sessions: dict[str, ServerSession] = field(default_factory=dict)
    remote_fs: dict[str, Path] = field(default_factory=dict)
    pool_behaviors: dict[str, list[str]] = field(default_factory=dict)
    hw_overrides: dict[str, tuple[int, int, bool]] = field(default_factory=dict)
    allow_orphan_adopt: bool = True
    first_boot_needs_build: bool = True
    default_avx512: bool = False
    avx512_sessions: set[str] = field(default_factory=set)
    rsync_fail_sessions: set[str] = field(default_factory=set)
    ssh_dead_sessions: set[str] = field(default_factory=set)
    commands_log: list[list[str]] = field(default_factory=list)
    stopped_targets: list[str] = field(default_factory=list)
    drive_mirror_hits: int = 0
    _endpoint_seq: int = 0
    _boot_build_done: bool = False

    def _remote_root(self, session_name: str) -> Path:
        p = self.remote_fs.get(session_name)
        if p is None:
            p = self.root / "remote_vms" / session_name
            p.mkdir(parents=True, exist_ok=True)
            self.remote_fs[session_name] = p
        return p

    def _rate_for_hw(self, hw: str) -> float:
        rates = {"A100": 13.10, "H100": 26.50, "G4": 6.80, "V6E1": 8.40, "CPU": 0.26}
        return rates.get(hw.upper(), 5.0)

    def current_rate_hr(self) -> float:
        return round(
            sum(self._rate_for_hw(s.hardware) for s in self.sessions.values()), 2
        )

    def add_orphan(self, hardware: str = "V6E1") -> str:
        self._endpoint_seq += 1
        ep = f"orphan-{hardware.lower()}-ep-{self._endpoint_seq}"
        self.sessions[ep] = ServerSession(
            name="?",
            endpoint=ep,
            hardware=hardware.upper(),
            shape="Standard",
            variant="TPU" if "V6" in hardware.upper() else "GPU",
        )
        return ep

    def preempt_session(self, session_name: str) -> None:
        to_del = [
            ep
            for ep, s in self.sessions.items()
            if s.name == session_name or ep == session_name
        ]
        for ep in to_del:
            del self.sessions[ep]

    def write_remote_shard_file(
        self, session_name: str, shard_id: int, rel_path: str, content: bytes | str
    ) -> Path:
        vm_dir = self._remote_root(session_name)
        dst = vm_dir / "content" / "run" / f"shard-{shard_id}" / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            dst.write_bytes(content)
        else:
            dst.write_text(content, encoding="utf-8")
        return dst

    def read_remote_hub_file(self, session_name: str, rel_path: str) -> Path:
        return self._remote_root(session_name) / "content" / "hub" / rel_path

    def __call__(
        self,
        cmd: list[str],
        *,
        timeout_s: float = 60.0,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        input_text: str | None = None,
    ) -> CommandResult:
        argv = [str(x) for x in cmd]
        self.commands_log.append(argv)
        prog = Path(argv[0]).name

        if prog == "ssh-keygen":
            f_idx = argv.index("-f") + 1
            kp = Path(argv[f_idx])
            kp.parent.mkdir(parents=True, exist_ok=True)
            kp.write_text("FAKE_PRIVATE_KEY\n", encoding="utf-8")
            Path(str(kp) + ".pub").write_text(
                "ssh-ed25519 AAAAC3NzaFake test\n", encoding="utf-8"
            )
            return CommandResult(0, "generated\n", "")

        if prog == "rsync":
            return self._handle_rsync(argv)

        sub = argv[1] if len(argv) > 1 else ""
        if sub == "sessions":
            if not self.sessions:
                return CommandResult(
                    0, "[colab] No active sessions found on server.\n", ""
                )
            lines = []
            for s in self.sessions.values():
                lines.append(
                    f"[{s.name}] {s.endpoint} | Hardware: {s.hardware} | Shape: {s.shape} | Variant: {s.variant}"
                )
            return CommandResult(0, "\n".join(lines) + "\n", "")

        if sub == "usage":
            txt = (
                f"Current balance: {self.balance_cu:.2f} compute units\n"
                f"Usage rate: {self.current_rate_hr():.2f}/hr\n"
                f"Active assignments: {len(self.sessions)}\n"
            )
            return CommandResult(0, txt, "")

        if sub == "stop":
            if "--all" in argv:
                named_eps = [ep for ep, s in self.sessions.items() if not s.is_orphan]
                for ep in named_eps:
                    self.stopped_targets.append(self.sessions[ep].name)
                    del self.sessions[ep]
                return CommandResult(
                    0, f"[colab] Stopped {len(named_eps)} session(s).\n", ""
                )
            target = argv[argv.index("-s") + 1]
            self.stopped_targets.append(target)
            matched_eps = [
                ep
                for ep, s in self.sessions.items()
                if ep == target or s.name == target
            ]
            if not matched_eps:
                return CommandResult(1, "", f"[colab] Session '{target}' not found.\n")
            for ep in matched_eps:
                del self.sessions[ep]
            return CommandResult(0, "[colab] Session terminated.\n", "")

        if sub == "adopt-orphan":
            sname = argv[argv.index("-s") + 1]
            ep = argv[argv.index("-e") + 1]
            if not self.allow_orphan_adopt or ep not in self.sessions:
                return CommandResult(1, "", "adopt failed\n")
            old = self.sessions[ep]
            self.sessions[ep] = ServerSession(
                name=sname,
                endpoint=old.endpoint,
                hardware=old.hardware,
                shape=old.shape,
                variant=old.variant,
            )
            self._remote_root(sname)
            return CommandResult(0, "adopted\n", "")

        if sub == "new":
            return self._handle_new(argv, env=env or {})

        if sub == "ssh":
            return self._handle_ssh(argv)

        return CommandResult(1, "", f"unknown colab subcommand: {sub}\n")

    def _handle_new(self, argv: list[str], *, env: dict[str, str]) -> CommandResult:
        sname = argv[argv.index("-s") + 1]
        high_mem = "--high-mem" in argv
        if "--tpu" in argv:
            hw = argv[argv.index("--tpu") + 1].upper()
            pool_key = hw.lower()
            variant = "TPU"
        elif "--gpu" in argv:
            hw = argv[argv.index("--gpu") + 1].upper()
            pool_key = "G4" if hw == "G4" else hw
            variant = "GPU"
            if hw in ("G4", "H100") and high_mem:
                return CommandResult(
                    1,
                    "",
                    f"[colab] Backend rejected accelerator '{hw}' (HTTP 400).\n",
                )
        else:
            hw = "CPU"
            pool_key = "cpu-hm"
            variant = "DEFAULT"

        queue = self.pool_behaviors.get(pool_key, [])
        action = queue.pop(0) if queue else "ok"

        if action == "503_with_bg_v6e1_orphan":
            self.add_orphan("V6E1")
            return CommandResult(
                1,
                "",
                f"[colab] Backend returned HTTP 503 while allocating {hw}; temporarily unavailable.\n",
            )
        if action == "503":
            return CommandResult(
                1,
                "",
                f"[colab] Backend returned HTTP 503 while allocating {hw}; temporarily unavailable.\n",
            )
        if action == "400":
            return CommandResult(
                1,
                "",
                f"[colab] Backend rejected accelerator '{hw}' (HTTP 400).\n",
            )
        if action == "412":
            return CommandResult(
                1,
                "",
                "[colab] Allocation refused (precondition failed). Too many active sessions (HTTP 412).\n",
            )
        if action == "timeout_orphan":
            self._endpoint_seq += 1
            ep = f"tpu-{hw.lower()}-async-{self._endpoint_seq}"
            self.sessions[ep] = ServerSession(
                name="?",
                endpoint=ep,
                hardware=hw,
                shape="Standard",
                variant=variant,
            )
            return CommandResult(
                124,
                "",
                f"[colab] Allocation request for {hw} timed out.\n",
                timed_out=True,
            )
        if action == "ok_low_ram":
            self.hw_overrides[sname] = (8, 51200, False)
        elif action == "ok_with_drive":
            self.hw_overrides[sname] = (48, 180224, True)

        self._endpoint_seq += 1
        ep = f"{variant.lower()}-{hw.lower()}-ep-{self._endpoint_seq}"
        self.sessions[ep] = ServerSession(
            name=sname,
            endpoint=ep,
            hardware=hw,
            shape="High-RAM" if high_mem else "Standard",
            variant=variant,
        )
        self._remote_root(sname)
        return CommandResult(
            0, f"[colab] Creating session '{sname}'...\n[colab] Session READY.\n", ""
        )

    def _handle_ssh(self, argv: list[str]) -> CommandResult:
        sname = argv[argv.index("-s") + 1]
        if sname in self.ssh_dead_sessions:
            return CommandResult(255, "", f"[colab] ssh connection lost for '{sname}'.\n")
        if not any(s.name == sname for s in self.sessions.values()):
            return CommandResult(2, "", f"[colab] session '{sname}' not found.\n")
        raw_arg = argv[-1]
        if raw_arg.startswith("bash -c "):
            try:
                script = shlex.split(raw_arg)[-1]
            except ValueError:
                script = raw_arg
        else:
            script = raw_arg
        vm_dir = self._remote_root(sname)
        has_avx512 = self.default_avx512 or (sname in self.avx512_sessions)
        remote_isa = "x86-64-v4" if has_avx512 else "x86-64"

        if "echo ZMD_ALIVE" in script:
            return CommandResult(0, "ZMD_ALIVE\n", "")

        if "ZMD_NPROC=" in script and "free -m" in script:
            nproc, mem_mib, drive = self.hw_overrides.get(sname, (48, 178176, False))
            avail_mib = int(mem_mib * 0.96)
            out = (
                f"ZMD_NPROC={nproc}\n"
                "ZMD_ARCH=x86_64\n"
                "              total        used        free      shared  buff/cache   available\n"
                f"Mem:         {mem_mib}        2048      {avail_mib}          12        2000      {avail_mib}\n"
                f"ZMD_DRIVE={'1' if drive else '0'}\n"
                f"ZMD_AVX512={'1' if has_avx512 else '0'}\n"
            )
            return CommandResult(0, out, "")

        if "ZMD_REMOTE_BUNDLE_FP=" in script and "ZMD_REMOTE_SOLVER_ALIVE=" in script:
            fp_file = vm_dir / "content" / "zmd_repo" / ".zmd_bundle_fingerprint"
            fp_val = fp_file.read_text(encoding="utf-8").strip() if fp_file.is_file() else ""
            bins_ok = (
                (vm_dir / "content" / "zmd_bins" / "rewrite-joint-probe").is_file()
                and (vm_dir / "content" / "zmd_bins" / "lower" / "bin" / "router").is_file()
            )
            import re as _re
            m_sh = _re.search(r"/content/run/shard-(\d+)", script)
            sid_s = m_sh.group(1) if m_sh else "0"
            s_dir = vm_dir / "content" / "run" / f"shard-{sid_s}"
            alive = (s_dir / "solver.pid").is_file() and not (s_dir / "solver.exit").is_file()
            return CommandResult(
                0,
                f"ZMD_REMOTE_BUNDLE_FP={fp_val}\n"
                f"ZMD_REMOTE_BINS_OK={'1' if bins_ok else '0'}\n"
                f"ZMD_REMOTE_SOLVER_ALIVE={'1' if alive else '0'}\n",
                "",
            )

        if "ZMD_OLD_SOLVER_STOPPED=" in script:
            import re as _re
            m_sh = _re.search(r"/content/run/shard-(\d+)", script)
            sid_s = m_sh.group(1) if m_sh else "0"
            s_dir = vm_dir / "content" / "run" / f"shard-{sid_s}"
            (s_dir / "solver.pid").unlink(missing_ok=True)
            (s_dir / "solver.exit").unlink(missing_ok=True)
            return CommandResult(0, "ZMD_OLD_SOLVER_STOPPED=1\n", "")

        if ".zmd_bundle_fingerprint" in script and "ZMD_BOOTSTRAP_STATUS=" not in script:
            import re as _re
            repo_d = vm_dir / "content" / "zmd_repo"
            repo_d.mkdir(parents=True, exist_ok=True)
            tar_p = vm_dir / "content" / "zmd_tmp" / "zmd_solver_bundle.tar.gz"
            if tar_p.is_file():
                with tarfile.open(tar_p, "r:gz") as tf:
                    tf.extractall(repo_d)
            m_fp = _re.search(r"echo (\S+) > \S*\.zmd_bundle_fingerprint", script)
            if m_fp:
                fp_tok = shlex.split(m_fp.group(1))[0]
                (repo_d / ".zmd_bundle_fingerprint").write_text(f"{fp_tok}\n", encoding="utf-8")
            return CommandResult(0, "", "")

        if "ZMD_BOOTSTRAP_STATUS=" in script:
            import re as _re
            repo_d = vm_dir / "content" / "zmd_repo"
            repo_d.mkdir(parents=True, exist_ok=True)
            m_fp = _re.search(r"echo (\S+) > \S*\.zmd_bundle_fingerprint", script)
            if m_fp:
                fp_tok = shlex.split(m_fp.group(1))[0]
                (repo_d / ".zmd_bundle_fingerprint").write_text(f"{fp_tok}\n", encoding="utf-8")
            bins_root = vm_dir / "content" / "zmd_bins"
            (bins_root / "lower" / "bin").mkdir(parents=True, exist_ok=True)
            cached_marker = bins_root / "rewrite-joint-probe"
            isa_file = bins_root / "isa_tag.txt"
            cached_isa = isa_file.read_text(encoding="utf-8").strip() if isa_file.is_file() else ""
            isa_mismatch = (
                (remote_isa == "x86-64-v4" and cached_isa != "x86-64-v4")
                or (remote_isa != "x86-64-v4" and cached_isa == "x86-64-v4")
            )
            if (self.first_boot_needs_build and not cached_marker.is_file()) or isa_mismatch:
                tag_bytes = remote_isa.encode("utf-8")
                (bins_root / "lower" / "bin" / "router").write_bytes(b"ELF_ROUTER_" + tag_bytes)
                (bins_root / "endfield-sim").write_bytes(b"ELF_SIM_" + tag_bytes)
                (bins_root / "ip-check").write_bytes(b"ELF_IPCHECK_" + tag_bytes)
                (bins_root / "rewrite-joint-probe").write_bytes(
                    b"ELF_JOINTPROBE_" + tag_bytes
                )
                isa_file.write_text(f"{remote_isa}\n", encoding="utf-8")
                self._boot_build_done = True
                return CommandResult(
                    0,
                    f"ZMD_BOOTSTRAP_ISA={remote_isa}\nZMD_BOOTSTRAP_STATUS=BUILT\n",
                    "",
                )
            isa_file.write_text(f"{remote_isa}\n", encoding="utf-8")
            return CommandResult(
                0,
                f"ZMD_BOOTSTRAP_ISA={remote_isa}\nZMD_BOOTSTRAP_STATUS=CACHED\n",
                "",
            )

        if "/content/drive/MyDrive" in script and "rsync -a" in script:
            self.drive_mirror_hits += 1
            return CommandResult(0, "", "")

        if "run_solver.sh" in script:
            import re as _re
            for m_shard_str in sorted(set(_re.findall(r"/content/run/shard-(\d+)", script))):
                s_dir = vm_dir / "content" / "run" / f"shard-{m_shard_str}"
                s_dir.mkdir(parents=True, exist_ok=True)
                (s_dir / "launched_script.txt").write_text(
                    script, encoding="utf-8"
                )
                (s_dir / "solver.log").write_text(
                    "solver started\n", encoding="utf-8"
                )
                (s_dir / "solver.pid").write_text("42424\n", encoding="utf-8")
            return CommandResult(0, "", "")

        return CommandResult(0, "", "")

    def _handle_rsync(self, argv: list[str]) -> CommandResult:
        e_arg = argv[argv.index("-e") + 1]
        assert "colab" in e_arg and "--proxy-mode" in e_arg
        e_tokens = shlex.split(e_arg)
        proxy_opt = next(t for t in e_tokens if t.startswith("ProxyCommand="))
        proxy_cmd_str = proxy_opt.split("=", 1)[1]
        p_tokens = shlex.split(proxy_cmd_str)
        sname = p_tokens[p_tokens.index("-s") + 1]

        if sname in self.rsync_fail_sessions:
            return CommandResult(
                12, "", f"rsync: transient proxy data stream error ({sname})\n"
            )
        if not any(s.name == sname for s in self.sessions.values()):
            return CommandResult(
                255, "", f"rsync: connection unexpectedly closed ({sname} gone)\n"
            )

        src_spec = argv[-2]
        dst_spec = argv[-1]
        vm_dir = self._remote_root(sname)

        def _resolve_endpoint_path(spec: str) -> Path:
            if spec.startswith("root@colab-runtime:/"):
                rel = spec.split("root@colab-runtime:/", 1)[1]
                return vm_dir / rel
            return Path(spec)

        src_p = _resolve_endpoint_path(src_spec)
        dst_p = _resolve_endpoint_path(dst_spec)

        append_only = "--append-verify" in argv
        exclude_jsonl = "--exclude=*.jsonl" in argv

        if src_spec.endswith("/"):
            src_p.mkdir(parents=True, exist_ok=True)
            dst_p.mkdir(parents=True, exist_ok=True)
            for item in sorted(src_p.rglob("*")):
                if not item.is_file() or item.name.startswith("."):
                    continue
                rel = item.relative_to(src_p)
                is_log_or_jsonl = item.suffix in {".jsonl", ".log"}
                if append_only and not is_log_or_jsonl:
                    continue
                if exclude_jsonl and is_log_or_jsonl:
                    continue
                if f"--exclude={item.name}" in argv:
                    continue
                target = dst_p / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
        else:
            if not src_p.is_file():
                return CommandResult(23, "", f"missing source file: {src_p}\n")
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst_p)
        return CommandResult(0, "", "")


class TestPoolSpecsAndParsers(unittest.TestCase):
    def test_four_pool_cli_rules_and_g4_high_mem_ban(self) -> None:
        v6 = POOL_REGISTRY["v6e1"]
        self.assertEqual(
            v6.build_new_args("s-v6"), ["new", "-s", "s-v6", "--tpu", "v6e1"]
        )
        self.assertEqual(v6.create_timeout_s, 260.0)
        self.assertEqual(v6.assign_retries, 2)
        self.assertEqual(v6.build_assign_env({})["COLAB_CLI_REQUEST_TIMEOUT"], "260")
        self.assertEqual(v6.build_assign_env({})["COLAB_CLI_ASSIGN_RETRIES"], "2")

        for no_hm_gpu in ("G4", "H100"):
            sp = POOL_REGISTRY[no_hm_gpu]
            built_args = sp.build_new_args(f"s-{no_hm_gpu.lower()}")
            self.assertEqual(
                built_args, ["new", "-s", f"s-{no_hm_gpu.lower()}", "--gpu", no_hm_gpu]
            )
            self.assertNotIn("--high-mem", built_args)
            with self.assertRaises(ValueError):
                PoolSpec(
                    pool_id=f"bad-{no_hm_gpu.lower()}",
                    kind="gpu",
                    accelerator=no_hm_gpu,
                    high_mem=True,
                    expected_hw_label=no_hm_gpu,
                )

        a100 = POOL_REGISTRY["A100"]
        self.assertEqual(
            a100.build_new_args("s-a100"),
            ["new", "-s", "s-a100", "--gpu", "A100", "--high-mem"],
        )
        v5 = POOL_REGISTRY["v5e1"]
        self.assertEqual(
            v5.build_new_args("s-v5"), ["new", "-s", "s-v5", "--tpu", "v5e1"]
        )
        self.assertEqual(v5.create_timeout_s, 260.0)
        self.assertEqual(v5.assign_retries, 2)
        self.assertEqual(v5.build_assign_env({})["COLAB_CLI_REQUEST_TIMEOUT"], "260")
        l4 = POOL_REGISTRY["L4"]
        self.assertEqual(
            l4.build_new_args("s-l4"),
            ["new", "-s", "s-l4", "--gpu", "L4", "--high-mem"],
        )
        cpuhm = POOL_REGISTRY["cpu-hm"]
        self.assertEqual(
            cpuhm.build_new_args("s-cpu"), ["new", "-s", "s-cpu", "--high-mem"]
        )

        # 验证默认生产池常量严格为统一 44~48 核 + ~175G 三池 ("v6e1", "G4", "H100")，不含 A100/v5e1
        self.assertEqual(DEFAULT_POOLS, ("v6e1", "G4", "H100"))
        self.assertEqual(DEFAULT_FOUR_POOLS, ("v6e1", "G4", "H100"))
        self.assertEqual(
            [p.pool_id for p in FleetConfig().pools], ["v6e1", "G4", "H100"]
        )
        self.assertEqual(
            build_arg_parser().parse_args([]).pools, "v6e1,G4,H100"
        )

        # 验证 --pools 仍支持手动显式指定全部可选池
        parsed = parse_pool_specs("v6e1,G4,A100-hm,H100,v5e1,L4,cpu-hm")
        self.assertEqual(
            [p.pool_id for p in parsed],
            ["v6e1", "G4", "A100", "H100", "v5e1", "L4", "cpu-hm"],
        )

    def test_sessions_usage_and_hardware_parsers(self) -> None:
        empty = parse_colab_sessions("[colab] No active sessions found on server.\n")
        self.assertEqual(empty, [])

        raw_sessions = (
            "[colab] Pruned 1 stale local session(s).\n"
            "[zmd-s0-a100-0] gpu-a100-hm-ass1c0-abc | Hardware: A100 | Shape: High-RAM | Variant: GPU\n"
            "[?] tpu-v6e1-s-euw4a1-xyz | Hardware: V6E1 | Shape: Standard | Variant: TPU\n"
        )
        rows = parse_colab_sessions(raw_sessions)
        self.assertEqual(len(rows), 2)
        self.assertFalse(rows[0].is_orphan)
        self.assertEqual(rows[0].name, "zmd-s0-a100-0")
        self.assertEqual(rows[0].hardware, "A100")
        self.assertTrue(rows[1].is_orphan)
        self.assertEqual(rows[1].endpoint, "tpu-v6e1-s-euw4a1-xyz")
        self.assertEqual(rows[1].hardware, "V6E1")

        usage = parse_colab_usage(
            "Current balance: 2499.71 compute units\nUsage rate: 13.10/hr\nActive assignments: 2\n"
        )
        self.assertAlmostEqual(usage.balance_cu, 2499.71)
        self.assertAlmostEqual(usage.usage_rate_hr, 13.10)
        self.assertEqual(usage.active_assignments, 2)

        hw = parse_hardware_probe(
            "ZMD_NPROC=48\nZMD_ARCH=x86_64\n"
            "              total        used        free      shared  buff/cache   available\n"
            "Mem:         180224        3100      174000          24        3124      176128\n"
            "ZMD_DRIVE=1\n"
        )
        self.assertEqual(hw.nproc, 48)
        self.assertGreater(hw.mem_total_gib, 175.0)
        self.assertTrue(hw.drive_mounted)


class TestCleanSourceBundleAndBootstrapScript(unittest.TestCase):
    def test_clean_minimal_bundle_excludes_git_and_root_drafts(self) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            tar_path = Path(td) / "clean_bundle.tar.gz"
            meta = build_clean_source_bundle(tar_path)
            self.assertTrue(tar_path.is_file())
            self.assertGreater(meta["file_count"], 30)
            self.assertEqual(len(meta["binary_fingerprint"]), 24)

            with tarfile.open(tar_path, "r:gz") as tf:
                names = tf.getnames()

            self.assertIn("求解器/分块法/重写/solver.py", names)
            self.assertIn("求解器/分块法/精确块/model.py", names)
            self.assertIn("求解器/分块法/下层/src/router.cpp", names)
            self.assertIn("求解器/分块法/规格清单/规格表.json", names)
            self.assertIn("规则模拟器/Cargo.toml", names)
            self.assertIn("工具/公共驱动/Cargo.toml", names)

            for arc in names:
                parts = Path(arc).parts
                self.assertNotIn(".git", parts)
                self.assertNotIn("__pycache__", parts)
                self.assertNotIn("target", parts)
                self.assertFalse(len(parts) == 1 and arc.endswith(".txt"))

            transport = build_rsync_ssh_transport(
                Path("colab"), Path("colab_ed25519"), "sess-0"
            )
            self.assertIn("colab ssh --proxy-mode", transport)
            self.assertIn("-s sess-0", transport)

            boot_sh = build_remote_bootstrap_script()
            _, jp_sig = compute_remote_joint_probe_signature()
            self.assertIn(jp_sig, boot_sh)
            self.assertIn("pip install -q ortools", boot_sh)
            self.assertIn("GLIBC_", boot_sh)

    def test_crdt_hub_resilient_torn_tail_and_monotonic_lexicographic_bound(self) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            hub = CrdtHub(base / "hub")
            shard_cuts = base / "shard0_cuts.jsonl"
            valid_cut = _make_valid_l1_cut_record(4, 4, 3)
            # 模拟强杀留下未换行的半截残尾 JSON
            shard_cuts.write_bytes(
                (json.dumps(valid_cut, ensure_ascii=False) + "\n").encode("utf-8")
                + b'{"id":"torn_half_line'
            )
            added, rejected = hub.merge_shard_cuts(0, shard_cuts)
            self.assertEqual(added, 1)
            self.assertEqual(rejected, 0)
            self.assertTrue(shard_cuts.read_bytes().endswith(b"\n"))

            # 验证 global_best.json 严格按 (面积, 短边) 字典序单调上推
            m_doc = {"施工": [{"种类": "协议核心", "矩形": [20, 0, 9, 9]}]}
            c_dir = base / "cert_best"
            self.assertTrue(
                hub.try_promote_certified_best(
                    shard_id=0,
                    score=(144, 9),
                    verified_empty_rect=[54, 0, 16, 9],
                    manifest=m_doc,
                    contract_q=None,
                    report_summary={"ok": True},
                    certified_best_dir=c_dir,
                )
            )
            self.assertEqual(hub.current_incumbent_L(), (144, 9))
            # 同面积 144 但短边 12 > 9 -> 必须上推！
            self.assertTrue(
                hub.try_promote_certified_best(
                    shard_id=1,
                    score=(144, 12),
                    verified_empty_rect=[58, 0, 12, 12],
                    manifest=m_doc,
                    contract_q=None,
                    report_summary={"ok": True},
                    certified_best_dir=c_dir,
                )
            )
            self.assertEqual(hub.current_incumbent_L(), (144, 12))
            # 更低成绩 (100, 10) -> 严禁回退覆盖！
            self.assertFalse(
                hub.try_promote_certified_best(
                    shard_id=0,
                    score=(100, 10),
                    verified_empty_rect=[60, 0, 10, 10],
                    manifest=m_doc,
                    contract_q=None,
                    report_summary={"ok": True},
                    certified_best_dir=c_dir,
                )
            )
            self.assertEqual(hub.current_incumbent_L(), (144, 12))


class TestFleetAllocationOrphansCacheCrdtFailoverAndGuard(unittest.TestCase):
    def test_v6e1_timeout_orphan_adoption_and_unadoptable_destruction(self) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h1",
                pool_behaviors={"v6e1": ["timeout_orphan"]},
                allow_orphan_adopt=True,
            )
            cfg = FleetConfig(
                fleet_id="test-adopt",
                exclusive_account_cleanup=True,  # 此用例模拟独占账号，允许接管未署名的分配
                fleet_dir=base / "fleet1",
                num_shards=1,
                pools=parse_pool_specs("v6e1,A100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins1",
                work_tmp_dir=base / "work1",
            )
            orch = ColabFleetOrchestrator(cfg, runner=harness, sleep_fn=lambda _: None)
            orch.ensure_ssh_key()
            ok = orch.allocate_verified_instance_for_shard(orch.shards[0])
            self.assertTrue(ok)
            self.assertEqual(orch.shards[0].pool_id, "v6e1")
            self.assertTrue(orch.shards[0].online)
            self.assertEqual(
                sum(1 for s in harness.sessions.values() if s.is_orphan), 0
            )

            harness2 = FakeColabClusterHarness(
                root=base / "h2",
                pool_behaviors={"v6e1": ["timeout_orphan"], "A100": ["ok"]},
                allow_orphan_adopt=False,
            )
            cfg2 = FleetConfig(
                fleet_id="test-destroy-orphan",
                exclusive_account_cleanup=True,  # 此用例模拟独占账号，允许接管未署名的分配
                fleet_dir=base / "fleet2",
                num_shards=1,
                pools=parse_pool_specs("v6e1,A100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins2",
                work_tmp_dir=base / "work2",
            )
            orch2 = ColabFleetOrchestrator(
                cfg2, runner=harness2, sleep_fn=lambda _: None
            )
            ok2 = orch2.allocate_verified_instance_for_shard(orch2.shards[0])
            self.assertTrue(ok2)
            self.assertEqual(orch2.shards[0].pool_id, "A100")
            self.assertEqual(
                sum(1 for s in harness2.sessions.values() if s.is_orphan), 0
            )
            self.assertTrue(
                any(t.startswith("tpu-v6e1-async-") for t in harness2.stopped_targets)
            )

    def test_downgraded_ram_rejection_503_412_rotation_and_3s_binary_cache(
        self,
    ) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={
                    "v6e1": ["503"],
                    "G4": ["ok_low_ram"],
                    "A100": ["ok_with_drive"],
                    "H100": ["ok"],
                },
                first_boot_needs_build=True,
            )
            bins_cache = base / "colab-bins"
            cfg = FleetConfig(
                fleet_id="test-cache-and-hw",
                fleet_dir=base / "fleet",
                num_shards=2,
                pools=parse_pool_specs("v6e1,G4,A100,H100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=bins_cache,
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(cfg, runner=harness, sleep_fn=lambda _: None)
            orch.ensure_ssh_key()
            online = orch.ensure_shards_provisioned()
            self.assertEqual(online, 2)

            self.assertEqual(orch.shards[0].pool_id, "A100")
            self.assertEqual(orch.shards[1].pool_id, "H100")
            self.assertTrue(any("g4" in t for t in harness.stopped_targets))

            self.assertEqual(orch.shards[0].bootstrap_mode, "BUILT")
            self.assertEqual(orch.shards[1].bootstrap_mode, "CACHED")
            for bname in (
                "router",
                "endfield-sim",
                "ip-check",
                "rewrite-joint-probe",
                "manifest.json",
            ):
                self.assertTrue((bins_cache / "x86-64" / bname).is_file())

            harness3 = FakeColabClusterHarness(
                root=base / "h412",
                pool_behaviors={"A100": ["ok"], "H100": ["412"]},
            )
            cfg3 = FleetConfig(
                fleet_id="test-412",
                fleet_dir=base / "fleet412",
                num_shards=2,
                pools=parse_pool_specs("A100,H100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=bins_cache,
                work_tmp_dir=base / "work412",
            )
            orch3 = ColabFleetOrchestrator(
                cfg3, runner=harness3, sleep_fn=lambda _: None
            )
            online3 = orch3.ensure_shards_provisioned()
            self.assertEqual(online3, 1)
            self.assertTrue(orch3.shards[0].online)
            self.assertFalse(orch3.shards[1].online)
            self.assertGreater(orch3.account_412_until, 0.0)

    def test_crdt_merge_soundness_and_dual_full_factory_certification(self) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"A100": ["ok_with_drive"], "H100": ["ok"]},
                first_boot_needs_build=False,
            )
            local_cert_ok = {"pass": False}

            def fake_local_cert(
                manifest: dict[str, Any], er: list[int] | None, work_dir: Path
            ) -> AcceptanceReport:
                if not local_cert_ok["pass"]:
                    return AcceptanceReport(
                        passed=False, reasons=["本机双品探针未通过"]
                    )
                return AcceptanceReport(
                    passed=True,
                    static_zero_ok=True,
                    powered_ok=True,
                    empty_rect_ok=True,
                    verified_empty_rect=er or [56, 0, 14, 14],
                    max_empty_rect=er or [56, 0, 14, 14],
                    score=(196, 14),
                    joint_ok=True,
                    battery_ok=True,
                    capsule_ok=True,
                )

            def fake_remote_cert(
                slot: Any, manifest: dict[str, Any], er: list[int] | None
            ) -> tuple[bool, dict[str, Any]]:
                return True, {
                    "passed": True,
                    "score": [196, 14],
                    "shard": slot.shard_id,
                }

            cfg = FleetConfig(
                fleet_id="test-crdt",
                fleet_dir=base / "fleet",
                num_shards=2,
                pools=parse_pool_specs("A100,H100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(
                cfg,
                runner=harness,
                sleep_fn=lambda _: None,
                local_certify_fn=fake_local_cert,
                remote_certify_fn=fake_remote_cert,
            )
            orch.ensure_ssh_key()
            self.assertEqual(orch.ensure_shards_provisioned(), 2)

            s0 = orch.shards[0].session_name
            s1 = orch.shards[1].session_name
            assert s0 is not None and s1 is not None

            cut_a = _make_valid_l1_cut_record(4, 4, 3)
            cut_b = _make_valid_exact_cut_record(6, 5, 4)
            cut_c = _make_valid_l1_cut_record(5, 5, 4)
            bad_heur_cut = {
                "id": "bad_id",
                "kind": "L1",
                "rule": cut_a["rule"],
                "evidence": {"engine": "摆块", "status": "INFEASIBLE"},
            }
            bad_timeout_cut = {
                "id": cut_a["id"],
                "kind": "L1",
                "rule": cut_a["rule"],
                "evidence": {"engine": "CP-SAT", "status": "UNKNOWN"},
            }
            wit_0 = _make_witness_record("w0")
            wit_1 = _make_witness_record("w1")

            harness.write_remote_shard_file(
                s0,
                0,
                "cuts.jsonl",
                "\n".join(
                    json.dumps(r, ensure_ascii=False)
                    for r in (cut_a, cut_b, bad_heur_cut, bad_timeout_cut)
                )
                + "\n",
            )
            harness.write_remote_shard_file(
                s0, 0, "witnesses.jsonl", json.dumps(wit_0, ensure_ascii=False) + "\n"
            )
            harness.write_remote_shard_file(
                s1,
                1,
                "cuts.jsonl",
                "\n".join(json.dumps(r, ensure_ascii=False) for r in (cut_a, cut_c))
                + "\n",
            )
            harness.write_remote_shard_file(
                s1, 1, "witnesses.jsonl", json.dumps(wit_1, ensure_ascii=False) + "\n"
            )
            manifest_fail = {
                "施工": [{"种类": "协议核心", "矩形": [20, 0, 9, 9]}],
                "v": 1,
            }
            harness.write_remote_shard_file(
                s1, 1, "best/清单.json", json.dumps(manifest_fail, ensure_ascii=False)
            )
            harness.write_remote_shard_file(
                s1,
                1,
                "best/meta.json",
                json.dumps({"verified_empty_rect": [56, 0, 14, 14]}),
            )

            sync1 = orch.sync_all_shards_once()
            self.assertEqual(sync1["cuts_added"], 3)
            self.assertEqual(sync1["cuts_rejected"], 2)
            self.assertEqual(sync1["shared_cuts_total"], 3)
            self.assertEqual(sync1["shared_witnesses_total"], 2)
            self.assertFalse(sync1["promoted_new_best"])
            self.assertEqual(orch.hub.current_incumbent_L(), (0, 0))
            self.assertGreater(harness.drive_mirror_hits, 0)

            for sess in (s0, s1):
                remote_cuts = load_jsonl_resilient(
                    harness.read_remote_hub_file(sess, "shared_cuts.jsonl")
                )
                remote_wits = load_jsonl_resilient(
                    harness.read_remote_hub_file(sess, "shared_witnesses.jsonl")
                )
                self.assertEqual(len(remote_cuts), 3)
                self.assertEqual(len(remote_wits), 2)

            local_cert_ok["pass"] = True
            manifest_pass = {
                "施工": [{"种类": "协议核心", "矩形": [20, 0, 9, 9]}],
                "v": 2,
            }
            harness.write_remote_shard_file(
                s0, 0, "best/清单.json", json.dumps(manifest_pass, ensure_ascii=False)
            )
            harness.write_remote_shard_file(
                s0,
                0,
                "best/meta.json",
                json.dumps({"verified_empty_rect": [56, 0, 14, 14]}),
            )
            sync2 = orch.sync_all_shards_once()
            self.assertTrue(sync2["promoted_new_best"])
            self.assertEqual(orch.hub.current_incumbent_L(), (196, 14))
            self.assertTrue((orch.certified_best_dir / "清单.json").is_file())
            self.assertTrue(
                (orch.certified_best_dir / "双重权威认证报告.json").is_file()
            )

            gbest_remote = json.loads(
                harness.read_remote_hub_file(s1, "global_best.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(gbest_remote["incumbent_L"], [196, 14])
            self.assertTrue(gbest_remote["certified"])

    def test_preemption_failover_resume_zero_cut_loss_and_budget_breaker_zero_orphans(
        self,
    ) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            clock = {"t": 100.0}
            harness = FakeColabClusterHarness(
                root=base / "h",
                balance_cu=2500.00,
                pool_behaviors={
                    "v6e1": ["ok"],
                    "G4": ["503"],
                    "A100": ["ok"],
                    "H100": ["ok"],
                },
                first_boot_needs_build=True,
            )

            cfg = FleetConfig(
                fleet_id="test-failover-guard",
                exclusive_account_cleanup=True,  # 此用例模拟独占账号，允许接管未署名的分配
                fleet_dir=base / "fleet",
                num_shards=2,
                pools=parse_pool_specs("v6e1,G4,A100,H100"),
                max_cu_spend=25.0,
                max_hours=6.0,
                sync_interval_s=0.05,
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )

            cycle_counter = {"n": 0}
            cut_before_kill = _make_valid_l1_cut_record(7, 7, 6)

            def on_sleep(_sec: float) -> None:
                cycle_counter["n"] += 1
                clock["t"] += 35.0
                if cycle_counter["n"] == 1:
                    s0_name = orch.shards[0].session_name
                    assert s0_name is not None
                    harness.write_remote_shard_file(
                        s0_name,
                        0,
                        "cuts.jsonl",
                        json.dumps(cut_before_kill, ensure_ascii=False) + "\n",
                    )
                    harness.write_remote_shard_file(
                        s0_name,
                        0,
                        "state.json",
                        json.dumps({"version": 1, "total_cuts": 1}),
                    )
                elif cycle_counter["n"] == 2:
                    s0_name = orch.shards[0].session_name
                    assert s0_name is not None
                    harness.preempt_session(s0_name)
                    harness.add_orphan("V6E1")
                elif cycle_counter["n"] == 3:
                    s0_new = orch.shards[0].session_name
                    self.assertIsNotNone(s0_new)
                    assert s0_new is not None
                    launched_txt = (
                        harness._remote_root(s0_new)
                        / "content"
                        / "run"
                        / "shard-0"
                        / "launched_script.txt"
                    ).read_text(encoding="utf-8")
                    self.assertIn("--resume", launched_txt)
                    self.assertIn("--shard-id 0", launched_txt)
                    self.assertIn("--shared-hub-dir /content/hub", launched_txt)
                    pushed_cuts = load_jsonl_resilient(
                        harness._remote_root(s0_new)
                        / "content"
                        / "run"
                        / "shard-0"
                        / "cuts.jsonl"
                    )
                    self.assertEqual(len(pushed_cuts), 1)
                    self.assertEqual(pushed_cuts[0]["id"], cut_before_kill["id"])

                    harness.add_orphan("A100")
                    harness.balance_cu = 2472.50

            orch = ColabFleetOrchestrator(
                cfg,
                runner=harness,
                sleep_fn=on_sleep,
                clock_fn=lambda: clock["t"],
            )
            final_state = orch.run()

            self.assertEqual(final_state["status"], "STOPPED")
            self.assertIn("MAX_CU_SPEND_REACHED", str(final_state["stop_reason"]))
            self.assertEqual(final_state["shared_cuts_total"], 1)
            self.assertGreaterEqual(orch.shards[0].failover_count, 1)

            self.assertEqual(len(harness.sessions), 0)
            self.assertEqual(final_state["teardown"]["active_assignments"], 0)
            self.assertEqual(final_state["teardown"]["usage_rate_hr"], 0.0)
            self.assertEqual(final_state["teardown"]["remaining_server_sessions"], [])
            self.assertEqual(
                sanitize_display_path(cfg.fleet_dir), final_state["fleet_dir"]
            )

    def test_max_hours_and_sigterm_graceful_zero_orphan_exit(self) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            clock = {"t": 0.0}
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"A100": ["ok"]},
                first_boot_needs_build=False,
            )
            cfg = FleetConfig(
                fleet_id="test-max-hours",
                exclusive_account_cleanup=True,  # 此用例模拟独占账号，允许接管未署名的分配
                fleet_dir=base / "fleet_hr",
                num_shards=1,
                pools=parse_pool_specs("A100"),
                max_hours=0.5,
                max_cu_spend=300.0,
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )

            def advance_past_half_hour(_s: float) -> None:
                clock["t"] += 2000.0  # > 0.5h (1800s)
                harness.add_orphan("G4")

            orch = ColabFleetOrchestrator(
                cfg,
                runner=harness,
                sleep_fn=advance_past_half_hour,
                clock_fn=lambda: clock["t"],
            )
            out = orch.run()
            self.assertIn("MAX_HOURS_REACHED", str(out["stop_reason"]))
            self.assertEqual(out["teardown"]["active_assignments"], 0)
            self.assertEqual(len(harness.sessions), 0)

            # 验证收到 SIGTERM 信号标志时同样优雅拉取并彻底清零服务端会话
            harness_sig = FakeColabClusterHarness(
                root=base / "hsig",
                pool_behaviors={"A100": ["ok"]},
                first_boot_needs_build=False,
            )
            cfg_sig = FleetConfig(
                fleet_id="test-sig",
                fleet_dir=base / "fleet_sig",
                num_shards=1,
                pools=parse_pool_specs("A100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work_sig",
            )
            orch_sig = ColabFleetOrchestrator(
                cfg_sig,
                runner=harness_sig,
                sleep_fn=lambda _: signal.raise_signal(signal.SIGTERM),
            )
            out_sig = orch_sig.run()
            self.assertEqual(out_sig["stop_reason"], "SIGNAL_SIGTERM")
            self.assertEqual(out_sig["teardown"]["active_assignments"], 0)
            self.assertEqual(len(harness_sig.sessions), 0)

    def test_victory_auto_stop_and_cli_status_stop_all_via_real_fake_cli_subprocess(
        self,
    ) -> None:
        """通过真实 OS 子进程执行可执行 fake colab 脚本，验证认证胜利即刻停机及 --status / --stop-all 命令。"""
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            state_db = base / "fake_server_state.json"
            atomic_write_json(
                state_db,
                {
                    "balance": 2499.71,
                    "sessions": {"orphan-pre": {"name": "?", "hw": "V6E1"}},
                },
            )

            fake_colab = base / "colab"
            fake_colab.write_text(
                f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

db_path = Path({str(state_db)!r})
db = json.loads(db_path.read_text(encoding="utf-8"))
cmd = sys.argv[1] if len(sys.argv) > 1 else ""

def save():
    db_path.write_text(json.dumps(db), encoding="utf-8")

if cmd == "sessions":
    if not db["sessions"]:
        print("[colab] No active sessions found on server.")
    else:
        for ep, info in db["sessions"].items():
            print(f"[{{info['name']}}] {{ep}} | Hardware: {{info['hw']}} | Shape: High-RAM | Variant: GPU")
elif cmd == "usage":
    n = len(db["sessions"])
    rate = 13.10 * n
    print(f"Current balance: {{db['balance']:.2f}} compute units")
    print(f"Usage rate: {{rate:.2f}}/hr")
    print(f"Active assignments: {{n}}")
elif cmd == "new":
    sname = sys.argv[sys.argv.index("-s") + 1]
    hw = "A100"
    if "--gpu" in sys.argv:
        hw = sys.argv[sys.argv.index("--gpu") + 1].upper()
    elif "--tpu" in sys.argv:
        hw = sys.argv[sys.argv.index("--tpu") + 1].upper()
    db["sessions"][f"ep-{{sname}}"] = {{"name": sname, "hw": hw}}
    save()
    print("[colab] Session READY.")
elif cmd == "stop":
    if "--all" in sys.argv:
        db["sessions"] = {{k: v for k, v in db["sessions"].items() if v["name"] == "?"}}
        save()
        print("[colab] Stopped named sessions.")
    else:
        t = sys.argv[sys.argv.index("-s") + 1]
        db["sessions"] = {{k: v for k, v in db["sessions"].items() if k != t and v["name"] != t}}
        save()
        print("[colab] Session terminated.")
elif cmd == "ssh":
    script = sys.argv[-1]
    if "ZMD_NPROC=" in script:
        print("ZMD_NPROC=12\\nZMD_ARCH=x86_64\\nMem: 171008 2000 165000 0 2000 166000\\nZMD_DRIVE=0")
    elif "ZMD_BOOTSTRAP_STATUS=" in script:
        print("ZMD_BOOTSTRAP_STATUS=CACHED")
""",
                encoding="utf-8",
            )
            fake_colab.chmod(fake_colab.stat().st_mode | stat.S_IXUSR)

            bins_dir = base / "bins"
            isa_dir = bins_dir / "x86-64"
            isa_dir.mkdir(parents=True, exist_ok=True)
            fp = compute_binary_source_fingerprint()
            for bname in ("router", "endfield-sim", "ip-check", "rewrite-joint-probe"):
                (isa_dir / bname).write_bytes(b"CACHED_BIN")
            atomic_write_json(
                isa_dir / "manifest.json",
                {"binary_fingerprint": fp, "isa_tag": "x86-64"},
            )

            ssh_key = base / "ssh" / "colab_ed25519"
            ssh_key.parent.mkdir(parents=True, exist_ok=True)
            ssh_key.write_text("KEY\n", encoding="utf-8")
            Path(str(ssh_key) + ".pub").write_text(
                "ssh-ed25519 AAAAFake test\n", encoding="utf-8"
            )

            from 重写.colab_fleet import run_subprocess_safe

            def hybrid_runner(cmd: list[str], **kwargs: Any) -> CommandResult:
                if Path(str(cmd[0])).name == "rsync":
                    dst = Path(str(cmd[-1]))
                    if "shard-0" in str(dst) and "--exclude=*.jsonl" in cmd:
                        best_d = dst / "best"
                        best_d.mkdir(parents=True, exist_ok=True)
                        atomic_write_json(
                            best_d / "清单.json",
                            {"施工": [{"种类": "协议核心", "矩形": [20, 0, 9, 9]}]},
                        )
                        atomic_write_json(
                            best_d / "meta.json",
                            {"verified_empty_rect": [64, 0, 6, 6]},
                        )
                    return CommandResult(0, "", "")
                return run_subprocess_safe(cmd, **kwargs)

            fleet_dir = base / "fleet"
            cfg = FleetConfig(
                fleet_id="subproc-victory",
                fleet_dir=fleet_dir,
                num_shards=1,
                pools=parse_pool_specs("A100"),
                sync_interval_s=0.05,
                stop_on_certified=True,
                exclusive_account_cleanup=True,
                colab_bin=fake_colab,
                ssh_key_path=ssh_key,
                bins_cache_dir=bins_dir,
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(
                cfg,
                runner=hybrid_runner,
                sleep_fn=lambda _: None,
                local_certify_fn=lambda m, er, wd: AcceptanceReport(
                    passed=True,
                    static_zero_ok=True,
                    powered_ok=True,
                    empty_rect_ok=True,
                    verified_empty_rect=[64, 0, 6, 6],
                    max_empty_rect=[64, 0, 6, 6],
                    score=(36, 6),
                    joint_ok=True,
                    battery_ok=True,
                    capsule_ok=True,
                ),
                remote_certify_fn=lambda slot, m, er: (
                    True,
                    {"passed": True, "score": [36, 6]},
                ),
            )
            res = orch.run()
            self.assertEqual(res["status"], "STOPPED")
            self.assertIn("CERTIFIED_70X70_TARGET_REACHED", str(res["stop_reason"]))
            self.assertEqual(res["global_best"]["incumbent_L"], [36, 6])
            self.assertEqual(res["teardown"]["active_assignments"], 0)
            self.assertEqual(res["teardown"]["usage_rate_hr"], 0.0)

            # 再插入一个孤儿测试 CLI 一键 `--status` 与 `--stop-all`
            atomic_write_json(
                state_db,
                {
                    "balance": 2498.50,
                    "sessions": {"orphan-late": {"name": "?", "hw": "H100"}},
                },
            )
            buf_status = io.StringIO()
            with redirect_stdout(buf_status):
                rc_st = fleet_main(
                    [
                        "--status",
                        "--fleet-dir",
                        str(fleet_dir),
                        "--colab-bin",
                        str(fake_colab),
                    ]
                )
            self.assertEqual(rc_st, 0)
            st_doc = json.loads(buf_status.getvalue())
            self.assertEqual(st_doc["usage"]["active_assignments"], 1)
            self.assertTrue(st_doc["server_sessions"][0]["is_orphan"])

            buf_stop = io.StringIO()
            with redirect_stdout(buf_stop):
                rc_sp = fleet_main(
                    [
                        "--stop-all",
                        "--fleet-dir",
                        str(fleet_dir),
                        "--colab-bin",
                        str(fake_colab),
                    ]
                )
            self.assertEqual(rc_sp, 0)
            sp_doc = json.loads(buf_stop.getvalue())
            self.assertEqual(sp_doc["active_assignments"], 0)
            self.assertEqual(sp_doc["usage_rate_hr"], 0.0)



    def test_crdt_hub_files_interoperate_directly_with_cutlibrary_witnesshub_and_globalbestsync(
        self,
    ) -> None:
        """端到端契约对齐核验：CrdtHub 产出的 shared_*.jsonl 与 global_best.json 可被 CutLibrary / WitnessHub / GlobalBestSync 零拒收热导入。"""
        from 重写.cuts import CutLibrary
        from 重写.parallel import GlobalBestSync, WitnessHub

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            hub = CrdtHub(base / "hub")

            s0_cuts = base / "s0_cuts.jsonl"
            s0_wits = base / "s0_wits.jsonl"
            c1 = _make_valid_l1_cut_record(4, 4, 3)
            c2 = _make_valid_exact_cut_record(6, 5, 4)
            w1 = _make_witness_record("interop_w1")
            s0_cuts.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in (c1, c2)) + "\n",
                encoding="utf-8",
            )
            s0_wits.write_text(
                json.dumps(w1, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            add_c, rej_c = hub.merge_shard_cuts(0, s0_cuts)
            add_w = hub.merge_shard_witnesses(0, s0_wits)
            self.assertEqual((add_c, rej_c, add_w), (2, 0, 1))

            promoted = hub.try_promote_certified_best(
                shard_id=1,
                score=(196, 14),
                verified_empty_rect=[56, 0, 14, 14],
                manifest={"施工": [{"种类": "协议核心", "矩形": [20, 0, 9, 9]}]},
                contract_q=None,
                report_summary={"dual_certified": True},
                certified_best_dir=base / "cert_best",
            )
            self.assertTrue(promoted)

            # 1) CutLibrary 热导入核验
            lib = CutLibrary(shared_jsonl_path=hub.shared_cuts_path, shard_id=1)
            self.assertEqual(len(lib), 2)
            self.assertIn(c1["id"], lib.rules)
            self.assertIn(c2["id"], lib.rules)

            # 2) WitnessHub 热导入核验
            whub = WitnessHub(shared_jsonl_path=hub.shared_witnesses_path, shard_id=1)
            self.assertEqual(len(whub), 1)
            self.assertEqual(whub.stats["rejected"], 0)
            self.assertIn(w1["id"], whub.records_by_id)

            # 3) GlobalBestSync 热读取核验
            gsync = GlobalBestSync(hub.hub_dir, shard_id=1)
            self.assertEqual(gsync.read_global_best_L(force=True), (196, 14))



    def test_cross_pool_late_v6e1_orphan_adopted_not_killed_and_zero_online_max_cycles_guard(
        self,
    ) -> None:
        """回归 #72/#73 真机场景：v6e1 超时切试 A100(503) 期间异步建成的 V6E1 [?] 必须被优先接管而非误杀，且 0 在线分片绝不空耗 max_cycles。"""
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            clock = {"t": 10.0}
            harness = FakeColabClusterHarness(
                root=base / "h73",
                pool_behaviors={
                    "v6e1": ["503"],
                    "G4": ["503", "503"],
                    "A100": ["503", "503"],
                    "H100": ["503", "503"],
                },
                allow_orphan_adopt=True,
                first_boot_needs_build=False,
            )

            cfg = FleetConfig(
                fleet_id="reg-73",
                exclusive_account_cleanup=True,  # 此用例模拟独占账号，允许接管未署名的分配
                fleet_dir=base / "fleet73",
                case="44",
                scan_widths="34:30",
                num_shards=2,
                pools=parse_pool_specs("v6e1,G4,A100,H100"),
                max_cycles=2,
                sync_interval_s=0.05,
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins73",
                work_tmp_dir=base / "work73",
            )

            sleep_steps = {"n": 0}

            def on_sleep(_s: float) -> None:
                sleep_steps["n"] += 1
                clock["t"] += 50.0
                if sleep_steps["n"] == 1:
                    # 第 1 次离线等待期间仍全池 503（0 分片在线），验证 sync_cycles_completed 必须保持为 0
                    self.assertEqual(orch.sync_cycles_completed, 0)
                elif sleep_steps["n"] == 2:
                    # 第 2 次等待结束后，服务端后台异步建成了 2 台 V6E1 [?] 实例！
                    self.assertEqual(orch.sync_cycles_completed, 0)
                    harness.add_orphan("V6E1")
                    harness.add_orphan("V6E1")

            orch = ColabFleetOrchestrator(
                cfg,
                runner=harness,
                sleep_fn=on_sleep,
                clock_fn=lambda: clock["t"],
            )
            res = orch.run()

            # 验证两台异步 V6E1 [?] 实例均被 Shard 0 和 Shard 1 成功接管（0 台被误杀！）且真正跑满 2 轮在线 CRDT 热同步后退出
            self.assertEqual(res["stop_reason"], "MAX_CYCLES_REACHED(2)")
            self.assertEqual(res["sync_cycles_completed"], 2)
            self.assertEqual(orch.shards[0].pool_id, "v6e1")
            self.assertEqual(orch.shards[1].pool_id, "v6e1")
            self.assertEqual(res["teardown"]["active_assignments"], 0)
            self.assertEqual(len(harness.sessions), 0)

            # 再验证同一轮 allocate_verified_instance_for_shard 内：v6e1 先超时无孤儿 -> 试 A100 返 503 时后台 V6E1 [?] 刚浮现 -> 必须跨池接管而非当作异种孤儿误杀！
            harness_intra = FakeColabClusterHarness(
                root=base / "h_intra",
                pool_behaviors={
                    "v6e1": ["503"],
                    "G4": ["503"],
                    "A100": ["503_with_bg_v6e1_orphan"],
                    "H100": ["503"],
                },
                allow_orphan_adopt=True,
                first_boot_needs_build=False,
            )
            cfg_intra = FleetConfig(
                fleet_id="reg-73-intra",
                exclusive_account_cleanup=True,  # 此用例模拟独占账号，允许接管未署名的分配
                fleet_dir=base / "fleet73_intra",
                num_shards=1,
                pools=parse_pool_specs("v6e1,G4,A100,H100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins73",
                work_tmp_dir=base / "work73_intra",
            )
            orch_intra = ColabFleetOrchestrator(
                cfg_intra, runner=harness_intra, sleep_fn=lambda _: None
            )
            orch_intra.ensure_ssh_key()
            self.assertTrue(
                orch_intra.allocate_verified_instance_for_shard(orch_intra.shards[0])
            )
            self.assertEqual(orch_intra.shards[0].pool_id, "v6e1")
            self.assertTrue(orch_intra.shards[0].online)
            self.assertEqual(len(harness_intra.stopped_targets), 0)



    def test_ssh_and_rsync_http_429_backoff_force_fallback_and_setsid_launch(
        self,
    ) -> None:
        """回归 #77/#78 真机场景：背靠背 colab ssh / rsync 遇单隧道退场延迟 HTTP 429 自动退避重试、末次 --force 兜底，且远端求解器以 setsid 脱离 sshd。"""
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h429",
                pool_behaviors={"L4": ["ok"]},
                first_boot_needs_build=False,
            )
            sleeps_recorded: list[float] = []
            ssh_429_budget = {"left": 2}
            rsync_429_budget = {"left": 4}
            force_seen = {"rsync_force": False, "ssh_force": False}

            def flaky_429_runner(cmd: list[str], **kwargs: Any) -> CommandResult:
                argv = [str(x) for x in cmd]
                prog = Path(argv[0]).name
                if prog != "rsync" and len(argv) > 1 and argv[1] == "ssh":
                    if "--force" in argv:
                        force_seen["ssh_force"] = True
                    elif ssh_429_budget["left"] > 0:
                        ssh_429_budget["left"] -= 1
                        return CommandResult(
                            1,
                            "",
                            "[colab] Already-active SSH session (HTTP 429): another `colab ssh` is connected to this runtime.\n",
                        )
                elif prog == "rsync":
                    e_arg = argv[argv.index("-e") + 1]
                    if "--force" in e_arg:
                        force_seen["rsync_force"] = True
                    elif rsync_429_budget["left"] > 0:
                        rsync_429_budget["left"] -= 1
                        return CommandResult(
                            255,
                            "",
                            "[colab] SSH session limit reached (HTTP 429): 1 of 1 SSH sessions in use on this runtime.\n",
                        )
                return harness(cmd, **kwargs)

            cfg = FleetConfig(
                fleet_id="reg-78-429",
                fleet_dir=base / "fleet429",
                case="44",
                scan_widths="34:30",
                num_shards=1,
                pools=parse_pool_specs("L4"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins429",
                work_tmp_dir=base / "work429",
            )
            orch = ColabFleetOrchestrator(
                cfg,
                runner=flaky_429_runner,
                sleep_fn=lambda s: sleeps_recorded.append(round(float(s), 2)),
            )
            orch.ensure_ssh_key()

            # 1) SSH 前 2 次 429 不带 --force 退避 (2.0s, 3.5s) 后第 3 次成功；Rsync 前 4 次均 429，第 4 次重试自动带 --force 成功！
            online = orch.ensure_shards_provisioned()
            self.assertEqual(online, 1)
            self.assertTrue(orch.shards[0].online)
            self.assertEqual(orch.shards[0].failover_count, 0)
            self.assertFalse(force_seen["ssh_force"])
            self.assertTrue(force_seen["rsync_force"])
            self.assertEqual(sleeps_recorded[:2], [2.0, 3.5])
            self.assertIn(5.0, sleeps_recorded)

            # 2) 校验远端启动脚本包含 setsid nohup bash 脱离 sshd 会话树
            sname = orch.shards[0].session_name
            assert sname is not None
            launched_txt = (
                harness._remote_root(sname)
                / "content"
                / "run"
                / "shard-0"
                / "launched_script.txt"
            ).read_text(encoding="utf-8")
            self.assertIn("setsid nohup bash", launched_txt)


class TestStageBZeroMagicFleetUpgrades(unittest.TestCase):
    def test_219_default_6x6_no_schedule_no_modulo_shards_and_continuous_climbing(
        self,
    ) -> None:
        import 重写.colab_fleet as cf_mod
        from 重写.spec import FacilityPolicy

        # 确认旧 5 档方框调度表与早停面积魔数已彻底删除
        legacy_sched_attr = "_".join(("DEFAULT", "219", "EMPTY", "RECT", "SCHEDULE"))
        legacy_area_attr = "_".join(("target", "empty", "area"))
        self.assertFalse(hasattr(cf_mod, legacy_sched_attr))

        cfg_def = FleetConfig(fleet_id="chk-219", num_shards=6)
        self.assertFalse(hasattr(cfg_def, legacy_area_attr))
        self.assertEqual(cfg_def.empty_rect, "6,6")
        self.assertFalse(cfg_def.stop_on_certified)
        self.assertFalse(cfg_def.exclusive_account_cleanup)
        self.assertEqual(cfg_def.num_shards, 6)
        self.assertEqual(
            cfg_def.allow_product_merge, FacilityPolicy().allow_product_merge
        )

        # CLI 解析核验：默认 stop_on_certified=False，--stop-on-first-certified 显式置 True，--allow/--no-product-merge 透传
        args_default = build_arg_parser().parse_args(["--num-shards", "6"])
        self.assertEqual(args_default.num_shards, 6)
        self.assertFalse(args_default.stop_on_first_certified)
        self.assertFalse(args_default.exclusive_account_cleanup)
        args_stop1 = build_arg_parser().parse_args(
            ["--stop-on-first-certified", "--allow-product-merge"]
        )
        self.assertTrue(args_stop1.stop_on_first_certified)
        self.assertTrue(args_stop1.allow_product_merge)

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"v6e1": ["ok"] * 6},
                first_boot_needs_build=False,
            )
            cfg = FleetConfig(
                fleet_id="climb-fleet",
                fleet_dir=base / "fleet",
                num_shards=6,
                pools=parse_pool_specs("v6e1"),
                allow_product_merge=True,
                max_cycles=2,
                sync_interval_s=0.05,
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(
                cfg,
                runner=harness,
                sleep_fn=lambda _: None,
                local_certify_fn=lambda m, er, wd: AcceptanceReport(
                    passed=True,
                    static_zero_ok=True,
                    powered_ok=True,
                    empty_rect_ok=True,
                    verified_empty_rect=[30, 30, 6, 6],
                    max_empty_rect=[30, 30, 6, 6],
                    score=(36, 6),
                    joint_ok=True,
                    battery_ok=True,
                    capsule_ok=True,
                ),
                remote_certify_fn=lambda slot, m, er: (
                    True,
                    {"passed": True, "score": [36, 6]},
                ),
            )
            # 校验远端命令绝不传静态模除 --num-shards，且包含 --empty-rect 6,6 与 --allow-product-merge
            cmd_s5 = orch.build_remote_solver_command(orch.shards[5], resume=False)
            self.assertNotIn("--num-shards", cmd_s5)
            self.assertIn("--shard-id", cmd_s5)
            self.assertEqual(cmd_s5[cmd_s5.index("--shard-id") + 1], "5")
            self.assertIn("--empty-rect", cmd_s5)
            self.assertEqual(cmd_s5[cmd_s5.index("--empty-rect") + 1], "6,6")
            self.assertIn("--allow-product-merge", cmd_s5)
            self.assertIn("--optimize-empty-rect", cmd_s5)
            self.assertNotIn("--stop-on-first-certified", cmd_s5)
            self.assertNotIn("--mem-gib", cmd_s5)
            self.assertNotIn("--workers", cmd_s5)
            from 重写.colab_fleet import HardwareProbe
            orch.shards[5].hardware = HardwareProbe(
                nproc=16,
                mem_total_mib=int(round(62.8 * 1024)),
                mem_avail_mib=int(round(58.4 * 1024)),
                isa_tag="x86-64-v4",
                avx512f=True,
            )
            cmd_s5_hw = orch.build_remote_solver_command(orch.shards[5], resume=False)
            self.assertIn("--mem-gib", cmd_s5_hw)
            self.assertEqual(cmd_s5_hw[cmd_s5_hw.index("--mem-gib") + 1], "58.4")
            self.assertEqual(cmd_s5_hw[cmd_s5_hw.index("--workers") + 1], "16")
            import ast as _ast
            import 重写.colab_fleet as _cf_mod
            _cf_floats = {
                n.value
                for n in _ast.walk(_ast.parse(Path(_cf_mod.__file__).read_text(encoding="utf-8")))
                if isinstance(n, _ast.Constant) and isinstance(n.value, float)
            }
            self.assertNotIn(0.9, _cf_floats)
            self.assertNotIn(64.0, _cf_floats)
            cfg_stop1 = FleetConfig(
                fleet_id="stop1-chk",
                fleet_dir=base / "fleet_stop1",
                num_shards=1,
                stop_on_certified=True,
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch_stop1 = ColabFleetOrchestrator(cfg_stop1, runner=harness, sleep_fn=lambda _: None)
            cmd_stop1 = orch_stop1.build_remote_solver_command(orch_stop1.shards[0], resume=False)
            self.assertIn("--stop-on-first-certified", cmd_stop1)
            self.assertNotIn("--optimize-empty-rect", cmd_stop1)

            orch.ensure_ssh_key()
            self.assertEqual(orch.ensure_shards_provisioned(), 6)

            # 检验 hub/active_sessions.json 实时登记 6 台在线分片，可直接对接 WorkLeaseBook
            active_doc = json.loads(
                (orch.hub_dir / "active_sessions.json").read_text(encoding="utf-8")
            )
            self.assertEqual(active_doc["online_shards"], [0, 1, 2, 3, 4, 5])

            # 模拟第 1 轮拿到 (36, 6) 首张认证图：默认 stop_on_certified=False 绝不早停，继续跑到 MAX_CYCLES_REACHED(2)
            s0 = orch.shards[0].session_name
            assert s0 is not None
            harness.write_remote_shard_file(
                s0,
                0,
                "best/清单.json",
                json.dumps({"施工": [{"种类": "协议核心", "矩形": [20, 0, 9, 9]}]}),
            )
            orch.sync_all_shards_once()
            self.assertEqual(orch.hub.current_incumbent_L(), (36, 6))
            self.assertIsNone(orch.check_stop_conditions())
            orch.sync_all_shards_once()
            self.assertEqual(orch.check_stop_conditions(), "MAX_CYCLES_REACHED(2)")
            orch.shutdown_all_and_verify_zero(reason="DONE")

    def test_exact_fleet_id_orphan_sweep_never_kills_foreign_zmd_other_sessions(
        self,
    ) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"G4": ["ok"]},
                first_boot_needs_build=False,
            )
            # 启动前已有异集群会话 zmd-other-pre，且运行中途又新增异集群会话 zmd-other-live 及本集群残留会话
            harness.sessions["ep-other-pre"] = ServerSession(
                name="zmd-other-s0-v6e1-0",
                endpoint="ep-other-pre",
                hardware="V6E1",
                shape="Standard",
                variant="TPU",
            )
            cfg = FleetConfig(
                fleet_id="zmd-alpha",
                fleet_dir=base / "fleet_alpha",
                num_shards=1,
                pools=parse_pool_specs("G4"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(cfg, runner=harness, sleep_fn=lambda _: None)
            orch.preexisting_foreign_endpoints = {"ep-other-pre"}
            orch.ensure_ssh_key()
            self.assertEqual(orch.ensure_shards_provisioned(), 1)
            self.assertTrue(
                str(orch.shards[0].session_name).startswith("zmd-alpha-s0-")
            )

            # 运行中途：另一个并行集群新建了 zmd-other-s1-h100-0，同时本集群留下旧残留 zmd-alpha-stale 与 [?] 新孤儿
            harness.sessions["ep-other-live"] = ServerSession(
                name="zmd-other-s1-h100-0",
                endpoint="ep-other-live",
                hardware="H100",
                shape="Standard",
                variant="GPU",
            )
            harness.sessions["ep-alpha-stale"] = ServerSession(
                name="zmd-alpha-s9-g4-0",
                endpoint="ep-alpha-stale",
                hardware="G4",
                shape="Standard",
                variant="GPU",
            )
            orphan_ep = harness.add_orphan("G4")

            swept = orch.sweep_unmanaged_orphans()
            self.assertNotIn("ep-alpha-stale", swept)
            self.assertNotIn(orphan_ep, swept)
            self.assertNotIn("ep-other-pre", swept)
            self.assertNotIn("ep-other-live", swept)
            self.assertIn("ep-other-pre", harness.sessions)
            self.assertIn("ep-other-live", harness.sessions)

            # 本集群停机时同样绝不误杀两个异集群 zmd-other-* 会话
            orch.shutdown_all_and_verify_zero(reason="ALPHA_DONE")
            self.assertIn("ep-other-pre", harness.sessions)
            self.assertIn("ep-other-live", harness.sessions)
            self.assertIn(orphan_ep, harness.sessions)
            self.assertIn("ep-alpha-stale", harness.sessions)
            self.assertEqual(len(harness.sessions), 4)

    def test_consecutive_rsync_failures_probe_ssh_zmd_alive_before_killing_instance(
        self,
    ) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"G4": ["ok"]},
                first_boot_needs_build=False,
            )
            cfg = FleetConfig(
                fleet_id="probe-alive",
                fleet_dir=base / "fleet",
                num_shards=1,
                pools=parse_pool_specs("G4"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(cfg, runner=harness, sleep_fn=lambda _: None)
            orch.ensure_ssh_key()
            self.assertEqual(orch.ensure_shards_provisioned(), 1)
            sname = orch.shards[0].session_name
            assert sname is not None

            # 连续 2 轮 rsync 失败，但 SSH ZMD_ALIVE 仍存活 -> 严禁误杀机器！
            harness.rsync_fail_sessions.add(sname)
            orch.sync_all_shards_once()
            self.assertEqual(orch.shards[0].consecutive_sync_failures, 1)
            self.assertTrue(orch.shards[0].online)

            sync2 = orch.sync_all_shards_once()
            self.assertEqual(orch.shards[0].consecutive_sync_failures, 2)
            self.assertTrue(orch.shards[0].online)
            self.assertEqual(orch.shards[0].failover_count, 0)
            self.assertEqual(sync2["preempted_shards"], [])
            self.assertNotIn(sname, harness.stopped_targets)

            # 当 SSH 探活亦失败时 -> 立即标记丢失并销毁旧实例触发故障转移
            harness.ssh_dead_sessions.add(sname)
            sync3 = orch.sync_all_shards_once()
            self.assertFalse(orch.shards[0].online)
            self.assertEqual(orch.shards[0].failover_count, 1)
            self.assertEqual(sync3["preempted_shards"], [0])
            self.assertIn(sname, harness.stopped_targets)

    def test_avx512_x86_64_v4_bootstrap_flags_cache_isolation_and_tombstone_legacy_cut_sync(
        self,
    ) -> None:
        boot_sh = build_remote_bootstrap_script()
        self.assertIn("avx512f", boot_sh)
        self.assertIn("-march=x86-64-v4", boot_sh)
        self.assertIn("-C target-cpu=x86-64-v4", boot_sh)
        self.assertIn("isa_tag.txt", boot_sh)

        hw_v4 = parse_hardware_probe(
            "ZMD_NPROC=48\nZMD_ARCH=x86_64\n"
            "Mem: 180224 2000 175000 0 2000 176000\nZMD_DRIVE=0\nZMD_AVX512=1\n"
        )
        self.assertTrue(hw_v4.avx512f)
        self.assertEqual(hw_v4.isa_tag, "x86-64-v4")
        hw_base = parse_hardware_probe(
            "ZMD_NPROC=16\nZMD_ARCH=x86_64\n"
            "Mem: 65536 2000 60000 0 2000 61000\nZMD_DRIVE=0\nZMD_AVX512=0\n"
        )
        self.assertFalse(hw_base.avx512f)
        self.assertEqual(hw_base.isa_tag, "x86-64")

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            # Shard 0 分配到 AVX-512 v6e1，Shard 1 分配到无 AVX-512 cpu-hm -> 必须分别编译并隔离缓存在 x86-64-v4/ 与 x86-64/
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"v6e1": ["ok"], "cpu-hm": ["ok"]},
                first_boot_needs_build=True,
                avx512_sessions={"isa-fleet-s0-v6e1-0"},
            )
            bins_cache = base / "bins_iso"
            cfg = FleetConfig(
                fleet_id="isa-fleet",
                fleet_dir=base / "fleet",
                num_shards=2,
                pools=parse_pool_specs("v6e1,cpu-hm"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=bins_cache,
                work_tmp_dir=base / "work",
            )
            orch = ColabFleetOrchestrator(cfg, runner=harness, sleep_fn=lambda _: None)
            orch.ensure_ssh_key()
            self.assertEqual(orch.ensure_shards_provisioned(), 2)
            self.assertEqual(orch.shards[0].hardware.isa_tag, "x86-64-v4")
            self.assertEqual(orch.shards[1].hardware.isa_tag, "x86-64")
            self.assertEqual(orch.shards[0].bootstrap_mode, "BUILT")
            self.assertEqual(orch.shards[1].bootstrap_mode, "BUILT")

            m_v4 = json.loads(
                (bins_cache / "x86-64-v4" / "manifest.json").read_text(encoding="utf-8")
            )
            m_v1 = json.loads(
                (bins_cache / "x86-64" / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(m_v4["isa_tag"], "x86-64-v4")
            self.assertEqual(m_v1["isa_tag"], "x86-64")
            self.assertIn(
                b"x86-64-v4",
                (bins_cache / "x86-64-v4" / "router").read_bytes(),
            )
            self.assertNotIn(
                b"x86-64-v4",
                (bins_cache / "x86-64" / "router").read_bytes(),
            )

            # 验证 CrdtHub 同时接纳历史 4 元组旧割与 WitnessHub tombstone 墓碑记录
            from 重写.parallel import WitnessHub

            s0 = orch.shards[0].session_name
            s1 = orch.shards[1].session_name
            assert s0 is not None and s1 is not None
            legacy_4tuple_rule = {
                "kind": "L1",
                "static_only": True,
                "w": 5,
                "h": 6,
                "fixture": {"walls": [["下", 1, "", 5]], "core": None, "reserves": []},
                "shapes": [0, 1, 0],
            }
            legacy_rec = {
                "id": canonical_digest(legacy_4tuple_rule),
                "kind": "L1",
                "rule": legacy_4tuple_rule,
                "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "old"},
            }
            w_bad = _make_witness_record("bad_jam")
            tomb_rec = {
                "kind": "tombstone",
                "target_id": w_bad["id"],
                "reason": "joint_probe_jammed",
                "coords": [[15, 15, 3, 3]],
                "id": canonical_digest({"kind": "tombstone", "target_id": w_bad["id"]}),
            }
            harness.write_remote_shard_file(
                s0, 0, "cuts.jsonl", json.dumps(legacy_rec, ensure_ascii=False) + "\n"
            )
            harness.write_remote_shard_file(
                s0, 0, "witnesses.jsonl", json.dumps(w_bad, ensure_ascii=False) + "\n"
            )
            orch.sync_all_shards_once()
            self.assertEqual(len(orch.hub.seen_cut_ids), 1)

            # Shard 1 发出针对 w_bad 的 tombstone 墓碑记录 -> Hub 合并并推送后，新 WitnessHub 导入后 0 残留该坏见证！
            harness.write_remote_shard_file(
                s1, 1, "witnesses.jsonl", json.dumps(tomb_rec, ensure_ascii=False) + "\n"
            )
            sync_tomb = orch.sync_all_shards_once()
            self.assertEqual(sync_tomb["witnesses_added"], 1)
            self.assertIn(w_bad["id"], orch.hub.tombstoned_witness_ids)

            whub = WitnessHub(shared_jsonl_path=orch.hub.shared_witnesses_path)
            self.assertIn(w_bad["id"], whub.tombstoned_ids)
            self.assertNotIn(w_bad["id"], whub.records_by_id)
            orch.shutdown_all_and_verify_zero(reason="ISA_TEST_DONE")

    def test_zero_downtime_hot_adoption_pushes_updated_bundle_without_colab_stop(
        self,
    ) -> None:
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            harness = FakeColabClusterHarness(
                root=base / "h",
                pool_behaviors={"v6e1": ["ok"], "G4": ["ok"]},
                first_boot_needs_build=True,
                default_avx512=True,
            )
            fleet_dir = base / "fleet_prod"
            cfg1 = FleetConfig(
                fleet_id="zmd-219-prod",
                fleet_dir=fleet_dir,
                num_shards=2,
                pools=parse_pool_specs("v6e1,G4,H100"),
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch1 = ColabFleetOrchestrator(cfg1, runner=harness, sleep_fn=lambda _: None)
            orch1.ensure_ssh_key()
            self.assertEqual(orch1.ensure_shards_provisioned(), 2)
            orch1.save_fleet_state(status="RUNNING")

            s0_name = orch1.shards[0].session_name
            s1_name = orch1.shards[1].session_name
            assert s0_name is not None and s1_name is not None
            self.assertEqual(harness.stopped_targets, [])

            # 模拟远端跑在旧源码指纹上且产出了新割，守护进程经 SIGKILL 无停机重启热切换
            for sname in (s0_name, s1_name):
                fp_p = harness._remote_root(sname) / "content" / "zmd_repo" / ".zmd_bundle_fingerprint"
                fp_p.parent.mkdir(parents=True, exist_ok=True)
                fp_p.write_text("old_stale_bundle_fp_0000\n", encoding="utf-8")
            cut_hot = _make_valid_l1_cut_record(4, 4, 3)
            harness.write_remote_shard_file(
                s0_name, 0, "cuts.jsonl", json.dumps(cut_hot, ensure_ascii=False) + "\n"
            )
            # 名字相似但没有归属记录的实例也必须保留。
            harness.sessions["ep-unmanaged-stale"] = ServerSession(
                name="zmd-219-prod-s99-g4-0",
                endpoint="ep-unmanaged-stale",
                hardware="G4",
                shape="Standard",
                variant="GPU",
            )

            cfg2 = FleetConfig(
                fleet_id="zmd-219-prod",
                fleet_dir=fleet_dir,
                num_shards=2,
                pools=parse_pool_specs("v6e1,G4,H100"),
                max_hours=24.0,
                max_cu_spend=500.0,
                colab_bin=base / "fake-colab",
                ssh_key_path=base / "key" / "ed25519",
                bins_cache_dir=base / "bins",
                work_tmp_dir=base / "work",
            )
            orch2 = ColabFleetOrchestrator(cfg2, runner=harness, sleep_fn=lambda _: None)
            adopted = orch2.adopt_existing_online_shards()
            self.assertEqual(adopted, 2)
            self.assertTrue(orch2.shards[0].online)
            self.assertTrue(orch2.shards[1].online)
            self.assertEqual(orch2.shards[0].session_name, s0_name)
            self.assertEqual(orch2.shards[1].session_name, s1_name)
            # 0 次 colab stop 作用于在线的 v6e1 与 G4！
            self.assertEqual(harness.stopped_targets, [])

            # 验证旧产出的永久割已先增量回拉进 hub，远端源码已热更新且 solver 以 --resume 重启至 round=2
            self.assertIn(cut_hot["id"], orch2.hub.seen_cut_ids)
            new_fp = str(orch2.bundle_meta["bundle_fingerprint"])
            self.assertEqual(len(new_fp), 24)
            for idx, sname in enumerate((s0_name, s1_name)):
                fp_after = (
                    harness._remote_root(sname)
                    / "content"
                    / "zmd_repo"
                    / ".zmd_bundle_fingerprint"
                ).read_text(encoding="utf-8").strip()
                self.assertEqual(fp_after, new_fp)
                self.assertEqual(orch2.shards[idx].solver_round, 2)
                launched_txt = (
                    harness._remote_root(sname)
                    / "content"
                    / "run"
                    / f"shard-{idx}"
                    / "launched_script.txt"
                ).read_text(encoding="utf-8")
                self.assertIn("--resume", launched_txt)

            swept = orch2.sweep_unmanaged_orphans()
            self.assertEqual(swept, [])
            self.assertNotIn(s0_name, harness.stopped_targets)
            self.assertNotIn(s1_name, harness.stopped_targets)
            self.assertIn("ep-unmanaged-stale", harness.sessions)
            self.assertEqual(len(harness.sessions), 3)

            # 二次无代码变更热接管：远端指纹一致且 solver.pid 存活 -> 0 重启、0 colab stop！
            orch2.save_fleet_state(status="RUNNING")
            harness.stopped_targets.clear()
            orch3 = ColabFleetOrchestrator(cfg2, runner=harness, sleep_fn=lambda _: None)
            self.assertEqual(orch3.adopt_existing_online_shards(), 2)
            self.assertEqual(harness.stopped_targets, [])
            self.assertEqual(orch3.shards[0].solver_round, 2)
            self.assertEqual(orch3.shards[1].solver_round, 2)

if __name__ == "__main__":
    unittest.main()
