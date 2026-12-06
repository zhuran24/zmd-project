"""同一分段条件用于自由叶和对口；保留混货满段的格序自由度。"""

from collections import Counter, defaultdict
from unittest.mock import patch
from modules import Block, SIDES, leaf, leaf_table
import native_leaf


def pinned_slots(segments):
    groups = Counter()
    for side, io, item, lo, hi, n in segments:
        groups[side, lo, hi] += n
    return {
        (side, t)
        for (side, lo, hi), n in groups.items()
        if n == hi - lo + 1
        for t in range(lo, hi + 1)
    }


def exact_model(q, segments, *args):
    b = Block(q, *args)
    full = pinned_slots(segments)
    byslot = defaultdict(list)
    for ids, c, d, io, tag, z in b.pins:
        axis = d % 2
        slot = SIDES[d], c[axis] - q["框"][axis]
        if slot in full:
            byslot[slot].append(z)
    for slot in full:
        b.m.add(sum(byslot[slot]) == 1)
    return b


original_sample = native_leaf._sample_pins


def sample_pins(q, segments, seed):
    """完整单邻且未满的面可留给原生求解器选格。其余仍按真实段预采样。"""
    loose = set()
    for d, side in enumerate(SIDES):
        length = q["框"][3 if d % 2 else 2]
        spans = {(lo, hi) for face, _, _, lo, hi, _ in segments if face == side}
        ports = [r for r in q["过界带"] if r["边"] == side]
        if spans == {(0, length - 1)} and len(ports) < length:
            loose.add(side)
    sampled = original_sample(q, segments, seed)
    return dict(
        q,
        过界带=[
            r if r["边"] in loose else s
            for r, s in zip(q["过界带"], sampled["过界带"], strict=True)
        ],
    )


class Table(leaf_table.LeafTable):
    def ask(self, folder, k, q, seg, seed, seconds, *, purpose):
        with patch.object(leaf, "Block", lambda p, *args: exact_model(p, seg, *args)), patch.object(
            native_leaf, "_sample_pins", sample_pins
        ):
            return super().ask(folder, k, q, seg, seed, seconds, purpose=purpose)
