"""集中裁决下层求解结果：所有 FEASIBLE / INFEASIBLE / UNKNOWN 状态只在此处生成，不散落于搜索分支。"""
from __future__ import annotations

from time import monotonic
from typing import Literal, NamedTuple

from ..contract import BlockContract, GridLayout, Result
from ..verify import VerifyUndecidedError, check


class Attempt(NamedTuple):
    outcome: Literal["LAYOUT", "EXHAUSTED", "INCOMPLETE"]
    layout: GridLayout | None = None
    complete_space: bool = False
    tag: str = ""
    scope: str = "given_contract"


def decide(
    q: BlockContract,
    attempts: tuple[Attempt, ...],
    *,
    deadline: float | None = None,
) -> Result:
    """汇总求解尝试并做唯一真值裁决；仅当完备搜索空间穷尽时才按 Attempt.scope 生成 INFEASIBLE。"""
    last_tag = "no_attempt"
    verify_issue = ""

    for att in attempts:
        if att.tag:
            last_tag = att.tag
        if att.outcome == "LAYOUT" and att.layout is not None:
            rem = 10.0 if deadline is None else (deadline - monotonic())
            if rem <= 0:
                verify_issue = f"verify_budget_exhausted({att.tag})"
                continue
            try:
                check(q, att.layout, budget_s=rem)
                return Result(
                    status="FEASIBLE",
                    layout=att.layout,
                    reason=att.tag or "verified_layout",
                    temporary=q.temporary,
                )
            except VerifyUndecidedError as exc:
                verify_issue = f"verify_undecided({att.tag}): {exc}"
            except ValueError as exc:
                verify_issue = f"rejected_candidate({att.tag}): {exc}"

    if not verify_issue:
        for att in attempts:
            if att.outcome == "EXHAUSTED" and att.complete_space:
                return Result(
                    status="INFEASIBLE",
                    layout=None,
                    reason=att.tag or "complete_search_exhausted",
                    scope=att.scope or "given_contract",
                    temporary=q.temporary,
                )

    return Result(
        status="UNKNOWN",
        layout=None,
        reason=verify_issue or last_tag,
        temporary=q.temporary,
    )
