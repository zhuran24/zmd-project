"""五格共用的反馈合表、找图、快速挤压和严格上界循环。"""
import argparse
from collections import OrderedDict
from dataclasses import asdict, dataclass
import fcntl
from hashlib import sha256
from time import monotonic

from shared import (EXECUTED_FILES, HERE, batch_path, group_for, join_candidate, key, limit_fixture,
                    matches, materialize, model_key, output, read, record, segments)
from join import JoinFetch
from shapes import middle_area


@dataclass(frozen=True)
class Settings:
    search_seconds: int = 1200
    final_seconds: int = 240
    quick_seconds: int = 30
    join_seconds: int = 55
    leaf_seconds: int = 5
    fixed_seconds: int = 10
    seed: int = 17


def area(plan):
    w, h = plan["父"]["框"][2:]
    return w * h


class Frontier:
    """DP合分后才配流。路由缓存只保存相同成员、相同真实矩形的结果。"""
    def __init__(self, group, table, areas, leaf_seconds):
        self.group = group
        self.table = table
        self.areas = areas
        self.mid_area = middle_area(group, sum(areas.values()))
        self.leaf_seconds = leaf_seconds
        self.routes = OrderedDict()
        self.tried = set()

    def route(self, geom, frames):
        if geom not in self.routes:
            try:
                p, routes, transit = materialize(self.group, frames)
                seams = sum(n for a, b, _, n in p["线路"] if a in frames and b in frames)
                self.routes[geom] = p, routes, transit, seams
            except ValueError:
                self.routes[geom] = None
            if len(self.routes) > 1152:
                self.routes.popitem(last=False)
        self.routes.move_to_end(geom)
        return self.routes[geom]

    def margin(self, k, q, transit):
        w, h = q["框"][2:]
        eff = (w - int(bool(q.get("墙口")))) * h
        passing = transit.get(k, 0)
        own_lanes = max(0, len(q["过界带"]) - 2 * passing)
        need = 1.40 * self.areas[k] + 4 + 1.2 * own_lanes + 5.5 * passing
        return eff - need

    def leaf_order(self, p, transit, shape_stats):
        bands = {k: sorted(segments(p, k)) for k in p["叶"]}

        def priority(k):
            q = p["叶"][k]
            if self.table.has_witness(q, bands[k]):
                return (0, False, 0, k)
            stat = shape_stats.get((k, *q["框"][2:], bool(q.get("墙口"))))
            return (1, bool(stat and stat.witnessed), self.margin(k, q, transit), k)

        return [(k, bands[k]) for k in sorted(bands, key=priority)]

    def select(self, proposals, best, end):
        count = dict(生成=0, 已试=0, 面积过滤=0, 路由未成=0, 合同证堵=0)
        choices = []
        for tree, frames, shape_score in proposals:
            count["生成"] += 1
            if monotonic() >= end:
                break
            w = max(x + a for x, y, a, b in frames.values())
            h = max(y + b for x, y, a, b in frames.values())
            if best is not None and w*h >= best:
                count["面积过滤"] += 1
                continue
            geom = key(frames)
            if geom in self.tried:
                count["已试"] += 1
                continue
            route = self.route(geom, frames)
            if route is None:
                count["路由未成"] += 1
                continue
            p, routes, transit, seams = route
            deficit = sum(0.06 * min(0, self.margin(k, q, transit)) ** 2
                          for k, q in p["叶"].items())
            score = deficit + shape_score + 8.0 * sum(transit.values())
            if best is None:
                score += 6.0 * seams + 0.12 * abs(w * h - self.mid_area)
            else:
                score += 5.0 * seams + 0.12 * w * h
            choices.append((score, geom, tree, route))
        selected = None
        best_rank = None
        for score, geom, tree, route in sorted(choices, key=lambda row: (row[0], row[1])):
            if monotonic() >= end:
                break
            p = route[0]
            hits = tries = 0
            for k, q in p["叶"].items():
                band = sorted(segments(p, k))
                if self.table.rejected(q, band):
                    count["合同证堵"] += 1
                    break
                n = self.table.timeout_tries(q, band, self.leaf_seconds)
                hits += int(n > 0)
                tries += n
            else:
                rank = hits, tries, score, geom
                if best_rank is None or rank < best_rank:
                    selected, best_rank = (tree, geom, score, route), rank
                # 已按后两项排序，遇到零超时的合格项即为全页最小键。
                if hits == 0:
                    break
        if selected is not None:
            count["入选超时叶数"], count["入选累计超时"] = best_rank[:2]
        return selected, count


class Observations:
    """本轮搜索与速挤共用实际叶表。相同目标、叶和结果只回流一次。"""
    def __init__(self, table):
        self.table = table
        self.rows = {}

    def sample(self, *args, **kwargs):
        # 采样失败只说明没有补到新格组，不作叶形状的负反馈。
        return self.table.sample(*args, **kwargs)

    def ask(self, folder, k, q, seg, seed, seconds, *, purpose="挤压"):
        result, witness = self.table.ask(folder, k, q, seg, seed, seconds, purpose=purpose)
        status = result["状态"]
        self.rows[k, key(model_key(q, seg)), status] = (k, q, status, result)
        return result, witness


class Bounds:
    def __init__(self, case):
        self.case = case
        self.best = None
        self.plan = None
        self.witnesses = None
        self.source = None
        self.round = 0

    def adopt(self, directory, p, ss, phase):
        value = area(p)
        if phase == "终图":
            if self.best != value:
                raise ValueError("终图与已验上界不合")
        elif self.best is not None and value >= self.best:
            raise ValueError("采用图没有严格改进上界")
        if read(directory/"分法.json") != p or not (directory/"零步.json").is_file():
            raise ValueError("缺少与提案一致的正式零步实物")
        row = dict(目录=str(directory.relative_to(self.case)), 轮=self.round,
                   阶段=phase, 父框=p["父"]["框"], 面积=value, 原上界=self.best)
        record(self.case/"采用.jsonl", row)
        output(self.case/"最佳.json", row)
        self.best, self.plan, self.witnesses, self.source = value, p, ss, directory


def solve_case(case, group, settings):
    from shapes import Engine
    from leaf_table import LeafTable
    from press import compress

    limit_fixture()
    started = monotonic()
    end = started + settings.search_seconds
    output(case/"分组.json", group)
    output(case/"参数.json", asdict(settings))
    output(case/"运行源码指纹.json", {m: sha256((HERE / m).read_bytes()).hexdigest() for m in EXECUTED_FILES})
    engine = Engine(group, case)
    table = LeafTable(case)
    frontier = Frontier(group, table, engine.table.areas, settings.leaf_seconds)
    bounds = Bounds(case)
    empty_pages = 0
    why = "搜索预算到"
    while monotonic() < end:
        choice, scanned = frontier.select(engine.proposals(bounds.best), bounds.best, end)
        page = dict(engine.page_info)
        record(case/"提案扫描.jsonl", dict(已完成轮=bounds.round, 上界=bounds.best, 页=page, **scanned))
        if choice is None:
            if monotonic() >= end:
                break
            empty_pages += 1
            if empty_pages >= page["pages"]:
                why = "当前已验上界以下的抽样树、父尺寸与每格保留方案已排空"
                break
            continue
        empty_pages = 0
        tree, geom, score, (p, routes, transit, seams) = choice
        frontier.tried.add(geom)
        bounds.round += 1
        ix = bounds.round
        d = case/f"轮-{ix:05d}"
        initial_bound = bounds.best
        output(d/"提案.json", p)
        output(d/"选树.json", dict(树=tree, 路由=routes, 路过=transit, 内缝=seams, 几何=geom, 评分=score))
        measured = Observations(table)
        free = {}
        failures = []
        ordered = frontier.leaf_order(p, transit, engine.shape_stats)
        for pos, (k, band) in enumerate(ordered):
            q = p["叶"][k]
            if monotonic() >= end:
                failures.append(dict(叶=k, 状态="未问", 原因="本轮搜索预算到"))
                continue
            r, witness = measured.ask(d, k, q, band, settings.seed + ix,
                                      min(settings.leaf_seconds, max(0.01, end-monotonic())),
                                      purpose="第一阶段")
            if witness is None:
                failures.append(dict(叶=k, 状态=r["状态"], 记录=r.get("记录"), 段=band))
                failures.extend(dict(叶=rest_k, 状态="未问", 原因="前叶未过短路")
                                for rest_k, _ in ordered[pos + 1:])
                break
            elif not matches(p, k, q, witness):
                raise ValueError(f"{k} 第一阶段见证不在真实段内")
            else:
                free[k] = witness
        chosen = None
        if len(free) == len(p["叶"]):
            limit = min(end, monotonic() + settings.join_seconds)
            fetch = JoinFetch(measured, d, limit, settings.fixed_seconds, "对格")
            chosen, detail = join_candidate(p, d, fetch, free, limit)
            output(d/"对格.json", detail)
        if chosen:
            phase = "首拼" if bounds.best is None else "更优拼图"
            bounds.adopt(d, p, chosen, phase)
            compress(p, chosen, d/"快速挤", measured, min(end, monotonic()+settings.quick_seconds),
                     lambda fd, plan, ss: bounds.adopt(fd, plan, ss, "快速挤接受"))
        # 用本轮实际路由合同的回话改叶评分，重新求同一树的切点。
        engine.update(measured.rows.values(), tree=tree, parent_size=tuple(p["父"]["框"][2:]))
        state = "整图通过" if chosen else ("定段叶未齐" if failures else "全叶定段摆出，对格未过")
        row = dict(轮=ix, 目录=d.name, 几何=geom, 父框=p["父"]["框"], 面积=area(p),
                   入轮上界=initial_bound, 出轮上界=bounds.best, 叶数=len(p["叶"]),
                   摆出叶数=len(free), 状态=state, 失败=failures)
        output(d/"回话.json", row)
        record(case/"逐轮.jsonl", row)
        print(ix, p["父"]["框"][2:], len(free), "/", len(p["叶"]), state, bounds.best, flush=True)

    search_seconds = monotonic() - started
    stop = dict(搜索停止原因=why, 搜索预算秒=settings.search_seconds, 实际搜索秒=round(search_seconds,3),
                搜索后上界=bounds.best, 终局挤秒=settings.final_seconds, 轮数=bounds.round)
    if bounds.plan is not None:
        _, _, cuts = compress(
            bounds.plan, bounds.witnesses, case/"终局挤", table, monotonic()+settings.final_seconds,
            lambda fd, plan, ss: bounds.adopt(fd, plan, ss, "终局挤接受"), final=True,
        )
        stop["末刀"] = cuts
        from fit import seal
        terminal = case/"终图"
        seal(terminal, bounds.plan, bounds.witnesses)
        output(terminal/"来源.json", dict(目录=str(bounds.source.relative_to(case))))
        bounds.adopt(terminal, bounds.plan, bounds.witnesses, "终图")
    stop.update(最终面积=bounds.best, 全程秒=round(monotonic()-started,3),
                状态="有已验图" if bounds.plan is not None else "未拼成")
    output(case/"停止.json", stop)
    print("完成", case.name, stop["状态"], bounds.best, flush=True)
    return stop


def run(batch, count, mode):
    case = batch / f"{count}{mode}"
    case.mkdir(parents=True, exist_ok=True)
    with (case/"运行锁").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (case/"停止.json").exists():
            return read(case/"停止.json")
        if (case/"参数.json").exists():
            raise ValueError("本批有未完成的调用，保留证据，冷跑请另选新批名")
        settings = Settings()
        return solve_case(case, group_for(count, mode, settings.seed), settings)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("台数", type=int, choices=(18,24,44))
    parser.add_argument("分组", choices=("甲","甲细","丁"))
    parser.add_argument("--batch", default="主试三")
    args = parser.parse_args()
    run(batch_path(args.batch), args.台数, args.分组)
