"""按完整合同查三态叶表，并保留每次取表的来源与目标。"""

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from unittest.mock import patch

from shared import key, lines, model_key, read, record
import leaf
from leaf import FIELDS, SIDES, edge, normalized, translate
import native_leaf


NATIVE_SHARE = 0.40
NATIVE_LIMIT = 3
STATES = {"摆出", "证无解", "没结论"}


def contract(q, segments):
    band = tuple(sorted(tuple(row) for row in segments))
    forced = normalized(native_leaf.force_full_segments(normalized(q), band))
    return forced, band, model_key(forced, band)


def matches(q, band, witness):
    actual = witness["实际格位"]
    layout = [tuple(row[field] for field in FIELDS) for row in actual]
    required = [tuple(row[field] for field in FIELDS[:4]) for row in q["过界带"]]
    if Counter(row[:4] for row in layout) != Counter(required):
        return False
    fixed = Counter(tuple(row[field] for field in FIELDS) for row in q["过界带"] if "格" in row)
    if fixed - Counter(layout) or len({(row[0], row[4]) for row in layout}) != len(layout):
        return False
    for side, _, _, _, slot in layout:
        if side not in SIDES or not 0 <= slot < q["框"][2 + int(side in "左右")]:
            return False
    if any(tuple(row["位置"]) != edge(q["框"], row["边"], row["格"]) for row in actual):
        return False
    return all(
        sum(row[:3] == (side, io, item) and lo <= row[4] <= hi for row in layout) == amount
        for side, io, item, lo, hi, amount in band
    )


class CallLog:
    """为原求解器的逐次调用补上案件内来源与实际模型条件。"""

    def __init__(self, table, path, q, conditions, purpose, seconds):
        self.table, self.path, self.q, self.conditions = table, path, q, conditions
        self.purpose = purpose
        self.seconds = seconds

    @property
    def parent(self):
        return self.path.parent

    def open(self, mode):
        if mode != "a":
            raise ValueError("叶调用日志按次追加")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *details):
        pass

    def write(self, string):
        event = json.loads(string)
        status = event["结果"]
        row = self.table.evidence(self.q, self.conditions, event["记录"], status)
        basis = "求解器原表" if event["复用"] else "实问"
        if event["阶段"] == "求可行" and not event["复用"]:
            event["精确时限"] = self.seconds
        entry = {**event, **row, "依据": basis, "框": self.q["框"], "用途": self.purpose}
        record(self.path, entry)
        self.table.observe_timeout(entry)


@dataclass
class Timeout:
    max_seconds: float = 0.0
    tries: int = 0


class LeafTable:
    def __init__(self, case):
        self.case = Path(case).resolve()
        self.path = self.case / "表项.jsonl"
        self.filter_path = self.case / "根过滤.jsonl"
        self.filtered = {row["目标键"] for row in lines(self.filter_path)}
        self.entries = {}
        self.positives = defaultdict(dict)
        self.sources = {}
        self.timeouts = {}
        for row in lines(self.path):
            target = row["目标合同"]
            conditions = row["目标条件"]
            if key(conditions) != row["目标键"] or key(model_key(target, conditions["分段"])) != row["目标键"]:
                raise ValueError("叶表目标键与完整条件不合")
            if row["状态"] == "证无解":
                evidence = self.evidence(target, conditions, row["记录"], row["状态"])
                if evidence["来源键"] != row["来源键"]:
                    raise ValueError("叶表否证与原证据不合")
            self.index(row)
        for log in self.case.rglob("叶调用.jsonl"):
            for event in lines(log):
                self.observe_timeout(event)

    def observe_timeout(self, event):
        if event["阶段"] != "求可行" or event["复用"] or event["结果"] != "没结论":
            return
        seconds = event.get("精确时限")
        if seconds is None:
            seconds = self.source(event["记录"])[3]["时限"]
        stat = self.timeouts.setdefault(event["目标键"], Timeout())
        stat.max_seconds = max(stat.max_seconds, seconds)
        stat.tries += 1

    def timeout_tries(self, q, seg, seconds):
        if self.timeouts:
            _, _, actual = contract(q, seg)
            stat = self.timeouts.get(key(actual))
            if stat and stat.max_seconds >= seconds:
                return stat.tries
        return 0

    def local(self, path):
        dest = Path(path).resolve()
        if not dest.is_relative_to(self.case):
            raise ValueError("叶调用及证据必须在案例目录内")
        return dest

    def source(self, reference):
        if not reference or Path(reference).is_absolute():
            raise ValueError("证据必须用相对案根路径")
        if reference not in self.sources:
            folder = self.local(self.case / reference)
            q = read(folder / "题目.json")
            conditions = read(folder / "条件.json")
            if key(conditions) != key(model_key(q, conditions["分段"])):
                raise ValueError("来源条件与原合同不合")
            result = read(folder / "结果.json")
            self.sources[reference] = folder, q, conditions, result
        return self.sources[reference]

    def evidence(self, q, conditions, reference, status):
        _, original, old_conditions, result = self.source(reference)
        if result["状态"] != status or status not in STATES:
            raise ValueError("回话状态与落盘原证不合")
        if status == "证无解" and (result["CP"] != "INFEASIBLE" or result["工作线程"] != 1):
            raise ValueError("只接受单线程精确 INFEASIBLE 的否证")
        return dict(
            记录=reference, 状态=status, CP=result.get("CP"),
            来源合同=original, 来源条件=old_conditions, 来源键=key(old_conditions),
            目标合同=q, 目标条件=conditions, 目标键=key(conditions),
            松键=key(model_key(normalized(q, True))),
        )

    def index(self, row):
        status, token = row["状态"], row["目标键"]
        if status == "没结论":
            return
        prior = self.entries.get(token)
        if prior and prior["状态"] != status:
            raise ValueError("同一精确合同有冲突的表结论")
        if status == "证无解" and row["来源键"] != token:
            raise ValueError("带段或钉格证否不得写入不同键")
        self.entries[token] = row
        if status == "摆出":
            self.positives[row["松键"]][row["记录"]] = row

    def save(self, q, conditions, r, basis):
        row = dict(self.evidence(q, conditions, r["记录"], r["状态"]), 依据=basis)
        self.index(row)
        record(self.path, row)
        return row

    def find_proof(self, token):
        row = self.entries.get(token)
        return row if row and row["状态"] == "证无解" else None

    def rejected(self, q, seg=()):
        forced, _, actual = contract(q, seg)
        loose = model_key(normalized(forced, True))
        token = key(actual)
        proof = self.find_proof(key(loose)) or self.find_proof(token)
        if proof and token not in self.filtered:
            entry = self.evidence(forced, actual, proof["记录"], "证无解")
            basis = "同键取表" if proof["目标键"] == token else "松键否证"
            record(self.filter_path, dict(entry, 依据=basis, 用途="根候选预筛", 计入叶调用=False))
            self.filtered.add(token)
        return proof is not None

    def has_witness(self, q, seg=()):
        forced, band, actual = contract(q, seg)
        known = self.entries.get(key(actual))
        if known is not None:
            return known["状态"] == "摆出"
        loose = key(model_key(normalized(forced, True)))
        return self.matching_positive(forced, band, loose) is not None

    def matching_positive(self, q, band, loose_token):
        for reference, row in reversed(self.positives.get(loose_token, {}).items()):
            seen = self.witness(q, band, reference)
            if seen is not None:
                return row, seen
        return None

    def witness(self, q, band, reference):
        folder, original, _, result = self.source(reference)
        sealed = self.local(folder / result.get("成功尝试", "") / "sealed.json")
        if result["状态"] != "摆出" or not sealed.is_file():
            raise ValueError("正例缺已验封口施工")
        if key(model_key(normalized(original, True))) != key(model_key(normalized(q, True))):
            raise ValueError("复用改变了精确宽高、规格、地边、墙口或净边流量")
        seen = translate(read(folder / "见证.json"), original["框"], q["框"])
        return seen if matches(q, band, seen) else None

    def take(self, log, k, q, conditions, row, basis, purpose, witness=None):
        reference = row["记录"]
        _, original, _, result = self.source(reference)
        entry = self.evidence(q, conditions, reference, row["状态"])
        record(log, dict(entry, 叶=k, 框=q["框"], 阶段="统一叶表", 复用=True, 结果=row["状态"],
                         依据=basis, 用途=purpose))
        return dict(result, 记录=reference, 框=original["框"], 依据=basis), witness

    def sample(self, folder, k, q, seg, seed, seconds, exclude, *, purpose):
        """另问同一真实段的新端口，不使用首份正例短路，也不调用 CP。"""
        if not 0 < seconds <= 1:
            raise ValueError("对格预采样原生片须在一秒内")
        q, band, actual = contract(q, seg)
        log = CallLog(self, self.local(folder) / "叶调用.jsonl", q, actual, purpose, seconds)
        r, seen = native_leaf.search_leaf(self.case, log, k, q, seconds, seed,
                                          segments=band, exclude=exclude)
        return self.finish(q, band, actual, r, seen, "原生采样")

    def ask(self, folder, k, q, seg, seed, seconds, *, purpose="询叶"):
        destination = self.local(folder) / "叶调用.jsonl"
        q, band, actual = contract(q, seg)
        loose_q = normalized(q, True)
        loose = model_key(loose_q)
        token, loose_token = key(actual), key(loose)

        proof = self.find_proof(loose_token)
        if proof is not None:
            basis = "同键取表" if token == loose_token else "松键否证"
            return self.take(destination, k, q, actual, proof, basis, purpose)
        known = self.entries.get(token)
        if known is not None and known["状态"] == "证无解":
            return self.take(destination, k, q, actual, known, "同键取表", purpose)

        if known is not None and known["状态"] == "摆出":
            seen = self.witness(q, band, known["记录"])
            if seen is None:
                raise ValueError("表内正例无法满足自己的目标条件")
            return self.take(destination, k, q, actual, known, "同键取表", purpose, seen)
        reusable = self.matching_positive(q, band, loose_token)
        if reusable is not None:
            row, seen = reusable
            self.save(q, actual, row, "实物核严")
            return self.take(destination, k, q, actual, row, "实物核严", purpose, seen)

        if seconds <= 0:
            raise ValueError("实际叶问的精确时限必须为正")
        if token in self.timeouts:
            seed += 97 * self.timeouts[token].tries
        log = CallLog(self, destination, q, actual, purpose, seconds)
        r, seen = native_leaf.search_leaf(
            self.case, log, k, q, min(NATIVE_LIMIT, NATIVE_SHARE * seconds), seed, segments=band,
        )
        method = "原生" if seen else "精确"
        if seen is None:
            # Promote exclusively after checking the actual target's segment quotas and pins.
            with patch.object(leaf, "remember_free_witness", new=lambda *_: None):
                r, seen = leaf.run(self.case, log, k, q, seconds, seed=seed, segments=band)
        return self.finish(q, band, actual, r, seen, method)

    def finish(self, q, band, actual, r, seen, method):
        if r["状态"] == "摆出":
            seen = self.witness(q, band, r["记录"])
            if seen is None:
                raise ValueError("下层已验实物未满足实际分段与钉格")
        elif seen is not None:
            raise ValueError("非可行回话带有物理见证")
        self.save(q, actual, r, method)
        loose_q = normalized(q, True)
        loose = model_key(loose_q)
        if seen is not None and key(loose) not in self.entries:
            self.save(loose_q, loose, r, "正例推广")
        return dict(r, 依据=method), seen
