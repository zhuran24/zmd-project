from shutil import copyfile
from subprocess import run
from common_u import RUN, HERE, read
import wall
import gate


def main():
    old = RUN.with_name("分块迭代-预表合拢")
    frozen = old / "四档定稿/混装包络证明.json"
    if read(old / frozen.name) != read(frozen):
        raise ValueError("归档前沿与冷核快照不同")
    copyfile(frozen, RUN / frozen.name)
    wall.build()
    gate.main()
    run([HERE.parents[1] / "下层/编译"], check=True)


if __name__ == "__main__":
    main()
