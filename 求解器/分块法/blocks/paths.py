"""源码与运行产物分开，路径在写入前解析软链接。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def outside_repo(path: Path) -> Path:
    path = path.expanduser().resolve()
    for parent in (path, *path.parents):
        if parent == ROOT or ((parent / ".git").exists() and (parent / "求解器/分块法").is_dir()):
            raise ValueError(f"请把运行和编译产物保存在代码仓库以外 {path}")
    return path
