"""模拟集群检查。会话、远端文件和命令返回值全部在临时目录内构造。"""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from 重写 import colab_fleet as cf
from 重写.accept import AcceptanceReport, safe_tmpdir
from 重写.parallel import WorkLeaseBook
from 重写.tests.test_colab_fleet import FakeColabClusterHarness


class TestFleetIsolation(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory(dir=safe_tmpdir())
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.cli = self.root / "fake-colab"
        self.cli.write_text(
            '#!/bin/sh\ncase "$1" in\n'
            "sessions) echo '[fleet-s0-g4-0] example | Hardware: G4 | Shape: Standard | Variant: GPU';;\n"
            "usage) printf '%s\\n' 'Current balance: 100 compute units' 'Usage rate: 6.0/hr' 'Active assignments: 1';;\n"
            "*) exit 1;;\nesac\n"
        )
        self.cli.chmod(0o700)
        self.harness = FakeColabClusterHarness(
            root=self.root / "sim",
            pool_behaviors={"G4": ["ok", "ok"]},
            first_boot_needs_build=False,
        )
        self.cfg = cf.FleetConfig(
            fleet_id="fleet",
            fleet_dir=self.root / "run",
            pools=cf.parse_pool_specs("G4"),
            num_shards=2,
            bootstrap_only=True,
            colab_bin=self.cli,
            ssh_key_path=self.root / "dummy",
            bins_cache_dir=self.root / "bins",
            work_tmp_dir=self.root / "work",
        )

    def test_status_never_initializes_or_repairs_hub(self):
        hub = self.cfg.fleet_dir / "hub"
        hub.mkdir(parents=True)
        live = hub / "active_sessions.json"
        before = json.dumps({"online_shards": [0]})
        live.write_text(before)
        partial = hub / "shared_witnesses.jsonl"
        partial.write_text('{"id":')
        output = io.StringIO()
        with redirect_stdout(output):
            rc = cf.main(
                [
                    "--status",
                    "--fleet-dir",
                    str(self.cfg.fleet_dir),
                    "--colab-bin",
                    str(self.cli),
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(output.getvalue())["usage"]["active_assignments"], 1)
        self.assertEqual(live.read_text(), before)
        self.assertEqual(partial.read_text(), '{"id":')
        self.assertFalse((hub / "shared_cuts.jsonl").exists())

    def test_bootstrap_preserves_foreign_and_preexisting_orphan(self):
        h = self.harness
        orphan = h.add_orphan("H100")
        h.sessions["sibling"] = cf.ServerSession(
            "fleet-other-s0-g4-0", "sibling", "G4", "Standard", "GPU"
        )
        orch = cf.ColabFleetOrchestrator(
            self.cfg, runner=h, sleep_fn=lambda _: None, adopt_orphan_fn=lambda *_: False
        )
        orch.run()
        self.assertEqual(set(h.sessions), {orphan, "sibling"})

    def test_cannot_confirm_shutdown_when_queries_fail(self):
        def offline(*args, **kw):
            return cf.CommandResult(1, "", "offline")

        orch = cf.ColabFleetOrchestrator(self.cfg, runner=offline, sleep_fn=lambda _: None)
        report = orch.shutdown_all_and_verify_zero()
        self.assertNotEqual(json.loads(orch.state_path.read_text())["status"], "STOPPED")
        self.assertFalse(report["verified"])

    def test_initial_query_failure_does_not_confer_ownership(self):
        orphan = self.harness.add_orphan("H100")
        errors = [cf.CommandResult(1, "", "simulated query failure")]

        def runner(argv, **kw):
            if "sessions" in argv and errors:
                return errors.pop()
            return self.harness(argv, **kw)

        orch = cf.ColabFleetOrchestrator(self.cfg, runner=runner, sleep_fn=lambda _: None)
        with self.assertRaises(RuntimeError):
            orch.run()
        self.assertIn(orphan, self.harness.sessions)
        self.assertEqual(self.harness.stopped_targets, [])

    def test_dual_verification_retries_same_manifest(self):
        calls = []

        def verify(*args):
            calls.append(1)
            return len(calls) > 1, {}

        def accept(*args):
            return AcceptanceReport(
                passed=True, score=(64, 8), verified_empty_rect=[0, 0, 8, 8]
            )

        orch = cf.ColabFleetOrchestrator(
            self.cfg, runner=self.harness, remote_certify_fn=verify, local_certify_fn=accept
        )
        slot = orch.shards[0]
        (slot.local_dir / "best").mkdir()
        (slot.local_dir / "best" / "清单.json").write_text(
            json.dumps({"施工": [{"case": "offline"}]})
        )
        self.assertFalse(orch._inspect_and_certify_shard_best(slot))
        self.assertTrue(orch._inspect_and_certify_shard_best(slot))

    def test_replicated_hubs_assign_only_one_owner(self):
        orch = cf.ColabFleetOrchestrator(self.cfg, runner=self.harness, sleep_fn=lambda _: None)
        orch.ensure_ssh_key()
        self.assertEqual(orch.ensure_shards_provisioned(), 2)
        for s in orch.shards:
            self.assertTrue(orch.push_hub_to_shard(s))
        books = [
            WorkLeaseBook(self.harness.read_remote_hub_file(s.session_name, "."))
            for s in orch.shards
        ]
        owners = set()
        for i in range(12):
            claimed = [
                idx
                for idx, book in enumerate(books)
                if book.try_acquire(str(i), f"shard{idx}-main")
            ]
            self.assertEqual(len(claimed), 1)
            owners.update(claimed)
        self.assertEqual(owners, {0, 1})

    def test_obsolete_proof_does_not_mask_reproved_cut(self):
        from 重写 import cuts

        old = Path(__file__).with_name("fixtures") / "superseded.jsonl"
        record = json.loads(old.read_text().splitlines()[0])
        record["rule"]["w"] = 3
        record["id"] = cuts.canonical_digest(record["rule"])
        self.assertTrue(cuts.cold_reverify_rule(record["rule"], timeout_s=3))
        historical = self.root / "shared_cuts.jsonl"
        historical.write_text(json.dumps(record) + "\n")
        hub = cf.CrdtHub(self.root)
        self.assertNotIn(record["id"], hub.seen_cut_ids)

        shard = self.root / "cuts.jsonl"
        shard.write_bytes(historical.read_bytes())
        self.assertEqual(hub.merge_shard_cuts(0, shard)[0], 0)
        record["evidence"]["proof_version"] = cuts.PROOF_VERSION
        with shard.open("a") as f:
            f.write(json.dumps(record) + "\n")
        self.assertEqual(hub.merge_shard_cuts(0, shard), (1, 0))
        self.assertIn(record["id"], hub.seen_cut_ids)
        lib = cuts.CutLibrary(shared_jsonl_path=historical)
        self.addCleanup(lib.close)
        self.assertIn(record["id"], lib.rules)

    def test_replaced_worker_cannot_finalize_the_new_lease(self):
        book = WorkLeaseBook(self.root)
        self.assertTrue(book.try_acquire("unit", "shard0-old"))
        book.release("unit", owner="shard0-old")
        self.assertTrue(book.try_acquire("unit", "shard0-new"))
        book.mark_completed("unit", "shard0-old", "INFEASIBLE", proven_infeasible=True)
        book.release("unit", owner="shard0-new")
        self.assertTrue(book.try_acquire("unit", "shard0-next"))

    def test_unassigned_slot_cannot_bypass_replicated_hub(self):
        (self.root / "active_sessions.json").write_text(json.dumps({"lease_slots": [0, 1]}))
        book = WorkLeaseBook(self.root)
        self.assertFalse(book.try_acquire("unit", "shard2-main"))
        self.assertFalse(book.try_acquire("unit", "unassigned"))

    def test_late_replica_must_consult_the_current_assignment(self):
        first, second = self.root / "a", self.root / "b"
        books = [WorkLeaseBook(p) for p in (first, second)]
        for p in (first, second):
            (p / "active_sessions.json").write_text('{"lease_slots":[0,1]}')
        for key in ("example1", "example2"):
            owners = [i for i, book in enumerate(books) if book.try_acquire(key, f"shard{i}-x")]
            self.assertEqual(len(owners), 1)

    def test_runtime_split_follows_hardware_after_reassignment(self):
        args = cf.build_arg_parser().parse_args(["--pool-lanes", "v6e1=2,g4=4"])
        self.cfg.pool_lanes = args.pool_lanes
        owner = cf.ColabFleetOrchestrator(self.cfg, runner=self.harness)
        slot = owner.shards[0]
        for pool_id, count, expected in (("v6e1", 44, 2), ("G4", 48, 4), ("H100", 48, None)):
            slot.pool_id = pool_id
            slot.hardware = cf.HardwareProbe(count, 176000, 165000)
            cmd = owner.build_remote_solver_command(slot, resume=False)
            self.assertEqual(cmd[cmd.index("--total-workers") + 1], str(count))
            if expected is None:
                self.assertNotIn("--portfolio-lanes", cmd)
            else:
                self.assertEqual(cmd[cmd.index("--portfolio-lanes") + 1], str(expected))

    def test_invalid_pool_split_never_allocates(self):
        import argparse

        for value in ("", "G4=0", "unknown=2", "G4=2,g4=3", "v6e1=two", "G4"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                cf.parse_pool_lanes(value)

    def test_remote_probe_is_independent_of_single_thread_math_settings(self):
        import os

        available = sorted(os.sched_getaffinity(0))
        if len(available) < 2:
            self.skipTest("需要两个可用逻辑核")
        processors = ",".join(map(str, available[:2]))

        def run_probe(argv, **kwargs):
            self.assertIn("ZMD_NPROC=", argv[-1])
            return cf.run_subprocess_safe(
                ["taskset", "-c", processors, "bash", "-c", argv[-1]],
                env=dict(os.environ, OMP_NUM_THREADS="1", OMP_THREAD_LIMIT="1"),
            )

        orchestrator = cf.ColabFleetOrchestrator(self.cfg, runner=run_probe)
        pool = cf.parse_pool_specs("G4", min_ram_override_gib=0.5)[0]
        self.assertEqual(orchestrator.verify_remote_hardware("standin", pool).nproc, 2)
