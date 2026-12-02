from collections import Counter, defaultdict
from fractions import Fraction as F
from pathlib import Path
from math import ceil
import json
import os
import re

ROOT = Path(__file__).resolve().parents[4]
WORK = Path(os.environ.get("SPEC_CHECK_RUN_DIR", Path.home() / "zmd-work/runs/规格对表"))
model = (ROOT / '规则模拟器/src/model.rs').read_text()
task = (ROOT / '求解任务.txt').read_text()
assert '18 个' in task and '16.5 个' in task and '每 30 tick' in task
goal = {'高容谷地电池': F(18, 30), '精选荞愈胶囊': F('16.5') / 30}
ore = {'蓝铁矿': 34, '源矿': 18}
pair = r'\((\w+),\s*(\d+)\)'
recipes = [
    (kind, {item: int(n) for item, n in re.findall(pair, ins)}, out, int(n), int(ticks))
    for kind, ins, out, n, ticks in re.findall(
        rf'recipe\(\s*(\w+),\s*&\[(.*?)\],\s*{pair},\s*(\d+),?\s*\)',
        model.split('pub static RECIPES:')[1].split('];', 1)[0], re.S)
]
assert len(recipes) == 18
items = sorted({out for _, _, out, _, _ in recipes} | {item for _, ins, *_ in recipes for item in ins})
assert len(items) == 19

# 逐物品列式。外部矿量为给定常数，成品交仓量为右侧支出。
matrix = [
    [F((n if out == item else 0) - ins.get(item, 0)) for _, ins, out, n, _ in recipes]
    + [goal.get(item, F(0)) - ore.get(item, 0)]
    for item in items
]
pivot_columns = []
for col in range(len(recipes)):
    rank = len(pivot_columns)
    pivot = next((r for r in range(rank, len(matrix)) if matrix[r][col]), None)
    if pivot is None:
        continue
    matrix[rank], matrix[pivot] = matrix[pivot], matrix[rank]
    row = matrix[rank]
    matrix[rank] = row = [v / row[col] for v in row]
    for r, values in enumerate(matrix):
        if r != rank and values[col]:
            matrix[r] = [v - values[col] * p for v, p in zip(values, row)]
    pivot_columns.append(col)
rank = len(pivot_columns)
assert not any(any(row) for row in matrix[rank:])
free, = set(range(len(recipes))) - set(pivot_columns)
assert recipes[free][:3] == ('精炼炉', {'蓝铁粉末': 1}, '蓝铁块')
assert {j: -row[free] for j, row in zip(pivot_columns, matrix) if row[free]} == {
    next(i for i, recipe in enumerate(recipes) if recipe[:3] == ('粉碎机', {'蓝铁块': 1}, '蓝铁粉末')): 1
}
# 自由量是无净产出的蓝铁粉末回炼。每增加一批，同时增加一批蓝铁块粉碎。
batches = [F(0)] * len(recipes)
for col, row in zip(pivot_columns, matrix):
    batches[col] = row[-1]
assert all(rate >= 0 for rate in batches)

units = {}
sup, dem = defaultdict(list), defaultdict(list)

def ports(direction, name, item, rate):
    for _ in range(int(rate)):
        direction[item].append((name, F(1)))
    if rate % 1:
        direction[item].append((name, rate % 1))

rows = []
for i, ((kind, ins, out, n, ticks), rate) in enumerate(zip(recipes, batches)):
    single_cap = F(1, ticks)
    profiles = [single_cap] * int(rate / single_cap)
    if rate % single_cap:
        profiles.append(rate % single_cap)
    assert len(profiles) == ceil(rate * ticks)
    rows.append(dict(设备=kind, 配方原料=ins, 产物=out, 每批件数=n, 时长=ticks, 每tick批次=rate,
                     台数=len(profiles), 单机负荷=dict(Counter(str(p * ticks) for p in profiles))))
    for j, profile in enumerate(profiles, 1):
        name = f'{kind}/{out}/{j}'
        units[name] = dict(设备=kind, 配方原料=ins, 产物=out, 每tick批次=profile)
        for item, count in ins.items():
            ports(dem, name, item, profile * count)
        ports(sup, name, out, profile * n)
for item, count in ore.items():
    for j in range(1, count + 1):
        ports(sup, f'矿源/{item}/{j}', item, F(1))
for name, unit in units.items():
    if unit['产物'] in goal:
        rate = unit['每tick批次']
        ports(dem, '交仓', unit['产物'], rate)

def take(group, item, name, rate):
    group[item].remove((name, rate))

edges = []
for plant in ('砂叶', '荞花'):
    # 每个整圈有两台种植机，采种机两条种子满带分别回到它们。
    growers = sorted([name for name in units if name.startswith(f'种植机/{plant}/')],
                     key=lambda name: int(name.rsplit('/', 1)[1]))
    seeders = [name for name in units if name.startswith(f'采种机/{plant}种子/')]
    crushers = [name for name in units if name.startswith(f'粉碎机/{plant}粉末/')]
    splitter = f'分流器/{plant}'
    for index, (seeder, crusher) in enumerate(zip(seeders, crushers)):
        assigned = growers[2 * index:2 * index + 2]
        for grower in assigned:
            take(sup, plant + '种子', seeder, F(1))
            take(dem, plant + '种子', grower, F(1))
            take(sup, plant, grower, F(1))
            edges.append((seeder, grower, plant + '种子', F(1)))
        if len(assigned) == 2:
            for grower, dest in zip(assigned, (seeder, crusher)):
                take(dem, plant, dest, F(1))
                edges.append((grower, dest, plant, F(1)))
        else:
            edges.append((assigned[0], splitter, plant, F(1)))
            for dest in (seeder, crusher):
                take(dem, plant, dest, F(1, 2))
                edges.append((splitter, dest, plant, F(1, 2)))

for out in goal:
    for name, unit in units.items():
        if unit['产物'] == out:
            rate = unit['每tick批次']
            take(sup, out, name, rate)
            take(dem, out, '交仓', rate)
            edges.append((name, '交仓', out, rate))

for item in items:
    ins = sorted(dem[item], key=lambda port: port[1])
    outs = sorted(sup[item], key=lambda port: port[1])
    assert [rate for _, rate in ins] == [rate for _, rate in outs], item
    edges.extend((src, dst, item, rate) for (src, rate), (dst, _) in zip(outs, ins))

caps = {}
body = model.split('pub fn ports(self)')[1].split('pub fn stock_slots', 1)[0]
for kinds, n_in, n_out in re.findall(r'([^\n]+?)\s*=>\s*\((\d+),\s*(\d+)\)', body):
    caps.update({kind.strip(): (int(n_in), int(n_out)) for kind in kinds.split('|')})
incoming = Counter(dst for _, dst, _, _ in edges)
outgoing = Counter(src for src, _, _, _ in edges)
for name, unit in units.items():
    n_in, n_out = caps[unit['设备']]
    assert incoming[name] <= n_in and outgoing[name] <= n_out
    rate = unit['每tick批次']
    got_in = Counter()
    got_out = Counter()
    for src, dst, item, flow in edges:
        if dst == name:
            got_in[item] += flow
        if src == name:
            got_out[item] += flow
    assert got_in == {item: rate * count for item, count in unit['配方原料'].items()}
    out = unit['产物']
    output_count = next(n for kind, ins, p, n, _ in recipes
                        if kind == unit['设备'] and p == out and ins == unit['配方原料'])
    assert got_out == {out: rate * output_count}
assert all(0 < rate <= 1 for _, _, _, rate in edges)
record = dict(
    方程秩=rank, 物品种数=len(items), 配方=rows, 机器=units, 接线=edges,
    台数=dict(Counter(unit['设备'] for unit in units.values())), 总台数=len(units),
    分流器=sum(1 for name in outgoing if name.startswith('分流器/')),
    总带数=len(edges), 满速带数=sum(rate == 1 for *_, rate in edges),
    低速中间带=[edge for edge in edges if edge[-1] < 1 and edge[-2] not in goal],
    成品带=[edge for edge in edges if edge[-2] in goal],
)
WORK.mkdir(parents=True, exist_ok=True)
(WORK / '独立计算.json').write_text(json.dumps(record, default=str, ensure_ascii=False, indent=2) + '\n')
for key in ('方程秩', '物品种数', '台数', '总台数', '分流器', '总带数', '满速带数', '低速中间带', '成品带'):
    print(key, record[key])
for row in rows:
    print(row)
