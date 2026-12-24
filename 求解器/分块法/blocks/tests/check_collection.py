"""交付时逐名核对独立清单、各入口收集结果和正式执行结果。"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

TESTS = Path(__file__).resolve().parent
PACKAGE = TESTS.parent
FAMILY = PACKAGE.parent
ROOT = FAMILY.parents[1]


def reference_options(work: Path) -> list[str]:
    """忽略仓库中的 pytest.ini，直接逐个指定磁盘上的测试文件。"""
    config = work / "pytest.ini"
    config.write_text("[pytest]\nmarkers = smoke: integration\n", encoding="utf-8")
    files = sorted({p for rule in ("test_*.py", "*_test.py") for p in TESTS.rglob(rule)})
    return ["-c", str(config), f"--rootdir={FAMILY}", "-o", f"pythonpath={FAMILY}",
            *map(str, files)]


def case_name(item) -> str:
    # rootdir 随入口变化，只归一文件前缀。保留类、函数和参数化编号。
    path = Path(item.path).resolve().relative_to(TESTS)
    _, separator, test = item.nodeid.partition("::")
    return path.as_posix() + separator + test


class Manifest:
    def __init__(self, destination: Path):
        self.destination = destination

    def pytest_collection_finish(self, session):
        cases = [(case_name(item), item.get_closest_marker("smoke") is not None) for item in session.items]
        self.destination.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")


def collect(cwd: Path, mode: str, work: Path):
    output = work / "manifest.json"
    output.unlink(missing_ok=True)
    env = os.environ.copy()
    args = []
    if mode == "reference":
        env.pop("PYTEST_ADDOPTS", None)
        args = reference_options(work)
    elif mode == "smoke":
        args = ["-m", "smoke"]
    # pytest 的配置、导入缓存和工作目录不能跨入口复用。
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--manifest", str(output), *args],
        cwd=cwd, env=env, capture_output=True, text=True,
    )
    if result.returncode or not output.exists():
        raise RuntimeError(f"{cwd} {mode} 收集失败\n{result.stdout[-1500:]}\n{result.stderr[-800:]}")
    cases = json.loads(output.read_text(encoding="utf-8"))
    duplicates = [key for key, n in Counter(key for key, _ in cases).items() if n != 1]
    if duplicates or not cases:
        raise RuntimeError(f"{cwd} {mode} 为空或存在重复用例 {duplicates}")
    return cases


class Execution:
    """一次测试函数调用可以产生多份子测报告，按调用计数，逐份检查结果。"""

    def __init__(self):
        self.calls = []
        self.outcomes = defaultdict(set)

    def pytest_runtest_call(self, item):
        self.calls.append((item.nodeid, case_name(item)))

    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            self.outcomes[report.nodeid].add(report.outcome)

    def matches(self, expected: set[str]) -> bool:
        called = Counter(name for _, name in self.calls)
        passed = {name for node, name in self.calls if self.outcomes[node] == {"passed"}}
        print(f"应跑 {len(expected)}，实跑 {len(self.calls)}，通过 {len(passed)}")
        if expected and called == Counter(expected) and passed == expected:
            return True
        for label, cases in (
            ("未运行", expected - called.keys()),
            ("未通过", called.keys() - passed),
            ("计划外", called.keys() - expected),
            ("重复运行", {name for name, n in called.items() if n > 1}),
        ):
            if cases:
                print(f"{label} {len(cases)} 项", *sorted(cases)[:10], sep="\n  ", file=sys.stderr)
        return False


def execute(mode: str, expected: set[str]) -> int:
    import pytest

    ledger = Execution()
    options = ["-m", "smoke"] if mode == "smoke" else []
    code = pytest.main(["-q", *options], plugins=[ledger])
    matched = ledger.matches(expected)
    return int(code) if code else int(not matched)


def check(work: Path, *, run_tests: bool = False) -> bool:
    reference = collect(FAMILY, "reference", work)
    groups = {
        "default": {key for key, smoke in reference if not smoke},
        "smoke": {key for key, smoke in reference if smoke},
    }
    success = True
    for folder in (ROOT, FAMILY, PACKAGE):
        for mode, expected in groups.items():
            actual = {name for name, _ in collect(folder, mode, work)}
            print(f"{folder.relative_to(ROOT)} {mode}  实收 {len(actual)}，应收 {len(expected)}", flush=True)
            for label, delta in (("漏收", expected - actual), ("多收", actual - expected)):
                if delta:
                    success = False
                    print(f"{label} {len(delta)} 项", *sorted(delta), sep="\n  ", file=sys.stderr)
    if not success or not run_tests:
        return success
    for mode, expected in groups.items():
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--run-group", mode],
            input=json.dumps(sorted(expected)), text=True, cwd=ROOT,
        )
        if result.returncode:
            print(f"{mode} 正式执行未通过验收", file=sys.stderr)
            return False
    return True


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run-group"]:
        raise SystemExit(execute(sys.argv[2], set(json.load(sys.stdin))))
    if sys.argv[1:2] == ["--manifest"]:
        import pytest
        raise SystemExit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider",
                                     *sys.argv[3:]], plugins=[Manifest(Path(sys.argv[2]))]))
    with TemporaryDirectory(prefix="blocks-collection-") as directory:
        raise SystemExit(0 if check(Path(directory), run_tests="--run" in sys.argv[1:]) else 1)
