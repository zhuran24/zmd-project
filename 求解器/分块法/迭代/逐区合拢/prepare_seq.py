"""核对归档表与定稿快照，冻结本批的历史正例集。"""
from shutil import copyfile
from subprocess import run
from common_u import HERE, RUN, read
import gate


def main():
    archive = RUN.with_name("分块迭代-双引擎合拢")
    for name in ("混装包络证明.json", "裸机身包络.json"):
        frozen = archive / "四档定稿" / name
        if read(archive / name) != read(frozen):
            raise ValueError(f"前沿表与冷核快照不同：{name}")
        copyfile(frozen, RUN / name)
    run([HERE.parents[1] / "下层/编译"], check=True)
    gate.main()


if __name__ == "__main__":
    main()
