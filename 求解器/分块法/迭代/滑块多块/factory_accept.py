"""在本案资源域启动归档双品探针、公共驱动和满仓恢复测试。"""
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
from common_u import BUILD, HERE, output
import accept_factory


def recover(dest):
    compile_probe = accept_factory.joint_binary
    tmpdir = os.environ["TMPDIR"]
    driver = HERE.parents[3] / "工具/公共驱动/target/release/ip-check"

    def run(command, **options):
        if "env" in options:
            # 归档编译器会给 Cargo 单独指定临时根，统一回到本批临时目录。
            options["env"] = dict(options["env"], TMPDIR=tmpdir)
        return subprocess.run(command, **options)

    with patch.object(accept_factory, "joint_binary", lambda _: compile_probe(BUILD)), \
         patch.object(accept_factory, "subprocess", SimpleNamespace(run=run)), \
         patch.dict(os.environ, IP_CHECK=str(driver)):
        report = accept_factory.check_factory(dest / "封口.json", dest)
    output(dest / "满仓恢复.json", report)
    return report
