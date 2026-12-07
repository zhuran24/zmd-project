"""正式整厂静态验收之后才触发双成品动态验收。编译现场集中在构建根。"""

import os
from unittest.mock import patch
from macro_common import BUILD, ROOT, output
import accept_factory


def recover(dest):
    original = accept_factory.joint_binary
    with patch.object(
        accept_factory, "joint_binary", lambda _: original(BUILD)
    ), patch.dict(
        os.environ, IP_CHECK=str(ROOT / "工具/公共驱动/target/release/ip-check")
    ):
        report = accept_factory.check_factory(dest / "封口.json", dest)
    output(dest / "满仓恢复.json", report)
    return report
