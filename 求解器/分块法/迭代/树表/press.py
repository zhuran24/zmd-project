"""原挤压的本地适配：等面积移机也保留本批分组使用的叶台数上限。"""

from grouping import read
from geometry import tree_for
from squeeze import Experiment as BaseExperiment


class Experiment(BaseExperiment):
    def __init__(self, args):
        super().__init__(args)
        self.cap = read(self.root / args.name / "分组.json")["叶上限"]

    def within_cap(self, p):
        return all(sum(q["规格"].values()) <= self.cap for q in p["叶"].values())

    def adjustments(self, p):
        return (
            (label, t)
            for label, t in super().adjustments(p)
            if self.within_cap(t) and tree_for(t["叶"]) is not None
        )

    def accept(self, t, ss, label, electric=None):
        if tree_for(t["叶"]) is None:
            raise ValueError("接受图不成横竖切割树")
        if not self.within_cap(t):
            raise ValueError("接受图有叶超过本批台数上限")
        return super().accept(t, ss, label, electric)
