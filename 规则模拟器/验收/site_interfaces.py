"""Gate 2. Exercise the public Rust APIs and the field wire-format error boundary."""
import subprocess
import sys
from common import MODEL, ROOT, RUST, build, compact, equal

sys.dont_write_bytecode = True
sys.path.insert(0, str(MODEL / "对拍"))
from 核场地黄金 import malformed
from 生成场地 import example, piece

LEAN = MODEL / ".lake" / "build" / "bin" / "对拍"


def check(path, text, expected, programs):
    path.write_text(text)
    for exe in programs:
        p = subprocess.run([exe, path], capture_output=True)
        if expected is None:
            assert p.returncode != 0 and p.stderr.strip() and b"panicked" not in p.stderr, (exe, text, p)
        else:
            assert p.returncode == 0, (exe, text, p.stderr)
            equal(path.name, p.stdout, expected)


if __name__ == "__main__":
    build()
    subprocess.run(["cargo", "test", "--test", "site"], cwd=ROOT, check=True)
    directory = ROOT / "验收" / "随机输入" / "场地" / "接口"
    directory.mkdir(parents=True, exist_ok=True)
    programs = (RUST, LEAN)
    errors = list(malformed())
    for i, raw in enumerate(errors):
        check(directory / f"格式-{i:02}.json", raw, None, programs)

    wrong_first = example([piece(10, 99, 99, "协议核心", "左右"), piece(20, 20, 20, "协议核心", "上下")])
    wrong_first["核心先后"] = example(wrong_first["摆件"][1:])["核心先后"]
    check(directory / "首核朝向.json", compact({"版本": 1, "场地": [wrong_first]}), None, programs)
    check(directory / "零例.json", r'{"\u573a\u5730":[],"\u7248\u672c":1}', b"", programs)
    pylons = [piece(2**64 - 1 - n, 5*n, 0, "供电桩") for n in range(2)]
    ok = example(pylons + [piece(7, 1, 2, "协议储存箱", "下")])
    duplicate = example(pylons + [piece(2**64-1, 9, 0, "供电桩")])
    outside = example([piece(7, 2**64-1, 1, "分流器", "上")])
    doc = {"版本": 1, "场地": [duplicate, outside, ok]}
    row = {"供电": [7], "历史": [["建成", 7, "协议储存箱"]], "端口": []}
    expected = "".join(compact(r) + "\n" for r in ("拒绝", "拒绝", row)).encode()
    check(directory / "大坐标与摆件号.json", compact(doc), expected, programs)

    # Representability failures are Rust errors; the model has unbounded Nat.
    bounds = [piece(1, 2**64, 10, "供电桩"), piece(2**64, 0, 0, "供电桩"),
              piece(2**64, 10, 10, "物品准入口", "上"), piece(2**64-3, 10, 10, "桥接器", "上")]
    for i, placement in enumerate(bounds):
        raw = compact({"版本": 1, "场地": [example([placement])]})
        check(directory / f"机器字长-{i}.json", raw, None, (RUST,))

    # An out-of-grid piece cannot hide a nonrepresentable unit later in the same example.
    mixed = example([piece(1, 99, 99, "供电桩"), piece(2**64-3, 10, 10, "桥接器", "右")])
    check(directory / "越界后跟格式错.json", compact({"版本": 1, "场地": [mixed]}), None, (RUST,))
    print(f"上游 {len(errors)} 份格式错误及 1 份首核错表双端拒绝，零例及大数 3 例双端全等，"
          f"Rust {len(bounds)+1} 份机器字长越界非零退出")
