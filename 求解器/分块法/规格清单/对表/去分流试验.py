from pathlib import Path
import json
import os

work = Path(os.environ.get("SPEC_CHECK_RUN_DIR", Path.home() / "zmd-work/runs/规格对表"))
for mode in ('储存箱', '核心直入'):
    net = json.loads((work / f'{mode}-再生成.json').read_text())
    sources = {}
    for start, end, _, _ in net['links']:
        if net['units'][end] == '分流器':
            assert end not in sources
            sources[end] = start
    assert len(sources) == 2
    net['links'] = [[sources.get(start, start), end, item, speed]
                    for start, end, item, speed in net['links'] if end not in sources]
    for split in sources:
        del net['units'][split]
    assert len(net['links']) == 314
    (work / f'{mode}-去分流逻辑网.json').write_text(json.dumps(net, ensure_ascii=False, indent=2) + '\n')
