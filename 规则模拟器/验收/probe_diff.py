"""Replay every probe instruction. Find the first repeated macro-end Lean row."""
import json
import subprocess
from collections import Counter
from common import MODEL, ROOT, compact, equal
from random_diff import ITEMS

WORK = ROOT / "验收" / "随机输入" / "第三阶段" / "探针"


def replay(path):
    doc = json.loads(path.read_bytes())
    raw = subprocess.check_output(["lake", "exe", "对拍", path], cwd=MODEL)
    expected = [s for segment in doc["段"] for s in segment["期望"]]
    equal(path.stem, raw, "".join(compact(row) + "\n" for row in expected).encode())
    lines = iter(raw.splitlines())
    segments = []
    for segment in doc["段"]:
        segments.append((segment, [json.loads(next(lines)) for _ in segment["操作"]]))
    assert next(lines, None) is None
    return segments


def warehouse(state):
    # The v1 snapshot omits exactly zero warehouse rows.
    return Counter(dict(state.get("仓库", [])))


def deliveries(items, counts):
    return [[item, counts[item]] for item in items]


def check(case):
    parts = replay(WORK / (case["name"] + ".json"))
    (observation, [initial]), *tracks = parts
    assert observation["操作"] == [["入库", "源矿", 0]]
    inputs, outputs = case["replenish"], case["collect"]
    for items in inputs, outputs:
        assert items == sorted(set(items), key=ITEMS.index)
    assert set(inputs).isdisjoint(outputs)
    stock = warehouse(initial)
    seen = {}
    first_repeat = None
    first_states, totals = [], []
    macro_count = row_count = 0

    for k, (segment, rows) in enumerate(tracks):
        assert all(segment[key] == observation[key] for key in ("历史", "供电", "端口", "未定"))
        ops = segment["操作"]
        state = segment["状态"]
        at = 0
        row_count += len(ops)
        if k == 0:
            assert state == initial
            # Exclude the step-zero clear from both the cycle state and deliveries.
            for item in outputs:
                if stock[item]:
                    assert ops[at] == ["出库", item, stock[item]]
                    state = rows[at]
                    at += 1
            assert not any(warehouse(state)[item] for item in outputs)
            seen[compact(state)] = 0
            first_states.append(state)
            totals.append(Counter())
        else:
            assert compact(state) in seen, "Brent replay jumped outside the detected trajectory"

        while at < len(ops):
            assert ops[at] == ["走", 1]
            after_step = warehouse(rows[at])
            change = [["入库", x, stock[x] - after_step[x]] for x in inputs if after_step[x] < stock[x]]
            change += [["出库", y, after_step[y]] for y in outputs if after_step[y] > 0]
            assert ops[at+1:at+1+len(change)] == change, (case["name"], k, at)
            at += 1 + len(change)
            macro_count += 1
            if k == 0:
                state = rows[at-1]
                step = len(first_states)
                first_states.append(state)
                totals.append(totals[-1] + Counter({y: after_step[y] for y in outputs}))
                key = compact(state)
                if key in seen and first_repeat is None:
                    first_repeat = (seen[key], step - seen[key])
                seen.setdefault(key, step)

    report = case["report"]
    if first_repeat is not None:
        mu, period = first_repeat
        # Brent anchors at 0,1,3,7,... and needs one full period after the anchor.
        power = 1
        while power-1 < mu or power < period:
            power *= 2
        detect_at = power-1 + period
    if first_repeat is not None and detect_at <= case["budget"]:
        assert case["budget"] >= 4*(mu+period)
        assert len(first_states)-1 >= detect_at
        assert macro_count == detect_at + 2*mu + 2*period
        cycle = totals[mu+period] - totals[mu]
        oracle = {"cycle":[mu, period], "deliveries":deliveries(outputs, cycle),
                  "state":first_states[mu]}
    else:
        assert len(tracks) == 1 and macro_count == case["budget"]
        start, end = map(warehouse, (first_states[0], first_states[-1]))
        drift = [[x, start[x], end[x]] for x in ITEMS if start[x] != end[x]]
        oracle = {"steps":macro_count, "deliveries":deliveries(outputs, totals[-1]),
                  "drift":drift, "state":first_states[-1]}
    assert report == oracle, (case["name"], oracle, report)
    print(f'{case["name"]} {oracle.get("cycle", "未检出")} {oracle["deliveries"]} {oracle.get("drift", [])}')
    return oracle, row_count, macro_count


def main():
    rust = subprocess.check_output(["cargo", "test", "--locked", "--release", "--lib", "probe::",
                    "--", "--include-ignored", "--nocapture"], cwd=ROOT, text=True)
    assert "test result: ok." in rust and "; 0 failed" in rust and "test probe::replay::export ... ok" in rust, rust
    print(rust, end="")
    cases = json.loads((WORK / "清单.json").read_bytes())
    assert len({c["name"] for c in cases}) == len(cases) >= 20
    checked = {c["name"]:check(c) for c in cases}
    result = {name:values[0] for name, values in checked.items()}
    assert result["粉碎冷启"]["cycle"][0] > 0 and result["粉碎冷启"]["deliveries"] == [["源石粉末", 1]]
    assert result["粉碎循环起点"]["cycle"] == [0, 8]
    assert result["漏收粉末"]["drift"][0][0] == "源石粉末"
    assert result["补给净回流"]["drift"][0][:2] == ["源石粉末", 52]
    assert len(result["一减一增"]["drift"]) == 2
    assert result["双线同步"]["deliveries"] == [["源石粉末", 1], ["蓝铁块", 1]]
    assert result["原料先回流再耗尽"]["deliveries"] == [["源石粉末", 5]]
    [(offline, [rebuilt])] = replay(WORK / "重排操作.json")
    # This initial snapshot has already been checked against its observation row.
    observe = json.loads((WORK / "离线后再探.json").read_bytes())["段"][0]
    assert offline["状态"] == result["累计封口"]["state"]
    assert offline["操作"] == [["离线", observe["历史"]]]
    assert offline["历史"] != observe["历史"] and rebuilt == observe["状态"] != offline["状态"]
    count = sum("cycle" in v for v in result.values())
    print(f"{len(cases)} 组 Lean 轨迹，{count} 组循环、{len(cases)-count} 组未检出，"
          f"{sum(v[2] for v in checked.values())} 个宏步、{sum(v[1] for v in checked.values())} 条探针指令，"
          f"另 {len(cases)} 行初态观测和 1 次离线，0 差异")


if __name__ == "__main__":
    main()
