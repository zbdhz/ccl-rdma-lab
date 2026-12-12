# 第 3 章 SimCCL 如何把集合通信拆成流

一次 `ALLREDUCE` 只给出参与组、消息大小和操作类型。SimCCL 的 `src/mock/v2.30` 提供 NCCL 行为模型，选择算法与协议，确定通信邻居和 channel，再生成带依赖的点对点流。上一章的 `Sys::generate_collective_phase()` 把流模型交给 SimAI 的 `NcclFlowModel` 执行。[第 2 章](02_workload.md) · [Sys.cc 的 NcclFlowModel 分支](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1171)

## 从通信组到流依赖图

1. `Sys` 根据当前 `Layer` 和执行阶段选择对应的 `MockNcclComm`。`MockNcclComm` 代表一个 rank 在某个 TP、DP 或 EP 通信组里的视角，再向共享的 `MockNcclGroup` 获取算法信息和流模型。[Sys.cc 的模型请求](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1432) · [MockNcclChannel.cc 的转发](../../SimAI/SimCCL/src/mock/v2.30/MockNcclChannel.cc#L63)
2. `MockNcclGroup::get_algo_proto_info()` 根据通信类型、组信息、GPU 类型、消息大小和开关选择算法及协议。当前 A100 TP AllReduce 走 Ring，冒烟 CSV 中 `algorithm=1` 对应 Ring，`protocol=0` 对应 NCCL LL。协议字段随流传递并参与前端发送延迟的选择。ns-3 中的 RDMA 传输使用网络配置中的参数。[算法选择](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2281) · [协议选择](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2427) · [枚举常量](../../SimAI/SimCCL/src/mock/v2.30/MockNccl.h#L19) · [前端发送延迟](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L129)
3. `MockNcclGroup::getFlowModels()` 按通信组、组 ID、负载记录索引、阶段、操作和消息大小缓存结果，返回当前 rank 的视图。Ring AllReduce 的生成函数对每条 channel 生成两段，每段各有 `nRanks-1` 步，分别对应 ReduceScatter 和 AllGather。[流模型缓存](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L287) · [Ring AllReduce 生成](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1300)

| 对象 | 含义 |
| --- | --- |
| channel | SimCCL 中用于并行传输的逻辑通道，各 channel 有自己的 ring 邻居关系 |
| chunk | 单条 Ring flow 大小按 `data_size / nRanks / nChannels` 计算；此生成器的 `chunk_id` 随环步骤递增，基线为 0–29 |
| `SingleFlow` | 某一步的一次点对点发送，含 src、dest、字节数、channel、chunk 和依赖字段 |
| parent / child | 流依赖的上下游关系，接收完成可以解锁后继流，构成有向无环图 |

`channel_id` 属于 SimCCL 拆分出的逻辑通道。RDMA rail 和模拟链路由 ns-3 的拓扑与路由决定。这里有 8 个 channel 和 8 条 RDMA rail。分析特定的 `src → dest` 时，网络路径应从拓扑和路由查起。[SingleFlow 定义](../../SimAI/SimCCL/src/mock/v2.30/MockNcclChannel.h#L25) · [拓扑输入](../../inputs/topology.txt)

冒烟的每次 AllReduce 使用 16 个 rank、8 个 channel 和 30 个 ring 步。每个 rank 每步在每条 channel 上有 1 次发送，总数为 `16 × 8 × 30 = 3,840`。每条 ring 的一圈有 2 条跨服务器边，跨服务器数为 `2 × 8 × 30 = 480`。两次 AllReduce 合计 7,680 条，其中跨服务器 960 条。1 MiB 和 4 MiB 分别得到 8 KiB 和 32 KiB 的单流大小。[冒烟结果](../validated-smoke-summary.json)

### 流表字段怎样读

`dumpDetailedFlowModels()` 从发送端视图写出每条流的一行。`data_size` 是该集合通信的消息规模，`flow_size` 是当前点对点发送的字节数。`parent_flow_ids` 写入前置流 ID，按这些 ID 可在流表中回查依赖。`prev_flow_ids` 写入 `SingleFlow::prev`，内容是前驱 **rank ID**。遇到多个值时，导出函数在同一列内用分号连接。[CSV 导出实现](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2472)

当前 1 MiB 样例的 flow 16 从 rank 0 发往 rank 1，依赖 flow 15。flow 15 从 rank 15 发往 rank 0。flow 16 的两列恰好都显示 `15`，前一列定位 flow 15，后一列定位 rank 15。再看 flow 15 自己的行，依赖字段为空，前驱 rank 字段为 `14`。

## 回调如何推进流和集合通信

- `NcclFlowModel::run(StreamInit)` 先注册接收，再将没有 parent 的首个 chunk 放入可发送队列，同一逻辑 QP 上后续的独立任务可以进入等待队列。[初始化事件](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L224)
- `NcclFlowModel::ready()` 准备 `sim_request` 和 `ncclFlowTag`，封装 flow ID、channel、字节数、后继流 ID 和算法协议，调用 `Sys::front_end_sim_send()`。接收侧用 `front_end_sim_recv()` 为匹配的消息注册回调。[发送请求](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L518) · [接收注册](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L338)
- 回调经 `Sys::handleEvent()` 回到 `StreamBaseline` 和当前算法。接收事件递减后继流的依赖计数，到零时把后继流放入发送流程。发送完成事件 `PacketSentFinshed` 释放该 channel 和这对端点的逻辑 QP，取出排队的任务。[接收回调](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L150) · [发送回调](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L276) · [Sys.cc 的回调入口](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L2050)
- 当前 phase 的所有 channel 和接收计数归零后，`NcclFlowModel::exit()` 推进 stream 的 phase。没有后续 phase 时，`Sys::proceed_to_next_vnet_baseline()` 将 stream 的完成情况交给 `DataSet`，再由 `DataSet` 汇总并通知 `Layer`。[阶段结束判断](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L428) · [stream 完成处理](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1749)

## 新人解释

把 Ring 看成一圈 rank 按次序传递数据分片。某个 rank 收到上一跳的数据后，才能发出依赖这份数据的下一跳。SimCCL 写下谁发给谁、发多少、每一跳要等谁。SimAI 启动当前可执行的流，再根据 ns-3 的完成回调继续执行后面的流。

把 AllReduce 分成两步看。ReduceScatter 将同一分片来自不同 rank 的值逐步合并，结束时每个 rank 拿到完整结果的一部分。AllGather 把这些已合并的分片传给全组，最后每个 rank 都拿到完整结果。仿真追踪这两阶段交换的字节和时序。

## 练习 验证拆流公式

在仓库根目录运行下面的只读命令。此冒烟拓扑中的 rank 0–7 和 8–15 分属两个服务器，因此对 src 和 dest 除以 8 并取整就能判断流是否跨服务器。

```bash
python3 - <<'PY'
import csv
from collections import defaultdict

counts = defaultdict(lambda: [0, 0, set(), set()])
with open("results/latest/ncclFlowModel_detailed_flows.csv") as source:
    for row in csv.DictReader(source):
        src, dst = int(row["src"]), int(row["dest"])
        summary = counts[int(row["data_size"])]
        summary[0] += 1
        summary[1] += src // 8 != dst // 8
        summary[2].add(int(row["channel_id"]))
        summary[3].add(int(row["flow_size"]))
        if row["flow_id"] in {"15", "16"}:
            print("flow", row["flow_id"], src, dst,
                  "parents", row["parent_flow_ids"] or "-",
                  "prev ranks", row["prev_flow_ids"] or "-")

for data_size, (total, cross, channels, sizes) in sorted(counts.items()):
    print(data_size, total, cross, len(channels), sorted(sizes))
PY
```

**答案**　计数行分别为 `1048576 3840 480 8 [8192]` 和 `4194304 3840 480 8 [32768]`。前面的两条流记录可核对 rank 15 → rank 0 的 flow 15 是 rank 0 → rank 1 的 flow 16 的 parent。

下一章从 `ASTRASimNetwork::sim_send()` 继续跟踪，查看每条流怎样进入 ns-3 的 RDMA 队列，以及发送和接收完成如何回到 SimAI。[第 4 章](04_rdma.md)
