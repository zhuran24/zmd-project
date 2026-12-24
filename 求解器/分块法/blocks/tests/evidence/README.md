# 验收样本

这里四份 JSON 是用仓库中的真实参照图、公共驱动和规则模拟器跑出的原始报告。两份图只各自生产一种成品。单品检查应通过，双品检查应失败。没有把两份报告相加当作双品合格。

在项目根目录执行以下命令。工具路径来自 `blocks/运行 --prepare` 的输出，结果写在仓库外。以下示例采用未设置外部工具路径时的默认编译目录。

```bash
dir="$HOME/zmd-work/runs/blocks-reference"
out="$HOME/zmd-work/build/blocks/cargo/release"
mkdir -p "$dir"
for line in 电池线 胶囊线; do
  if [[ $line == 电池线 ]]; then
    spec=(高容谷地电池 3 5)
  else
    spec=(精选荞愈胶囊 11 20)
  fi
  input="求解器/分块法/参照图/$line/清单.json"
  工具/限内存 "$out/ip-check" "$input" "$dir/$line.json" 蓝铁矿,源矿 "${spec[@]}"
  工具/限内存 "$out/joint-probe" "$input" "$dir/joint-$line.json"
done
```

`test_acceptance.py` 中的离线反例只修改了内存里读回的一条离线结果。该测试的双品通过分支用构造数据单独检验状态组合，不能据此声称已有双品达标图。
