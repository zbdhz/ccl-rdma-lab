# 第 4 章 ns-3 RDMA 如何执行一条流

上一章的 SimCCL 负责生成通信流和依赖。ns-3 接到一条就绪流后，要沿拓扑逐包传输，模拟端口排队、拥塞反馈与 ACK，再把完成事件交回 SimAI。

## 拓扑和转发表

`SetupNetwork` 将拓扑首行 `27 8 2 9 40 A100` 读为节点总数、每台服务器的 GPU 数、NVSwitch 数、普通交换机数、链路数和 GPU 型号。第二行先列两个 NVSwitch 的节点 ID，再列九个普通交换机 ID。后面每行描述一条链路，依次是源节点、目标节点、速率、传播时延和丢包率。代码用 `QbbHelper` 按这些行安装双向链路和网卡。[拓扑文件](../../inputs/topology.txt#L1) · [common.h 的拓扑解析](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L694) · [Qbb 链路安装](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L767)

- **服务器内**。rank 0–7 各自连接 NVSwitch 16，rank 8–15 各自连接 NVSwitch 17。这 16 条链路的速率是 2,400 Gbps，单链路传播时延为 25 ns。
- **服务器间**。rank `i` 和 rank `i + 8` 接入同一台 Leaf `18 + i`，其中 `i` 从 0 到 7。8 台 Leaf 各有一条链路连到 Spine 26。rank 到 Leaf 的 16 条接入链路和 Leaf 到 Spine 的 8 条上联均为 100 Gbps、500 ns。[拓扑文件](../../inputs/topology.txt#L2)

```mermaid
flowchart LR
    R0["rank 0"] --- N16["NVSwitch 16"] --- R1["rank 1"]
    R7["rank 7"] --- L25["Leaf 25"] --- S26["Spine 26"] --- L18["Leaf 18"] --- R8["rank 8"]
    R7 --- N16
    R8 --- N17["NVSwitch 17"]
    R0 --- L18
```

上图只画出三条示例路径涉及的连接。rank 0 到 rank 1 经 NVSwitch 16，rank 0 到 rank 8 经 Leaf 18，rank 7 到 rank 8 经 Leaf 25、Spine 26 和 Leaf 18。[链路列表](../../inputs/topology.txt#L3)

`CalculateRoute` 从每个 GPU 节点做反向广度优先搜索，记录最短跳数的候选下一跳，并对同等跳数的路径优先保留经过 NVSwitch 的下一跳。`SetRoutingEntries` 把候选项装入交换节点和端点网卡的转发表。端点 `RdmaHw::GetNicIdxOfQp` 根据目的地址查表，同服务器的 GPU 使用 NVSwitch 表，跨服务器流使用普通网络表。在普通交换机上，`SwitchNode::GetOutDev` 对地址和端口做 ECMP 哈希，选出一个出口接口。[路由搜索](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L242) · [转发表安装](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L310) · [网卡选择](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L243) · [交换机选出口](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-node.cc#L63)

## 从 SimCCL 流到网络包

1. `ASTRASimNetwork::sim_send` 按 tag、源 rank 和目的 rank 保存发送回调，再调用 `SendFlow`。`SendFlow` 为这对 rank 分配源端口，用源端口和两端 rank 保存 `flowTag`，供完成回调找回流 ID、通道和依赖。当前 `_QPS_PER_CONNECTION_` 为 1，每条就绪流创建一个 QP。QP 是 RDMA 的队列对，在这里维护待发送字节、发送窗口和序号等状态。[sim_send](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L107) · [QP 数量](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L21) · [SendFlow](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L107)
2. `SendFlow` 根据算法、协议和是否跨服务器从纳秒表选发送启动延迟，再用 `NanoSeconds(send_lat)` 安排 `RdmaClient` 启动。当前 Ring、LL 协议的表值是服务器内 7,200 ns、服务器间 9,300 ns。`AS_SEND_LAT` 可覆盖这个值，标准冒烟脚本清除该变量并使用表值。QP 的初始窗口可用路由计算得出的 BDP 设置。当前 `HAS_WIN=1`，文件虽写 `GLOBAL_T=0`，`ReadConf()` 读取后却将它强制设为 1，实际使用全局 `maxBdp` 和 `maxRtt`。[发送延迟表](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L129) · [调度和窗口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L184) · [GLOBAL_T 覆盖](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L565) · [RTT 和 BDP 计算](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L953) · [冒烟脚本](../../run-smoke.sh#L10)
3. `RdmaClient::StartApplication` 经 `RdmaDriver` 调用 `RdmaHw::AddQueuePair`，将 QP 挂到选中的网卡。网卡出队时，`GetNxtPacket` 按剩余字节和 `PACKET_PAYLOAD_SIZE` 构造数据包，添加序号、UDP、IPv4 和 PPP 头。当前每包最大载荷为 9,000 B。`QbbNetDevice::TransmitStart` 按实际包长和链路速率计算串行发送时间，`QbbChannel::TransmitStart` 再加上传播延迟来安排对端接收事件。[RdmaClient 入口](../../SimAI/ns-3-alibabacloud/simulation/src/applications/model/rdma-client.cc#L127) · [创建 QP](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L272) · [组包](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L687) · [网卡发送](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L592) · [信道投递](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-channel.cc#L92)

## 排队、ECN 和 PFC

普通交换机在 `SwitchNode::SendToDev` 查出口并进行入队检查，`SwitchMmu` 维护缓冲区占用。入队时，PFC 根据入口优先级队列和共享缓冲的占用决定是否暂停上游。队列下降到恢复条件后，交换机发出恢复帧。上游 `QbbNetDevice::Receive` 根据 PFC 帧暂停或恢复相应优先级的发送。[交换机入队](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-node.cc#L107) · [PFC 阈值](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-mmu.cc#L76) · [PFC 接收](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L469)

`ENABLE_QCN=1` 在本实验中打开普通交换机的 ECN 标记。交换机从出口队列取包时，用 `KMIN_MAP`、`KMAX_MAP` 和 `PMAX_MAP` 提供的阈值和概率判断是否标记数据包。目的端 `ReceiveUdp` 生成 ACK 或 NACK，并在响应中携带拥塞指示。源端 `ReceiveAck` 检查拥塞指示，`CC_MODE=1` 时调用 `cnp_received_mlx`，进入本模型的 Mellanox 风格 DCQCN 调速逻辑。PFC 的暂停以相邻端口和优先级为单位，DCQCN 的速率控制以发送端 QP 为单位。[实验配置](../../inputs/SimAI.conf#L1) · [ECN 标记](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-node.cc#L199) · [ECN 阈值判断](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-mmu.cc#L99) · [生成 ACK](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L418) · [处理 ACK](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L514)

## 发送回调和 QP 完成回调

- **发送回调**。网卡发包路径经 `SendCallback` 调用 `RdmaHw::SendPacketComplete`，再通过驱动的 `SendComplete` trace 进入 `send_finish`。当前源码使用包总长大于 60 B、小于 9,000 B 的条件安排 GPU 端发送回调。前端依据 `flowTag` 找到发送方事件，经 `Sys::handleEvent` 触发 `PacketSentFinshed`，集合通信执行器随即释放对应通道和 peer 的发送槽位。[网卡回调条件](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L612) · [SendPacketComplete](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L391) · [发送事件桥接](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L387) · [槽位释放](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L276)
- **QP 完成回调**。最终 ACK 到达源端后，`ReceiveAck` 更新 QP 累计确认字节。全部载荷已确认时，`QpComplete` 触发驱动 trace，进入 `qp_finish` 写出 FCT，再以源端口和两端 rank 取回 `flowTag`。随后 `notify_receiver_receive_data` 将完成字节与 `sim_recv` 注册的接收匹配，或暂存已到达的字节以待注册。接收事件把依赖完成状态交还给 SimCCL 流执行器。[ACK 完成条件](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L514) · [QpComplete](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L633) · [trace 绑定](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L936) · [qp_finish](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339) · [接收匹配](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L207)

`fct.txt` 每行记录一个已完成的 QP。八列依次为源 IP、目的 IP、源端口、目的端口、载荷字节数、QP 启动时间、QP 完成耗时、独立发送耗时估算。最后三列在本构建中使用纳秒。计时从 QP 对象创建开始，到源端处理最终 ACK 时结束。`SendFlow` 安排的启动延迟发生在创建 QP 之前，属于上层集合通信计时的一部分。最后一列由基准 RTT 和按瓶颈带宽计算的序列化时间估出。[FCT 写入](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339) · [QP 起点](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-queue-pair.cc#L24)

## 新人解释

先看一条 8 KiB 的 `7 → 8` Ring 流。SimCCL 决定这些字节什么时候可以发送。`SendFlow` 在模型的启动延迟后建立 QP。由于 8 KiB 低于载荷上限，QP 用一个数据包发出这段载荷。包经过 rank 7 的网卡、Leaf 25、Spine 26 和 Leaf 18，到达 rank 8。根据信道事件安排，每一跳各自支付传输与传播时间，交换机出口也可能排队。rank 8 发回 ACK，rank 7 确认全部字节后，前端写下一行 FCT 并通知集合通信执行器。[队列与发送](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L290) · [接收和 ACK](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L418)

如果多个发送方同时争用同一交换机出口，后到的包会排队。ECN 给包加上拥塞标记，让源端通过 DCQCN 调低该 QP 的发送速率。缓冲压力达到 PFC 阈值时，交换机会请求相邻设备暂时停发指定优先级。两者分别影响端到端的发送速率和单跳的发送暂停。

## 练习 跟踪一条跨服务器流

在已运行过标准冒烟测试的仓库根目录查找 1 MiB AllReduce 中通道 0 的首个 `7 → 8` 分块，再找同一对端点的首个 QP。沿拓扑确定途经的交换机，并读出 QP 启动时间和完成耗时。

```bash
run=results/latest
awk '($1 == 7 && $2 == 25) ||
     ($1 == 25 && $2 == 26) ||
     ($1 == 18 && $2 == 26) ||
     ($1 == 8 && $2 == 18)' "$run/topology.txt"
awk -F, '$3 == 1048576 && $6 == 0 && $8 == 7 && $9 == 8 && $11 == 0' \
    "$run/ncclFlowModel_detailed_flows.csv"
awk '$1 == "0b000701" && $2 == "0b000801" && $3 == 10000' "$run/fct.txt"
```

**参考答案。** 链路为 rank 7 → Leaf 25 → Spine 26 → Leaf 18 → rank 8，单向传播时间合计 2 µs，另计发包和排队时间。详细流 CSV 的流 ID 为 7，载荷 8,192 B。本机对应端点首个 QP 在 10,310 ns 开始，6,652 ns 后完成。代码用 `(ip >> 8) & 0xffff` 从十六进制 IP 取出 rank。详细流 CSV 和 FCT 的记录顺序与键不同，核对指定的一条流时可在 `SendFlow` 和 `qp_finish` 跟踪端口与 `flowTag` 的映射。[地址映射](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L146) · [临时端口起点](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L1017) · [流映射](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L115)

实验参数的生效条件见[第 8 章](08_configuration.md)，RDMA 控制器、多路径和网卡调度的修改入口见[第 10 章](10_modification_guide.md)。

[上一章 · SimCCL 集合通信与拆流](03_simccl.md) · [下一章 · 结果与验证](05_results.md)
