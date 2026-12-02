from collections import Counter, defaultdict
from fractions import Fraction as F
from pathlib import Path
import json
import os

LOCAL = Path(os.environ.get("SPEC_CHECK_RUN_DIR", Path.home() / "zmd-work/runs/规格对表"))
WRITER = Path(__file__).resolve().parents[1]
MODES = ('储存箱', '核心直入')
PRODUCTS = ('高容谷地电池', '精选荞愈胶囊')

def read(path):
    return json.loads(path.read_text())

def ports_unit(flows, unit):
    assert len(flows) == len({item for item, *_ in flows})
    result = Counter()
    for item, total, lanes in flows:
        assert total == sum(lanes)
        assert all(0 < lane <= unit for lane in lanes)
        result.update((item, F(lane, unit)) for lane in lanes)
    return result

def lane_tuple(counter):
    return tuple(sorted(counter.elements()))

def cargo(rows):
    return dict(Counter({item: sum(speed for p, speed in rows if p == item)
                         for item, _ in rows}))

def index_edges(links):
    incoming, outgoing = defaultdict(Counter), defaultdict(Counter)
    for src, dst, item, rate in links:
        assert 0 < rate <= 1 and src != dst
        outgoing[src][item, rate] += 1
        incoming[dst][item, rate] += 1
    return incoming, outgoing

def shape(kind, incoming, outgoing):
    return kind, lane_tuple(incoming), lane_tuple(outgoing)

def endpoint(name, unit_kind, profiles, item):
    if unit_kind == '交仓':
        return ('交仓', item)
    if unit_kind in ('矿源', '协议核心', '仓库取货口'):
        return ('矿源', item)
    return profiles[name]

def normalized(links, kinds, profiles):
    for src, dst, item, rate in links:
        destination = '交仓' if item in PRODUCTS else kinds[dst]
        yield endpoint(src, kinds[src], profiles, item), endpoint(dst, destination, profiles, item), item, rate

def ancestors(links, terminals, kinds):
    upstream = defaultdict(set)
    for src, dst, *_ in links:
        if kinds[src] not in ('协议核心', '仓库取货口'):
            upstream[dst].add(src)
    visited = set(terminals)
    front = list(terminals)
    while front:
        src = front.pop()
        neighbors = upstream[src] - visited
        visited.update(neighbors)
        front.extend(neighbors)
    return visited

mine = read(LOCAL / '独立计算.json')
table = read(WRITER / '规格表.json')
scale = table['速率单位']
expected = [(src, dst, item, F(rate)) for src, dst, item, rate in mine['接线']]
a_in, a_out = index_edges(expected)
a_profiles = {name: shape(info['设备'], a_in[name], a_out[name]) for name, info in mine['机器'].items()}
a_kinds = {name: profile[0] for name, profile in a_profiles.items()}
for src, dst, *_ in expected:
    for name in (src, dst):
        if name not in a_kinds:
            a_kinds[name] = name.split('/')[0]
            a_profiles[name] = shape(a_kinds[name], a_in[name], a_out[name])
expected_profile = Counter(a_profiles[name] for name in mine['机器'])
expected_net = Counter(normalized(expected, a_kinds, a_profiles))
declared = {}
names = {}
declared_count = Counter()
recipe_rates = Counter()
recipes = {
    (r['设备'], r['产物'], frozenset(r['配方原料'])): r
    for r in mine['配方']
}
for row in table['制造规格']:
    tag, kind, item, number = (row[k] for k in ('编号', '机型', '配方', '台数'))
    ins, outs = (ports_unit(row[k], scale) for k in ('进货', '出货'))
    recipe_key = kind, item, frozenset(p for p, _ in ins)
    recipe = recipes[recipe_key]
    batch_rate = F(row['负荷'], scale * recipe['时长'])
    assert cargo(lane_tuple(ins)) == {p: n * batch_rate for p, n in recipe['配方原料'].items()}
    assert cargo(lane_tuple(outs)) == {item: recipe['每批件数'] * batch_rate}
    recipe_rates[recipe_key] += number * batch_rate
    profile = shape(kind, ins, outs)
    declared_count[profile] += number
    names[tag] = profile
    for i in range(1, number + 1):
        declared[f'{tag}#{i}'] = profile
assert declared_count == expected_profile
assert len(declared) == table['制造台数'] == 219
assert all(F(r['每tick批次']) == recipe_rates[key] for key, r in recipes.items())
for row in table['分流器']:
    tag = row['编号']
    assert row['台数'] == 1
    profile = shape('分流器', ports_unit(row['进货'], scale), ports_unit(row['出货'], scale))
    names[tag] = declared[f'{tag}#1'] = profile
assert len(declared) == 221
static_routes = Counter((names[s], names[d], item, F(rate, scale)) for item, rate, s, d in table['指定线路'])
independent_fixed = Counter((a_profiles[s], a_profiles[d], item, rate) for s, d, item, rate in expected
                            if s.startswith('分流器/') or d.startswith('分流器/')
                            or (rate < 1 and item not in PRODUCTS))
assert static_routes == independent_fixed and static_routes.total() == 9
assert Counter(tuple(row) for row in table['矿源']) == Counter({
    ('协议核心', '源矿', 6, scale): 1, ('仓库取货口', '源矿', 12, scale): 1,
    ('仓库取货口', '蓝铁矿', 34, scale): 1,
})
assert table['目标'] == dict(zip(PRODUCTS, (12, 11)))
old_static = WRITER / '核对结果.json'
new_static = LOCAL / '原程序核对.json'
assert old_static.read_bytes() == new_static.read_bytes()
static_run = read(new_static)
assert static_run['通过'] and len(static_run['物品账']) == 19
assert all(produce + mined == use + store for _, produce, mined, use, store in static_run['物品账'])
print('静态逐项相等：18 个配方批次（回炼为零）、219 台逐台端口、两个分流器、9 条指定带、52 路矿、19 种物品账。')

for mode, recovery, blocked_periods, offline_entries in [
    ('储存箱', [1935, 525, 1935], [40, 160, 40], [0, 19, 49, 19, 7, 49]),
    ('核心直入', [1930, 529, 1899], [1, 160, 40], [0, 19, 19, 49, 7, 19]),
]:
    new_net = LOCAL / f'{mode}-再生成.json'
    old_net = WRITER / f'{mode}-逻辑网.json'
    new_run = LOCAL / f'{mode}-复跑.json'
    old_run = WRITER / f'{mode}-验收.json'
    assert new_net.read_bytes() == old_net.read_bytes()
    assert new_run.read_bytes() == old_run.read_bytes()
    net, run = read(new_net), read(new_run)
    assert net['rate_unit'] == scale and net['targets'] == table['目标']
    edges = [(s, d, p, F(v, scale)) for s, d, p, v in net['links']]
    kinds = net['units']
    assert Counter(kinds.values()) == Counter({
        **mine['台数'], '分流器': 2, '仓库取货口': 46, '协议核心': 1,
        **({'协议储存箱': 2} if mode == '储存箱' else {}),
    })
    e_in, e_out = index_edges(edges)
    net_profiles = {name: shape(kinds[name], e_in[name], e_out[name]) for name in declared}
    assert net_profiles == declared
    assert Counter(normalized(edges, kinds, net_profiles)) == expected_net
    assert len(net['ore_opening']) == 52 and len(net['seed_opening']) == 32
    assert Counter(p for _, _, p in net['ore_opening']) == {'源矿': 18, '蓝铁矿': 34}
    sinks = Counter((kinds[d], p, v) for _, d, p, v in edges if p in PRODUCTS)
    assert sinks == Counter({
        (sink_kind, p, F(rate, scale)): number
        for _, sink_kind, rows in table['成品收口'][mode]
        for _, p, rate, number in rows
    })
    branches = {p: ancestors(edges, [s for s, _, k, _ in edges if k == p], kinds) for p in PRODUCTS}
    assert not branches[PRODUCTS[0]] & branches[PRODUCTS[1]]
    assert [sum(kinds[u] == '粉碎机' and any(p == '砂叶粉末' for p, _ in e_out[u]) for u in branches[p]) for p in PRODUCTS] == [5, 6]
    assert run['通过'] is True and run['成品顺序'] == list(PRODUCTS) and run['每tick步数'] == 8
    start = run['首测']
    assert start['入环步'] == 1716 and start['通过'] and start['步数'] == 160 and start['交付'] == [12, 11]
    assert start['每tick交付'] == [0.6, 0.55]
    belts = run['稳态逐带计数']
    assert belts['通过'] and belts['首尾同态'] and belts['整周期步数'] == 160
    assert len(belts['明细']) == 316
    for link, measured in zip(net['links'], belts['明细']):
        assert measured[:4] == link and measured[4] * scale == link[3] * 20 and measured[5] is True
    assert Counter(row[4] for row in belts['明细']) == {20: 303, 10: 7, 4: 5, 3: 1}
    assert len(run['长堵']) == 3
    for i, row in enumerate(run['长堵']):
        goal = ((0, 0), (0, 11), (12, 0))[i]
        assert row['通过'] and row['堵仓全程满'] and row['堵步数'] == 40000
        assert row['堵末仓量'] == ([80000, 80000], [80000, 0], [0, 80000])[i]
        windows = row['全程窗口']
        assert windows['通过'] and windows['每窗步数'] == 160 and windows['窗数'] == 250
        assert windows['各项最少交付'] == windows['各项最多交付'] == list(goal)
        held = row['堵末起探循环']
        assert held['入环步'] == 0 and held['步数'] == blocked_periods[i] and held['通过']
        assert row['堵末窗口']['通过']
        after = row['放开后']
        assert after['入环步'] == recovery[i] and after['步数'] == 160 and after['交付'] == [12, 11] and after['通过']
    assert len(run['离线重建']) == 6
    for i, row in enumerate(run['离线重建']):
        assert row['通过'] and row['重建即时状态保留'] and row['历史确有改变'] == bool(i)
        assert row['首窗步数'] == 160 and row['首窗交付'] == row['原序对应窗口交付'] == [12, 11]
        assert row['首窗内相对原序累计最大短缺'] == [0, 0]
        assert row['重建后']['入环步'] == offline_entries[i]
        assert row['重建后']['通过'] and row['重建后']['步数'] == 160 and row['重建后']['交付'] == [12, 11]
    print(f'{mode}：生成文件和验收文件均逐字节一致。制造端口和 316 条带逐条对上，电池与胶囊制造祖先分别 {len(branches[PRODUCTS[0]])} / {len(branches[PRODUCTS[1]])} 个（含分流器），无交叉。')
    print(f'{mode}：首测 {start}，三种堵态周期 {blocked_periods}，放开入环 {recovery}，六序入环 {offline_entries}。核实了每条带与堵仓、离线结果字段。')

def confirm_cycle(row, delivery):
    assert row['通过'] and row['步数'] == 160 and row['交付'] == delivery

for mode in MODES:
    for variant in ('-', '-去分流'):
        extra = read(LOCAL / f'{mode}{variant}追加.json')
        assert extra['收口'] == mode
        confirm_cycle(extra['冷启动'], [12, 11])
        short = extra['错相双短堵']
        assert short['通过'] and short['两仓保持满'] and short['堵期交付'] == [0, 0]
        assert (short['起始相位'], short['堵步数']) == (7, 53)
        confirm_cycle(short['放开后']['稳态'], [12, 11])
        natural = extra['自然满仓错开放']['结果']
        assert natural['通过'] and natural['双满保持'] and natural['电池仓保持满']
        assert natural['首次满仓时仓量'] == [80000, 73334]
        assert natural['首次放开前仓量'] == [80000, 80000]
        first, second = natural['自然到满步数']
        assert 1_000_000 < first < second < 1_250_000
        assert (natural['起始相位'], natural['双满保持步数'], natural['先放开'], natural['单开步数']) == (31, 173, '胶囊', 497)
        confirm_cycle(natural['若继续仅放开胶囊'], [0, 11])
        confirm_cycle(natural['双开后']['稳态'], [12, 11])
        rebuilt = extra['非入口相位重建']
        assert rebuilt['按原首窗标准通过'] and rebuilt['历史确有改变'] and rebuilt['即时状态保留']
        assert rebuilt['相位'] == 73 and rebuilt['重建首窗交付'] == rebuilt['原序首窗交付'] == [12, 11]
        assert rebuilt['首窗步数'] == 160 and rebuilt['首窗最大累计短缺'] == [0, 0]
        confirm_cycle(rebuilt['稳态'], [12, 11])
        if variant == '-去分流':
            r = read(LOCAL / f'{mode}-去分流验收.json')
            n = read(LOCAL / f'{mode}-去分流逻辑网.json')
            assert r['通过'] and len(n['links']) == 314
            assert not {'分流器', '汇流器'} & set(n['units'].values())
            assert r['稳态逐带计数']['首尾同态']
            assert Counter(row[4] for row in r['稳态逐带计数']['明细']) == {20: 301, 10: 7, 4: 5, 3: 1}
            for planned, actual in zip(n['links'], r['稳态逐带计数']['明细'], strict=True):
                assert planned == actual[:4] and planned[3] == actual[4] and actual[5] is True
            for i, case in enumerate(r['长堵']):
                assert case['通过'] and case['堵仓全程满'] and case['堵步数'] == 40000
                windows = case['全程窗口']
                assert windows['窗数'] == 250
                assert windows['各项最少交付'] == windows['各项最多交付'] == [[0, 0], [0, 11], [12, 0]][i]
                confirm_cycle(case['放开后'], [12, 11])
            for case in r['离线重建']:
                assert case['通过'] and case['重建即时状态保留']
                assert case['首窗交付'] == [12, 11] and case['首窗内相对原序累计最大短缺'] == [0, 0]
        print(f'{mode}{variant.rstrip('-')}：附加三项结果字段已核实，放开和重建后均回到 (12, 11)/160 步。')
