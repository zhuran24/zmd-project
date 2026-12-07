import unittest
from unittest.mock import patch
from tempfile import mkdtemp
from pathlib import Path
from time import monotonic
from common_u import RUN, OK, output, sections, count, validate_contract, read, pole_coords, SIDES
from physical_u import exact, prove, basic_rule, certify_leaf, assemble_real, cycles
from regions_u import pinned
from split_u import leaf_kind


def port(side, io, item, slot=None):
    row = dict(边=side, 向=io, 货=item, 速=20)
    if slot is not None:
        row["格"] = slot
    return row


def contract(frame, spec, ports):
    return dict(版本=1, 框=frame, 规格=spec, 过界带=ports)


class Unshackled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = RUN / "单测"
        root.mkdir(exist_ok=True)
        cls.root = Path(mkdtemp(dir=root))

    def physical(self, q, name, seg=None, poles=(), required=()):
        validate_contract(q)
        seg = sections(q) if seg is None else seg
        result, r = exact(q, seg, "self", monotonic() + 10, 73, poles, required)
        self.assertIn(r["status"], OK)
        return certify_leaf(q, seg, result, poles, self.root / name)

    def test_core_two(self):
        import os

        for n, seed in ((1, 73), (2, 73), (2, 109)):
            q = contract(
                [18, 22, 17, 11], {"碎源矿": n}, [port("右", "出", "源石粉末") for _ in range(n)]
            )
            q["核心"] = dict(
                位置=[19, 23], 出矿轴="左右", 出矿=[dict(矿="源矿", 数=n, 边="右")], 收货=[]
            )
            validate_contract(q)
            candidate, rec = exact(q, sections(q), "self", monotonic() + 12, seed)
            self.assertIn(rec["status"], OK)
            self.assertEqual(rec["workers"], min(3, len(os.sched_getaffinity(0))))
            seen = certify_leaf(q, sections(q), candidate, [], self.root / f"核心混装{n}-{seed}")
            self.assertEqual(sum(r["种类"][0] == "制造" for r in seen["施工清单"]["施工"]), n)
            self.assertTrue(seen["静态检查"]["通过"])

    def test_full_factory_core_ports_and_small_machines(self):
        from common_u import cases, demand_rows

        core = dict(dict(cases())["丙70x70"]["核心"], 位置=[22, 22], 出矿轴="左右")
        for n, seed in ((1, 73), (2, 73), (2, 109)):
            q = contract([20, 20, 19, 13], {"碎源矿": n}, [])
            q["核心"] = core
            for j, slot in enumerate((3, 6, 9)):
                q["过界带"] += [
                    port("左", "出", "源矿", slot),
                    port("右", "出", "源石粉末" if j < n else "源矿", slot),
                ]
            for j, (item, rate) in enumerate(demand_rows(core["收货"])):
                q["过界带"].append(
                    dict(边="上" if j < 3 else "下", 向="进", 货=item, 速=rate, 格=(3, 6, 9)[j % 3])
                )
            validate_contract(q)
            candidate, rec = exact(q, sections(q), "self", monotonic() + 12, seed)
            self.assertIn(rec["status"], OK)
            seen = certify_leaf(q, sections(q), candidate, [], self.root / f"六出六收{n}-{seed}")
            self.assertEqual(len(seen["实际格位"]), 12)
            self.assertEqual(sum(v["种类"][0] == "制造" for v in seen["施工清单"]["施工"]), n)

    def test_variable_cuts_and_inventory(self):
        from split_u import LeafAllocation
        from common_u import solve

        p = contract(
            [16, 20, 24, 10],
            {"碎源矿": 4},
            [
                port(s, io, t)
                for _ in range(4)
                for s, io, t in [("左", "进", "源矿"), ("右", "出", "源石粉末")]
            ],
        )
        joint = LeafAllocation(p, sections(p), 2, "A2")
        self.assertEqual(len(joint.layout.cuts), 1)
        cut = joint.layout.cuts[0]
        # A single topology and inventory/flow model accepts distinct exact positions.
        for position in (7, 17):
            clone = joint.m.clone()
            clone.add(cut == position)
            clone.add(joint.counts[0]["碎源矿"] == 2)
            solver, status = solve(clone, monotonic() + 2, 73, 1)
            self.assertIn(status, OK)
            plan = joint.plan(solver)
            self.assertEqual(plan["blocks"][0]["框"][2], position)
            self.assertEqual(plan["cross"], 4)
            # Verify the same minimum free percentage used in the earlier batch.
            slack = []
            for q in plan["blocks"]:
                area = q["框"][2] * q["框"][3]
                slack.append((area - 9 * count(q) - len(q["过界带"])) * 100 // area)
            self.assertEqual(plan["floor"], min(slack))

    def test_narrow_frame_admission(self):
        for frame, spec, n in [
            ([0, 0, 3, 18], "砂叶整圈种植", 2),
            ([0, 0, 6, 10], "砂叶整圈种植", 2),
            ([0, 0, 9, 11], "砂叶整圈种植", 2),
            ([0, 0, 3, 20], "电池封装", 2),
        ]:
            # 9x11 has sufficient tangential room for two squares with side landings.
            q = contract(frame, {spec: n}, [])
            if frame[2:] == [9, 11]:
                self.assertEqual(leaf_kind(q), "制造")
            else:
                with self.assertRaises(ValueError, msg=str(frame)):
                    leaf_kind(q)
        with self.assertRaises(ValueError):
            leaf_kind(contract([0, 0, 20, 20], {"碎源矿": 5, "电池封装": 2}, []))

    def test_joint_filters_before_decode_and_reuses_proven_guard(self):
        from split_u import LeafAllocation
        from common_u import solve, recipes

        for spec, width, height in (
            ("砂叶整圈种植", 3, 18),
            ("砂叶整圈种植", 6, 10),
            ("研细荞半载", 3, 20),
        ):
            parent = contract([15, 18, 26, height], {spec: 4}, [])
            ins, outs = recipes(parent)
            for side, io, tags in (("左", "进", ins[spec]), ("右", "出", outs[spec])):
                for (item, rate), num in tags.items():
                    parent["过界带"].extend(
                        dict(边=side, 向=io, 货=item, 速=rate) for _ in range(4 * num)
                    )
            a = LeafAllocation(parent, sections(parent), 2, "A2")
            for w, expect in ((width, False), (13, True)):
                clone = a.m.clone()
                clone.add(a.layout.cuts[0] == w)
                clone.add(a.counts[0][spec] == 2)
                solver, st = solve(clone, monotonic() + 2, 73)
                if not expect:
                    self.assertEqual(st, "INFEASIBLE")
                else:
                    self.assertIn(st, OK)
                    leaf = a.plan(solver)["blocks"][0]
            # Replay the installation guard on a known row. A real proof is
            # required by the caller; this synthetic guard exercises propagation.
            b = LeafAllocation(parent, sections(parent), 2, "A2", [dict(basic_rule(leaf), q=leaf)])
            b.m.add(b.counts[0][spec] == 2)
            for side, io, item, rate, n in basic_rule(leaf)["face"]:
                b.m.add(sum(b.ports[0][(item, rate), SIDES.index(side), io]) == n)
            b.m.add(sum(sum(v) for v in b.ports[0].values()) == len(leaf["过界带"]))
            same = b.m.clone()
            same.add(b.layout.cuts[0] == 13)
            self.assertEqual(solve(same, monotonic() + 2, 73)[1], "INFEASIBLE")
            solver, st = solve(b.m, monotonic() + 2, 73)
            self.assertIn(st, OK)
            self.assertNotEqual(solver.value(b.layout.cuts[0]), 13)

    def test_macro_cannot_deliver_core_flush_to_a_leaf(self):
        from common_u import Upper, cases, solve
        from upper_u import project_core

        parent = dict(cases())["丙70x70"]
        a = Upper(parent, 6, 40, "A1")
        project_core(a)
        X, Y, _, owners = a.fixtures["核心"]
        for i, (x, y, u, v) in enumerate(a.g.bounds):
            for bad in (X == x, Y == y, X + 9 == u, Y + 9 == v):
                m = a.m.clone()
                m.add(owners[i] == 1)
                m.add(bad)
                self.assertEqual(solve(m, monotonic() + 1, 73)[1], "INFEASIBLE")

    def test_corridor(self):
        pins = [
            port(s, io, item, t)
            for item, t in [("源矿", 1), ("蓝铁矿", 4)]
            for s, io in [("左", "进"), ("右", "出"), ("上", "进"), ("下", "出")]
        ]
        q = contract([24, 24, 6, 6], {}, pins)
        self.assertEqual(leaf_kind(q), "走廊")
        s = self.physical(q, "走廊")
        self.assertEqual(len(s["线路"]), 4)
        self.assertFalse(pole_coords(s))
        with self.assertRaises(ValueError):
            leaf_kind(dict(q, 过界带=[]))

    def test_power_transfer_and_seam(self):
        a = contract(
            [17, 20, 8, 6],
            {"炼蓝铁块": 2},
            [
                port(s, d, t)
                for _ in range(2)
                for s, d, t in [("左", "进", "蓝铁矿"), ("右", "出", "蓝铁块")]
            ],
        )
        b = contract(
            [25, 20, 4, 6],
            {"碎蓝铁块": 2},
            [
                port(s, d, t)
                for _ in range(2)
                for s, d, t in [("左", "进", "蓝铁块"), ("右", "出", "蓝铁粉末")]
            ],
        )
        sa, sb = sections(a), sections(b)
        for r in sb:
            r["peer"] = 0 if r["side"] == "左" else None
        _, no = exact(b, sb, "self", monotonic() + 8, 19)
        self.assertEqual(no["status"], "INFEASIBLE")
        c, yes = exact(b, sb, "outside", monotonic() + 8, 19)
        self.assertIn(yes["status"], OK)
        self.assertIsNone(prove(b, sb, [no, yes], monotonic() + 8, 19))
        sa = [
            dict(r, n=1, slots=[t]) for r in sa for t in ((1, 5) if r["side"] == "左" else (0, 4))
        ]
        A = self.physical(a, "供方", sa, required=[(22, 22)])
        aligned = pinned(dict(blocks=[a, b], segments=[sa, sb]), 1, {0: A})
        self.assertIn((22, 22), pole_coords(A))
        B = self.physical(b, "受方", aligned, [(22, 22)])
        self.assertFalse(pole_coords(B))
        parent = contract(
            [17, 20, 12, 6],
            dict(a["规格"], **b["规格"]),
            [r for r in a["过界带"] if r["边"] == "左"]
            + [r for r in b["过界带"] if r["边"] == "右"],
        )
        self.assertFalse(cycles([a, b], [A, B]))
        whole = assemble_real(parent, [a, b], [A, B], self.root / "双块")
        self.assertEqual(pole_coords(whole), pole_coords(A))
        self.assertEqual(len(read(self.root / "双块/接缝.json")), 2)

    def test_cross_macro_realigns_only_border_leaf(self):
        from experiment import combine

        goods = ("蓝铁矿", "源矿")

        def rectangular(x, w):
            return contract(
                [x, 24, w, 7],
                {},
                [port(s, io, g) for s, io in (("左", "进"), ("右", "出")) for g in goods],
            )

        parent = rectangular(18, 20)
        macros = [rectangular(18, 10), rectangular(28, 10)]
        root_segments = [sections(q) for q in macros]
        snapshots = []
        for i, macro in enumerate(macros):
            folder = self.root / f"跨区{i}"
            qs = [rectangular(18 + 10 * i + 5 * j, 5) for j in range(2)]
            sub = dict(blocks=qs, segments=[sections(q) for q in qs], cross=2)
            known = []
            for j, q in enumerate(qs):
                seg = sub["segments"][j]
                trial = []
                for r in seg:
                    internal = (j == 0 and r["side"] == "右") or (j == 1 and r["side"] == "左")
                    r["peer"] = 1 - j if internal else None
                    r["outer"] = (
                        None
                        if internal
                        else next(
                            k
                            for k, v in enumerate(root_segments[i])
                            if all(v[f] == r[f] for f in ("side", "io", "item", "rate"))
                        )
                    )
                    # Accept two independently testable macro maps with different seams.
                    slot = (1 if r["item"] == goods[0] else 4) + i
                    trial.append(dict(r, slots=[slot]))
                known.append(self.physical(q, f"跨区{i}/叶{j}", trial))
            for r in root_segments[i]:
                r["peer"] = 1 - i if r["side"] == ("右", "左")[i] else None
            output(folder / "分法.json", sub)
            output(folder / "定稿叶.json", known)
            assemble_real(macro, qs, known, folder / "对口/大区")
            snapshots.append(dict(path=str(folder.relative_to(RUN))))
        merged, notes = combine(
            parent,
            dict(blocks=macros, segments=root_segments),
            snapshots,
            monotonic() + 15,
            73,
            self.root / "跨区合拢",
        )
        self.assertIsNotNone(merged, notes)
        rebuilt = [x.parent.name for x in (self.root / "跨区合拢").rglob("sealed.json")]
        self.assertTrue(rebuilt)
        self.assertTrue(all(x.endswith("叶0") for x in rebuilt), rebuilt)

    def test_cut_requires_two_proofs(self):
        q = contract(
            [25, 20, 3, 6],
            {"碎蓝铁块": 2},
            [
                port(s, d, t)
                for _ in range(2)
                for s, d, t in [("左", "进", "蓝铁块"), ("右", "出", "蓝铁粉末")]
            ],
        )
        seg = sections(q)
        records = [exact(q, seg, mode, monotonic() + 4, 31)[1] for mode in ("self", "outside")]
        self.assertEqual([r["status"] for r in records], ["INFEASIBLE"] * 2)
        for state in ("FEASIBLE", "UNKNOWN"):
            self.assertIsNone(
                prove(q, seg, [records[0], dict(records[1], status=state)], monotonic() + 4, 31)
            )
        for status in ("UNKNOWN", "OPTIMAL"):
            with patch("physical_u.exact", return_value=(None, dict(status=status, mode="free"))):
                self.assertIsNone(prove(q, seg, records.copy(), monotonic() + 4, 31))
        rule = prove(q, seg, records, monotonic() + 4, 31)
        self.assertEqual(rule["fixed"], basic_rule(q)["fixed"])
        self.assertEqual(records[-1]["mode"], "free")


if __name__ == "__main__":
    unittest.main()
