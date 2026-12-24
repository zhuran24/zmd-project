"""对具体摆法做静态规则校验、子图合并与全厂模拟器验收，不做启发式打分或自动修图。"""
from .check import VerifyUndecidedError, VerifyVerdict, check, verdict
from .combine import combine
from .factory import factory

__all__ = ["VerifyUndecidedError", "VerifyVerdict", "check", "combine", "factory", "verdict"]
