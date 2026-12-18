# Token AlltoAllV 系统地图

本实验回答一个具体问题。冻结每个 Token 的专家和执行卡后，改变提交顺序、网络路径和归约调度，最后一个必需结果能否更早到达？入口在 [run-token-a2av.py](../../run-token-a2av.py)。先读 [实验手册](experiments.md) 跑金样例，再按 [源码走读](implementation.md) 跟踪一个 Token。

```mermaid
flowchart TD
  PY[Python 冻结路由和放置] -->|routes.csv| FE[Token 驱动]
  PY -->|独立复算| OR[Python 判定器]
  TOPO[拓扑生成] -->|ports.csv 与 topology.txt| NET[SetupNetwork]
  NET --> FE
  FE --> SCAN[Dispatch 扫描与轮询]
  SCAN --> Q[按 rank 和逻辑 QP 的提交窗口]
  Q -->|AddQueuePair| NIC[源 QbbNetDevice]
  NIC -->|最后一包发完退额度| Q
  NIC --> SW[平面内 Leaf 与 Spine]
  SW --> RX[目的 RDMA 连续接收前缀]
  RX -->|Dispatch| IN[机内转发和专家输入]
  IN --> BAR[全体到齐后执行 FFN]
  BAR --> PART[机内汇合与部分归约]
  PART -->|远端 Flag| Q
  PART -->|本地结果| FINAL[原卡最终归约]
  RX -->|Combine| FINAL
  RX -->|ACK| DRAIN[回收物理 QP]
  FINAL -->|冻结业务时刻| DRAIN
  DRAIN -->|排空后下一轮| FE
  DRAIN -->|结果与分块| OR
  FAULT[控制事件与 epoch] -->|仅影响未提交工作| Q
```

## 仓库边界

|组件|生产端|消费端|需要验证的内容|
|---|---|---|---|
|输入|[routes.py](../../token_moe/routes.py) 的 plan|[token_driver.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/token_driver.h) 的 beginRound|每槽一行，权重固定，轮次和 rank 完整|
|物理连线|[topology.py](../../token_moe/topology.py)|[common.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h) 的 SetupNetwork 与 bindPorts|实际 ifIndex、速率、时延、地址往返|
|可选入口|[runner.py](../../token_moe/runner.py) 的 execute|[AstraSimNetwork.cc](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc) 的 main|设置 SIMAI_TOKEN_PLAN 时直接进入 token::run，沿用 ns-3 单时钟。未设置时运行原 Sys 和 SimCCL|
|网络|token_driver.h 的 submit|[rdma-driver.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-driver.cc) 和 [rdma-hw.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc)|数据与反向 ACK 映射到同一平面，UDP 目的端口为 100 加平面号|
|收发事件|[qbb-net-device.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc) 和 [switch-node.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-node.cc)|[TokenNetworkHooks](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-queue-pair.h) 连接到 onTx、onRx、prefix、route 和 queueEvent|记录设备实际出口、入口、交换节点、入队和出队|
|验证|仿真器的逐块、逐 Token、逐面和阶段 CSV|[oracle.py](../../token_moe/oracle.py) 和 [metrics.py](../../token_moe/metrics.py)|在输入 SHA 相同且逐份检查通过的运行之间配对|

## 1024 卡物理结构

128 台服务器，每台 8 张卡，一卡一个专家，整个作业一个 EP 组。每面有 16 个 Leaf 和 8 个 Spine。每 Leaf 下挂 8 台服务器。单面每卡 200 Gbps，四面每卡 4 × 50 Gbps。跨 Leaf 每条上联分别为 1600、400 Gbps。同 Leaf 直接下行。四面共有 1248 节点、5632 条链路。NVSwitch 节点保留在拓扑内，机内字节只在共享的发端和收端资源上收一次序列化成本。

一个物理短 QP 表示一个 Chunk。逻辑序号跨轮保存，DCQCN 的短流状态随物理 QP 结束。这一点会影响拥塞控制的外推。仿真为合成输入、未校准的 CPU 离散事件模型。
