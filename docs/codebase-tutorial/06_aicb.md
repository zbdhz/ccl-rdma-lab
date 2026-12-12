# 第 6 章 用 AICB 生成训练负载

[上一章 · 读懂仿真结果](05_results.md) · [返回目录](index.md)

前几章用手写的 `allreduce.txt` 追踪了两次集合通信。这一章把 `-w` 的输入换成 AICB 生成的 Megatron 训练负载，沿用同一套 16 rank 拓扑和 RDMA 配置，观察模型参数如何变成通信操作。

## 源码路径与数据格式

1. **选定模型和并行度。** 本实验的 SimAI 提交 `0154b87` 将 `aicb` 子模块锁在 `23eec3c48ca2d2d93dd888a4c7b22ab4421e782f`。入口 `python -m workload_generator.SimAI_training_workload_generator` 调用 `get_params()`，根据模型参数创建 `MegatronModel`。本例用 16 个 rank，TP 为 16，PP 为 1，生成器计算出 `DP = 16 / (16 × 1) = 1`。 [子模块声明](../../SimAI/.gitmodules) · [Python 入口](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L935) · [并行参数计算](../../SimAI/aicb/utils/utils.py#L654)
2. **生成训练记录。** 本例关闭 `--aiob_enable`，进入 `SIMAI_workload.workload_generate()`。它遍历模拟模型，写出固定的计算耗时，再根据张量尺寸填入集合通信类型和字节数。启用 AIOB 时，另一条分支收集或读取计算性能数据，再填入耗时。本机的 CPU 生成流程用 `../.deps/aicb-venv/bin/python`，该环境装有 NumPy 和 pandas。生成日志里的 `Failed to import 'torch'.` 来自可选导入，随后生成器会打印成功写出的路径。 [固定耗时和通信量](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L579) · [AIOB 分支](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L952) · [可选导入](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L26)
3. **通过文本把负载交给 SimAI。** `dump_file()` 在当前工作目录下写入 `results/workload/*.txt`。第一行是 `HYBRID_TRANSFORMER_FWD_IN_BCKWD` 和并行参数，第二行是记录数，后续每行是一个 `Work_Item`。在 SimAI 侧，`AstraSimNetwork.cc` 将 `-w` 的值传给 `Sys`，`Workload::initialize_workload()` 按顺序读取名称、依赖字段、前向、输入梯度、权重梯度以及末尾更新时间。每个阶段占三列，依次为计算耗时、通信类型和字节数。 [字段定义](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L38) · [导出函数](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L841) · [参数入口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L243) · [传给 Sys](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L295) · [字段解析](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1273)

## 逐行核对本例负载

模型为单层 Transformer，隐藏维度 256，注意力头数 16，序列长度 32，全局批量和微批量均为 1。输入词表是 1,024，模型构造时将它补齐到 `128 × TP = 2,048` 的倍数。`embedding_norm` 则用原始 `args.vocab_size` 计算消息大小，所以这一行是 `1024 × 256 × 2 = 524288 B`。 [词表补齐](../../SimAI/aicb/utils/utils.py#L859) · [模型构造](../../SimAI/aicb/workload_generator/mocked_model/training/MockedMegatron.py#L619) · [embedding_norm 的生成](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L795)

`grad_norm` 是 13 条记录中的第一条。中间的两组字段分别是 `1 ALLGATHER 376832` 和 `1 NONE 0`，权重梯度组为 `1 REDUCESCATTER 753664`。

```text
grad_norm  -1  1 ALLGATHER 376832  1 NONE 0  1 REDUCESCATTER 753664  100
```

| 负载记录 | 文件里的通信 | 本例实际执行 |
| --- | --- | --- |
| `grad_norm` | 前向 AllGather 368 KiB，权重梯度 ReduceScatter 736 KiB | TP 执行 1 次 AllGather。DP 维度未启用，跳过 ReduceScatter |
| `layernorm` | 输入梯度 AllReduce 368 KiB | 1 次 AllReduce |
| `embedding_layer`、`attention_layer`、`mlp_layer` | 各有前向和输入梯度 AllReduce，每次 16 KiB | 6 次 AllReduce。单次字节数来自 `2 × 1 × 32 × 256` |
| `embedding_norm` | 前向 AllReduce 512 KiB | 1 次 AllReduce |
| `cross_entropy1` 至 `cross_entropy3`、`optimizer1` 至 `optimizer4` | 3 次 128 B 和 4 次 4 B 的前向 AllReduce | 7 次 AllReduce，前向调度将每次正数且不足 4096 B 的通信补到 4096 B |

核对 `grad_norm` 时，先看 `Workload.cc` 为权重梯度选择数据并行维度的位置，再看 `Layer.cc` 中 `dataset->active` 的判断。当前 `DP=1`，运行日志会出现 `all dims disabled, no weight grad collective for layer: grad_norm`。 [维度选择](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1074) · [权重梯度 ReduceScatter 分支](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L1543) · [前向小消息下限](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L811)

## 新人解释

从第 1 章的手写输入开始，你已经见过 `ALLREDUCE 1048576` 这种指令。AICB 做的第一步是从模型参数算出一批这样的指令。比如一份激活张量有 `1 × 32 × 256` 个元素，每个元素按 2 字节计，便得到 16 KiB 的通信规模。

TP 为 16，表示一份模型的张量计算由 16 个 rank 分担。这些 rank 要交换分片或合并局部结果。DP 为 1，表示只安排了一份数据并行副本。读负载时先找操作所属的并行组，再问这个组有多少成员。这样就能从同一行理解为什么 `grad_norm` 的前向 AllGather 会产生流，权重梯度 ReduceScatter 会被跳过。

训练记录、集合通信 stream 和 RDMA 流是三个不同的计数层级。`embedding_layer` 一行就会发出前向和输入梯度两次通信。每次 16 rank 的 Ring AllReduce 又会拆成 3,840 条流。跟踪一次通信时，先在负载里定位操作及阶段，再在详细流 CSV 里按 `collective` 字段查找对应的流。 [第 3 章 · SimCCL 拆流](03_simccl.md) · [第 5 章 · 结果验证](05_results.md)

## 练习 · 从模型参数跑到完成记录

在 `ccl-rdma-lab` 根目录执行。命令使用本机已有的 AICB 虚拟环境和已构建的仿真器，为训练负载创建独立的结果目录。

```bash
(
  set -euo pipefail
  lab_dir=$PWD
  python="$lab_dir/../.deps/aicb-venv/bin/python"
  mkdir -p "$lab_dir/results"
  run_dir=$(mktemp -d "$lab_dir/results/aicb-tutorial-XXXXXX")
  cd "$run_dir"

  PYTHONPATH="$lab_dir/SimAI/aicb" "$python" \
    -m workload_generator.SimAI_training_workload_generator \
    --frame Megatron --gpu_type A100 --model_name cpu-smoke \
    --world_size 16 --tensor_model_parallel_size 16 \
    --pipeline_model_parallel 1 --global_batch 1 --micro_batch 1 \
    --num_layers 1 --hidden_size 256 --num_attention_heads 16 \
    --seq_length 32 --vocab_size 1024 > generate.log 2>&1

  workload=(results/workload/*.txt)
  head -n 3 "${workload[0]}"
  cp "$lab_dir/inputs/SimAI.conf" "$lab_dir/inputs/topology.txt" .
  printf '0\n' > flow.txt
  printf '0\n' > trace.txt

  env -u AS_SEND_LAT -u SIMAI_FORCE_PROTO -u AS_PROTO_AWARE \
    AS_NVLS_ENABLE=0 AS_PXN_ENABLE=0 SIMAI_PAT_ENABLE=0 \
    SIMAI_PROTO_AWARE=1 SIMAI_DUMP_DETAILED_FLOWS=1 \
    timeout 180 "$lab_dir/SimAI/bin/SimAI_simulator" \
      -t 1 -w "${workload[0]}" -n topology.txt -c SimAI.conf > run.log 2>&1

  rg 'Total streams finished|Percentage of finished streams|all dims disabled.*grad_norm' run.log
  "$python" - <<'PY'
import csv
from collections import Counter

with open("ncclFlowModel_detailed_flows.csv", newline="") as flow_file:
    flows = Counter(row["op"] for row in csv.DictReader(flow_file))
with open("fct.txt") as fct_file:
    completions = sum(1 for line in fct_file if line.strip())

assert flows == {"2": 1920, "3": 57600}, flows
assert sum(flows.values()) == completions == 59520, completions
print(f"AllGather flows: {flows['2']}; AllReduce flows: {flows['3']}")
print(f"RDMA completions: {completions}")
PY
  printf 'Results: %s\n' "$run_dir"
)
```

**参考答案**　生成的文件有 13 条训练记录，仿真日志报告 16 个 stream 已完成，完成率为 100%。`op` 值来自 `ComType` 枚举。1 次 Ring AllGather 产生 `8 × 16 × 15 = 1920` 条流，15 次 Ring AllReduce 产生 `15 × 8 × 16 × 30 = 57600` 条流，合计 59,520 条，与 `fct.txt` 的完成记录数一致。 [通信操作枚举](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Common.hh#L21)

后续改变并行度时，要继续核对实际组构建和被启用的维度；当前网络入口的 Mock NCCL 建组使用 `PP_size=1`。更深入的对象关系见[第 7 章](07_runtime_and_data.md)，可复现实验方法见[第 9 章](09_experiments.md)。

[上一章 · 结果与验证](05_results.md) · [下一章 · 运行时对象与数据交接](07_runtime_and_data.md)
