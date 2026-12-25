"""按两次执行各自的路径读账，只共用已逐字节核对的原始记录。"""

import hashlib
import json
from pathlib import Path

REVIEW = Path(__file__).resolve().parent
AUTHOR = REVIEW.parent / "内核"
ORIGINAL = Path("/home/zhuran24/zmd-research-fresh")
ROOT = REVIEW.parents[4]
_INDEX = json.loads((REVIEW / "共享复核记录.json").read_text())


def locate(parent, name):
    """旧证据写的是原仓库绝对路径。复核副本始终使用本目录树中的数据。"""
    path = Path(name)
    if path.is_relative_to(ORIGINAL):
        inside = path.relative_to(ORIGINAL)
        if inside.is_relative_to("求解器/会议成果"):  # 2026-12-25 整个目录搬到了 研究归档/
            inside = Path("研究归档", *inside.parts[1:])
        return ROOT / inside
    return parent / path


def contents(path):
    if path.is_file() or path.parent != REVIEW / "runs":
        return path.read_bytes()
    digest = _INDEX["与内核共用"].get(path.name)
    if digest is None:
        raise FileNotFoundError(path)
    source = AUTHOR / "runs" / path.name
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"共享记录与复核时的内容不同 {source}")
    return raw


def records(folder):
    """重跑新写出的复核文件优先。三份独立记录缺失时不允许借用同名原件。"""
    names = {p.name for p in folder.glob("*.json")}
    if folder == REVIEW / "runs":
        names.update(_INDEX["与内核共用"])
        names.update(_INDEX["复核独有"])
    for name in sorted(names):
        path = folder / name
        yield path, json.loads(contents(path))
