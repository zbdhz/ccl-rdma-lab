# 可复现实验手册

先读 [系统地图](architecture.md)，再读 [G1 源码走读](implementation.md) 和 [试验记录](progress.md)。所有命令在实验仓库根目录运行。构建使用系统 GCC 和 Boost 头文件，报告图需要 Python 3 和 matplotlib。本机 Boost 安装在本地依赖目录，已使用系统 Boost 时可省略第一行。

```bash
export CPLUS_INCLUDE_PATH=/home/gtx/rdma/.deps/boost/usr/include
BUILD_PROFILE=optimized BUILD_JOBS=14 ./build.sh
./run-smoke.sh
python3 run-a2a-rail-experiment.py --servers 2 --gpus-per-server 4 --spines 4 --seed 11
python3 run-token-a2av.py check --suite golden
python3 run-token-a2av.py run --suite golden --manifest results/token-a2av/golden/batch.json
python3 run-token-a2av.py plan --config inputs/token-a2av/ep1024-h2-m3.json
```

check 运行单元测试和已构建二进制的集成测试。无二进制时会显示跳过的集成测试。plan 只生成输入快照。run 接受同一份原始 JSON 配置，或选择下表中的套件。默认只允许一个仿真进程，避免千卡作业并发。使用不同的 manifest 路径可以保留多个批次。

|套件|用途|
|---|---|
|golden|手算 G1、混合、G2 两种起点和 G3 首选目的|
|mechanism64|U1、H1、L1、F1，九个主策略和七个单因素对照|
|capacity|256 四面、1024 单面和四面，B 依次取 4、16、64，每次单轮|
|preview1024|H2 五组，每个 seed 连续四轮|
|main1024|H2、U1，S0/S4/M0/M2/M3，每个 seed 十次进程，合计四十轮|
|coverage|稠密 U0、L1、混合与直通。U0 仅在 seed 11 时运行|
|fault64|四轮 64 卡 H2，无故障、F0、近端、远端、整面、全停恢复、全停超时|
|fault|64 卡长负载，远端通知延迟 0/10/100/1000/5000 µs，再进行千卡 H2 远端跟踪|
|sensitivity|B、C、W、归约速度、上联收敛比、字节格式、窗口等参数检查|

```bash
python3 run-token-a2av.py run --suite capacity --seeds 11 --jobs 1 --manifest results/token-a2av/capacity/batch.json
./run-token-campaign.sh
python3 run-token-a2av.py report --manifest results/token-a2av/main1024/batch.json
```

campaign 顺序执行 fault64、main1024、fault、coverage、mechanism64。脚本使用文件锁防止重复启动。每组结束更新 batch.json。中断后用同命令恢复，保留失败目录。若切换构建或策略实现，请使用新的批次目录。运行期间不要重新构建。预演、单种子预览和敏感性可独立运行。主测包含预览的所有输入。

## 如何看结果

在 results/token-a2av 下按 run_id 找到单次目录。先检查 validation.json 的 PASS、planned、delivered 和 pending。FAIL、INVALID 或 TIMEOUT 均排除在性能比较之外。全停且不恢复的 TIMEOUT 属于负例，仍保留在批次中。单次目录中的 manifest.json 锁定四层提交与输入摘要，invocation.json 记录实际执行参数、二进制哈希、退出状态和资源。统计时区分以下时间。

- Dispatch 从本轮开始到最后一个专家输入可用。Combine 从 FFN 屏障到最后一个原始 Token 完成最终归约。
- round_us 包含 Dispatch、FFN 和 Combine。ACK 尾部单列。宿主 wall_s 与仿真 ns 分开。
- queues.csv 按交换机出口记录窗口内的数据到达、出队、忙时、峰值和 CE。窗口默认 1 µs。pfc.txt 为独立控制事件。windows.csv 按接收连续前缀增量和源 NIC 发包分别记录接收有效载荷及各面线上字节。
- summary.csv 每轮一行。paired.csv 以路由、物理拓扑、配置、故障、种子和二进制哈希严格配对。每个种子先算轮均值，再算时延降幅。负值保留。三个种子只能给初步区间。
- 运行时延、激活大小和物理参数均为仿真假设。32 MiB 为每台交换机的缓存，四面总交换机缓存相应增加。应在同面数内比较算法。故障事件不丢在途数据，无法验证断链重传。更改实验参数时请同时更新比较组。

原始结果、日志和输入快照保留在本机被 Git 忽略的目录。仓库只包含生成代码、测试、非敏感示例和实验说明。

### 归约重叠与种子分布

overlap.csv 按 rank 和轮次记录归约总核时、本机独立归约忙时、Combine 实际发包忙时，以及两个忙区间并集的交集。多面同时发送只计算一次忙时。本机工作为空时重叠比例留空。千卡默认仅抽取 rank 0 的完整区间，不能直接解释为全局比例。seed_statistics.csv 对每个严格配对组统计每个种子的轮均降幅，列出中位数和范围。五个及以上独立种子用固定随机种子整组重采样一万次，给出中位数的百分位区间。
