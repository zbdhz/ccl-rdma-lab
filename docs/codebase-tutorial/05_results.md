# 第 5 章 用输出验证联合仿真

一次运行同时留下集合通信统计、逻辑流模型和 RDMA 完成记录。读结果时先确认每个文件的记录对象，再对照不同层的计数和时间。

## 输出文件与数据来源

| 文件 | 记录对象 | 源码入口 |
|---|---|---|
| `ncclFlowModel_EndToEnd.csv` | 开头两行是工作负载汇总，后面的表按 Layer 报告各阶段的计算时间、暴露通信时间和总通信时间，末尾还有汇总行 | [Workload::report](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L122) · [逐层报表](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L432) |
| `ncclFlowModel_detailed_flows.csv` | 每行一条逻辑流，`data_size` 是集合消息尺寸，`flow_size` 是该流的载荷。另有 rank、channel 和依赖字段 | [SimCCL 流导出](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2472) |
| `fct.txt` | 每行一条完成的 RDMA QP，记录源和目的 IP、源和目的端口、载荷、QP 启动时刻、完成耗时、独立流估计耗时 | [qp_finish](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339) |
| `run.log` | 调度和仿真日志，包括完成的上层 stream、进度与每 rank 收发量 | [Workload 完成检查](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L211) · [sim_finish](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L74) |
| `summary.json` | 固定冒烟案例的验证摘要，测试通过后生成 | [verify-results.py](../../verify-results.py#L11) |

端到端 CSV 的时间读作 **µs**。例如，`allreduce_1MiB` 一行的 `fwd total comm` 是 `255.894000`。FCT 的最后三列依次是 QP 启动时刻、从启动到完成的时长、独立流估计时长，本版本以 **ns** 表示。QP 启动发生在前端模拟的发送启动延迟之后，因此单 QP 的 FCT 从更晚的时间点计起。集合通信耗时还体现流之间的依赖和并发进度。[逐层时长换算](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L468) · [QP 时间戳](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-queue-pair.cc#L24) · [FCT 输出](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339)

`fwd exposed comm` 表示前向阶段因等待通信完成而停顿的时间。`fwd total comm` 表示该阶段的通信历时。通信能够与计算重叠时，等待时间可以更短。这个冒烟负载的两次 AllReduce 都在前向阶段阻塞等待，因此两列数值相等。[等待与通信时间输出](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L448)

详细流 CSV 按流模型导出顺序写出，FCT 按 QP 完成顺序追加。逐流关联需要桥接层的 `(sport, src, dst) → flowTag`，冒烟脚本则按流数、字节数及大小分布做总体核对。本构建中 `_QPS_PER_CONNECTION_=1`，每条已执行流对应一个 QP。[SendFlow 关联表](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L107) · [验证条件](../../verify-results.py#L12)

## 推导与基线对照

16 个 rank 的 Ring AllReduce 分为 ReduceScatter 和 AllGather 两阶段，每段有 15 步。每 rank 在每个阶段累计发送消息的 `15/16`，所以对每 rank 消息大小 `M`，全组发送的应用载荷为 `16 × 2 × (15/16) × M = 30 × M`。这个量按源 rank 计一次，不包含包头、确认包和交换机重复转发的链路字节。[Ring 拆流](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1300) · [验证公式](../../verify-results.py#L19)

| 项目 | 1 MiB / rank | 4 MiB / rank | 合计 |
|---|---:|---:|---:|
| SimCCL 逻辑流 | 3,840 | 3,840 | 7,680 |
| 跨服务器流 | 480 | 480 | 960 |
| 分片载荷 | 8,192 B | 32,768 B | 按操作分别统计 |
| 全组流载荷 | 31,457,280 B | 125,829,120 B | 157,286,400 B |
| 前向通信耗时 | 255.894 µs | 275.912 µs | 按操作分别读取 |

两次操作合计，每 rank 发送和接收各 9,830,400 B。上层日志报告的是 rank 0 本地完成的 2 个 stream，后端 FCT 则汇集全部 rank 的 7,680 条 QP 完成记录。跨服务器流通过 `src // 8 != dest // 8` 识别，这个判定使用当前的连续 rank 编号和每服务器 8 rank 的布局。[基线摘要](../validated-smoke-summary.json) · [本地 stream 统计](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L28) · [验证源码](../../verify-results.py#L19)

详细流表在生成流模型时导出，命中缓存后不会为每次执行重复导出。基线中逻辑流数与 QP 数一致；增加迭代复用或多 QP 后，要依据实际调用实例重新定义完成度。用于联合优化的指标和观测缺口见[第 9 章](09_experiments.md#93-应该测什么以及现在能测到什么)。

## 新人解释

三份结果对应三个问题。端到端报表告诉你“这次集合通信用了多久”。详细流报表告诉你“通信模型安排了多少次发送，每次发多大”。FCT 告诉你“每个队列对从开始传输到完成用了多久”。环上的部分发送可以同时进行，也有发送要等上一步完成，所以理解总耗时要看集合通信的时序。把所有 FCT 相加得到的是所有 QP 耗时的总和。

## 练习 从两个文件独立统计流量

在实验根目录、完成冒烟测试后运行。第一条命令按逻辑流大小汇总，第二条命令按 QP 载荷汇总。

```bash
awk -F, 'NR > 1 { count[$10]++ } END { for (size in count) print size, count[size] }' \
  results/latest/ncclFlowModel_detailed_flows.csv | sort -n
awk '{ count[$5]++ } END { for (size in count) print size, count[size] }' \
  results/latest/fct.txt | sort -n
```

两条命令都应打印 `8192 3840` 和 `32768 3840`，数量乘以相应载荷后相加得到 157,286,400 B。仓库还提供面向此固定负载的 `python3 verify-results.py results/latest`，它会重新核验并写入该运行目录的 `summary.json`。[验证脚本](../../verify-results.py#L11)

第 6 章把同一拓扑和结果读法用到多条训练操作上。[第 6 章](06_aicb.md)
