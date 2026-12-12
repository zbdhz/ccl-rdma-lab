# 第 1 章 从冒烟脚本跟踪一次 AllReduce

这一章跟踪 `allreduce_1MiB`，即 16 个 rank 各有 1 MiB 输入的第一次 Ring AllReduce。第二次 4 MiB 使用同一条代码路径。

## 运行和定位入口

在已经完成构建的实验根目录执行。脚本为每次运行创建独立目录，成功验证后更新 `results/latest`。[运行脚本](../../run-smoke.sh)

```bash
./run-smoke.sh
readlink results/latest
cat results/latest/summary.json
```

复现环境可以从仓库的构建说明进入。本机初次构建时，Boost 头文件位于实验目录上一级的 `.deps/boost/usr/include`，构建时通过 `CPLUS_INCLUDE_PATH` 传给编译器。[构建说明](../../README.md)

## 按实际执行顺序读源码

1. **准备输入。** 脚本把 `allreduce.txt`、`topology.txt`、`SimAI.conf` 复制到运行目录，再创建首行写着 `0` 的 `flow.txt` 和 `trace.txt`。运行命令把三个输入分别作为 `-w`、`-n` 和 `-c` 交给网络前端。集合通信在运行过程中生成流。脚本用 `AS_NVLS_ENABLE=0` 关闭 NVLS，显式打开详细流导出，并清除 `AS_SEND_LAT` 覆盖。[运行脚本](../../run-smoke.sh#L5) · [main](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L260)
2. **建立网络和各 rank 的调度对象。** `main1()` 读拓扑和配置，安装链路、RDMA 模型、路由与完成回调。随后 `main()` 为 16 个 GPU rank 和两个 NVSwitch 创建 `Sys` 和网络接口，调用 `Workload::fire()`，进入 ns-3 事件循环。[main1](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L414) · [启动 Workload](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L289)
3. **执行负载第一行。** `Workload::initialize_workload()` 将 `allreduce_1MiB` 解析为一个 `Layer`。这一行先等待 1,000 个模型 tick（1 µs），随后在前向阶段发起 1,048,576 B 的 AllReduce。该操作由 `Layer::issue_forward_pass_comm()` 交给 `Sys::generate_all_reduce()`。[负载输入](../../inputs/allreduce.txt#L3) · [前向调度](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L793) · [Layer 分发](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L1052) · [Sys 入口](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1027)
4. **从 SimAI 进入 SimCCL。** `Sys::generate_collective_phase()` 查询算法信息和流模型。SimCCL 的 `MockNcclGroup::getFlowModels()` 接收通信组、集合操作和消息字节数，经 Ring 路径返回各 rank 的流及依赖。1 MiB 案例使用 8 个 channel，每个 rank 在每个 channel 上经历 30 个环步骤，生成 3,840 条流。[Sys 调用](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1171) · [SimCCL 接收](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L287) · [Ring 实现](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1300)
5. **从 SimAI 进入 ns-3，再返回上层。** `NcclFlowModel` 调度依赖已满足的流。前端 `SendFlow()` 把流的端点和字节数交给 ns-3 的 `RdmaClient`，后者创建 QP。发送端收到最终 ACK 后，ns-3 触发 `QpComplete`，前端写入一行 FCT，通知该流的接收事件，SimAI 继续推进依赖。集合通信完成后，`Layer` 收到回调并记录耗时。[流调度](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L518) · [建 RDMA 应用](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L184) · [ns-3 接收参数](../../SimAI/ns-3-alibabacloud/simulation/src/applications/model/rdma-client.cc#L126) · [QP 回调](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339) · [Layer 回调](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L92)
6. **回到实验仓库核对结果。** 详细流 CSV 记录这次 1 MiB 操作的计划，`fct.txt` 记录两次操作的 QP 完成。端到端 CSV 的 `allreduce_1MiB` 行记录前向通信耗时 **255.894 µs**。验证脚本检查整个两次操作的流数、大小分布、总字节数和各 rank 收发量，再写出 `summary.json`。[验证脚本](../../verify-results.py#L11) · [基线摘要](../validated-smoke-summary.json)

`-t 1` 将 MTP 线程数设为 1。`timeout 180` 限制宿主机运行时间。配置解析会读取 `SIMULATOR_STOP_TIME`，当前前端的 `Simulator::Run()` 前没有使用这个值设置截止事件。此案例在负载完成后由 `sim_finish()` 退出。[参数和事件循环](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L227) · [配置解析](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L521) · [sim_finish](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L74)

## 新人解释

`allreduce.txt` 给出一条全组要做的任务，以及每个参与者有多少数据。SimAI 读到它时知道“什么时候开始”，SimCCL 根据通信组生成一批“谁发给谁”的流，ns-3 再按模拟时间发包、排队和确认。可以从同一次操作看到三个尺度。输入写的是每 rank **1 MiB**，拆流 CSV 里看到的是每条流 **8 KiB**，端到端 CSV 里看到的是整个操作的耗时 **255.894 µs**。

## 练习 从输入找到输出

完成上面的冒烟运行后，在实验根目录执行。

```bash
rg '^allreduce_1MiB' results/latest/allreduce.txt results/latest/ncclFlowModel_EndToEnd.csv
awk -F, 'NR > 1 && $3 == 1048576 {count++; bytes += $10} END {print count, bytes}' \
  results/latest/ncclFlowModel_detailed_flows.csv
wc -l < results/latest/fct.txt
```

输入行包含 `1048576`，端到端 CSV 的 `fwd total comm` 为 `255.894000`。第二条命令得到 `3840 31457280`，即 1 MiB 操作的流数和有效载荷字节总数。最后一条命令得到 `7680`，因为 FCT 文件覆盖 1 MiB 和 4 MiB 两次操作。

要边读边对照 C++，可以从一条跨服务器流入手，逐段代入真实变量值，再跟踪它的完成事件怎样解锁下一条流。[源码走读 从 flow 7 到 flow 24](01a_flow_walkthrough.md)

下一章拆开第一行负载，核对前向、输入梯度、权重梯度三个阶段分别会发生什么。[第 2 章](02_workload.md)
