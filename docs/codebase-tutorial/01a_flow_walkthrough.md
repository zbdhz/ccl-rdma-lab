# 源码走读 从 flow 7 到 flow 24

沿 [第 1 章](01_smoke.md) 的 1 MiB Ring AllReduce，跟踪 channel 0 上的两次发送。第一个是 rank 7 向 rank 8 发 8 KiB，第二个是 rank 8 向 rank 9 发 8 KiB。走读目标是找到代码在哪一行把 “flow 7 已完成” 变成 “flow 24 可以发了”。

## 1. 从实测流表选中两个对象

在实验根目录执行。首次阅读时可以先跑 `./run-smoke.sh` 生成结果。

```bash
run=results/latest
awk -F, 'NR==1 || ($3==1048576 && $6==0 && ($7==7 || $7==24))' \
  "$run/ncclFlowModel_detailed_flows.csv"
```

| 流 ID | channel | 源 → 目的 | 载荷 | chunk_id | parent_flow_ids | prev_flow_ids |
|---:|---:|---|---:|---:|---|---|
| 7 | 0 | 7 → 8 | 8,192 B | 0 | 空 | 6 |
| 24 | 0 | 8 → 9 | 8,192 B | 1 | 7 | 7 |

读 SimCCL 的 `genAllReduceRingFlowModels()`，先找 `chunksize` 的表达式，把本例的 `data_size=1048576`、`nranks=16`、`ringchannels.size()=8` 代入，就得到两行的 `flow_size=8192`。再找 `dumpDetailedFlowModels()`，比较它写出最后两列用的成员。flow 7 的前置**流**列表为空，但其源 rank 7 在环上的上一跳仍是 **rank** 6，所以两个字段分别为空和 `6`。flow 24 的两个字段恰好都为 `7`，含义分别为前置 flow 7 和上游 rank 7。[Ring 拆流](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1330) · [CSV 写入](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2494)

## 2. 看 SimAI 怎么选出第一条可发的流

打开 `NcclFlowModel::init_indegree_mapping()`。它只给当前 rank 发出的流建立入度，初值取 `parent_flow_id.size()`。因此 rank 7 上的 `indegree_mapping[7]` 初值为 0，rank 8 上的 `indegree_mapping[24]` 初值为 1。这里的入度就是还要等几条前置流。[入度初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L127)

`run(StreamInit)` 先注册接收，再扫描当前 rank 的流。用实际行代入两个关键条件。

```cpp
if (flow_model.second.src != id) continue;
// 进入当前 channel 且 parent 列表为空的分支后
if (flow_model.second.chunk_id == 0) {
    // 初始化该 channel 和端点对的逻辑发送槽位
    insert_packets(j, flow_model.second.flow_id);
}
```

这是节选。rank 7 的 flow 7 满足 `src == id`、parent 为空、`chunk_id == 0`，因此会执行 `insert_packets(0, 7)`。rank 8 的 flow 24 有 parent 7，这一轮扫到它时会跳过提交。继续点进 `insert_packets()`，看它如何把 `f.dest=8` 和 `f.flow_size=8192` 装进 `MyPacket`，再交给 `release_packets()`。后面的 `General` 事件进入 `ready(0, 7)`，这里的 `MyPacket` 仍承载整条流的字节数。[StreamInit 分支](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L240) · [insert_packets](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L450) · [General 事件](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L139)

## 3. 将 flow ID、匹配 tag 和 RDMA 端口分开看

`ready()` 从包队列取出条目，用 `sim_request` 把流交给前端。查下面三组字段，它们分别在不同位置作为查找键。

| 字段 | 本例的值 | 下一处使用位置 |
|---|---|---|
| `(channel_id, current_flow_id)` | `(0, 7)` | SimAI 根据这个二元组查流模型 |
| `(tag_id, src, dst)` | `(0, 7, 8)` | 发送和接收事件匹配。首层、channel 0、chunk 0 代入 `tag_id` 公式得 0 |
| `(sport, src, dst)` | `(10000, 7, 8)` 对应这对端点的首个 QP | `SendFlow()` 保存映射，QP 完成时取回 `flowTag` |

`ready()` 还把后继列表放进 `flowTag.tree_flow_list`。名称里有 `tree`，但它在本例里携带 Ring 的后继 flow 24。网络调用经过 `Sys::front_end_sim_send()`、`Sys::sim_send()` 和 `ASTRASimNetwork::sim_send()`，最后由 `SendFlow()` 按端点对取出并递增端口。[请求打包](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L568) · [Sys 调用网络接口](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L516) · [前端调用](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L107) · [端口计数初值](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L1017) · [建立映射](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L110)

进入 `SendFlow()` 后，手算同服务器条件。`7 / 8` 整除得到 0，`8 / 8` 得到 1，于是 `same_node=false`。详细流 CSV 中 `algorithm=1`、`protocol=0`，对应 Ring、LL，走跨服务器表得到启动延迟 `9300 ns`。标准冒烟脚本清除了 `AS_SEND_LAT`，所以前端用这个值安排 `RdmaClient` 的启动。当前 `_QPS_PER_CONNECTION_ = 1`，整条 8,192 B 流交给一个 QP，再由后端按每包载荷上限组包。[发送延迟与 RDMA 应用](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L143) · [实际组包](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L687)

## 4. 跟着完成回调找到解除依赖的那一行

源端处理最后一个 ACK 时，会判断 `qp->IsFinished()`，随后触发 `QpComplete`。前端绑定的 `qp_finish()` 写入 FCT，用 QP 的源端口和两个 rank 取回 `flowTag`，再调用 `notify_receiver_receive_data()`。匹配到此前登记的接收时，它把实际 `flowTag` 交给回调。若接收登记较晚，代码先缓存到达信息，再由后续的 `sim_recv()` 匹配。两条路径都会把已完成流的信息交给接收侧的 SimAI。[ACK 完成判断](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L514) · [trace 绑定](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L936) · [qp_finish](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339) · [接收匹配](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L206) · [迟到的接收登记](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L134)

从 `Sys::handleEvent()` 跟进 `StreamBaseline::consume()`，它把 `PacketReceived` 交给当前 phase 的 `NcclFlowModel::run()`。对 rank 8 来说，`received_flow_id=7`，`next_flow_list` 含 flow 24。看到下面这个分支时，把 `next_flow_id` 换成 24，在纸上减一次。[Sys 事件分发](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L2072) · [StreamBaseline::consume](../../SimAI/astra-sim-alibabacloud/astra-sim/system/StreamBaseline.cc#L59)

```cpp
if (--indegree_mapping[next_flow_id] == 0) {
    // 源码在这里读取流对象并退出临界区
    insert_packets(channel_id, next_flow_id);
}
```

`indegree_mapping[24]` 从 1 变为 0，触发 `insert_packets(0, 24)`，下一跳由 rank 8 发往 rank 9。网卡还会发出单独的 `SendComplete` 回调，它推进发送侧的槽位与等待队列。沿 flow 7 → flow 24 的依赖看的是接收侧 `PacketReceived`。[接收事件与减入度](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L150) · [发送完成分支](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L276)

## 5. 对照实际 FCT

```bash
awk '$1=="0b000701" && $2=="0b000801" && $3==10000' results/latest/fct.txt
```

本机输出为 `0b000701 0b000801 10000 100 8192 10310 6652 7539`。第六列是 QP 在模拟时钟上的启动时刻 **10,310 ns**，第七列是启动之后 **6,652 ns** 的完成耗时，因此完成时刻为 **16,962 ns**。第八列是独立流估计耗时。详细流 CSV 与 FCT 使用不同的键，跨文件核对需要端点与端口的映射。[FCT 写入](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L348)

## 新人解释

flow 24 有一个前置条件。它要用的数据来自 flow 7，所以 rank 8 先把它标成“还要等一条”。ns-3 确认 flow 7 传完后，把带有后继列表的完成事件交回 rank 8。rank 8 把“还要等一条”减成零，这时才把 flow 24 放进发送流程。读类似的异步代码时，沿着变量看三次就能串起来。找它**在哪里创建**、**用什么键匹配**、**在哪个回调里改变状态**。
