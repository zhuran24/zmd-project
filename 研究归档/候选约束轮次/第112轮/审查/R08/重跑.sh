#!/bin/bash
# 依次：候选自带门禁、候选扫真图、自己写的扫真图、两份对照加合同门禁、几何反例。绑核避开 16–19
cd "$(dirname "$0")"; export PYTHONDONTWRITEBYTECODE=1; T="taskset -c 8-15,20-23"; G="../../00-Claude-检查方案与门禁"
$T python3 -B ../../候选/scripts/verify_c16.py > 候选自检_输出.txt 2>&1; echo "退出 $?" >> 候选自检_输出.txt
$T python3 -B $G/扫.py ../../候选/scripts/verify_c16.py 24 11 > 候选扫_输出.txt 2>&1
$T python3 -B $G/咬合.py ../../候选/scripts/verify_c16.py > 候选咬合_输出.txt 2>&1
$T python3 -B $G/扫.py 独立C16.py 24 11 > 独立扫_输出.txt 2>&1
$T python3 -B 比真图.py 11 24 > 比真图_输出.txt 2>&1
$T python3 -B 几何反例.py 11 3000 1000 > 几何反例_输出.txt 2>&1
echo 完 > 完.txt
