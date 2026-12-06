"""本次实验的仓外运行目录。"""
from pathlib import Path

RUN = Path.home() / "zmd-work/runs/分块迭代-二维树表"


def batch_path(value):
    path = Path(value).expanduser().resolve()
    if path == RUN.resolve() or not path.is_relative_to(RUN.resolve()):
        raise ValueError("运行批目录必须在二维树表专用运行根下")
    return path
