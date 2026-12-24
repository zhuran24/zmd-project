"""下层单块求解器包导出入口。"""
from .solve import EXACT_MAX_AREA, EXACT_MAX_RIGID_UNITS, prefers_exact, solve

__all__ = ["EXACT_MAX_AREA", "EXACT_MAX_RIGID_UNITS", "prefers_exact", "solve"]
