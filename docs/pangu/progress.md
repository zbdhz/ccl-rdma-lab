# Token AlltoAllV 开发记录

## P0-A

使用 Python 标准库生成确定性路由、固定专家放置、独立平面拓扑和双向端口清单。运行 `python3 run-token-a2av.py check --suite golden` 检查 G1 手算、篡改负例、G2 和 G3 的参考规则以及千卡物理规模。G2 和 G3 此时仅验证规则，实际网络路径留给集成测试。默认每槽权重为 2 的槽号次幂，整数贡献用于验算依赖。拓扑按每卡合计 200 Gbps 配置，800 Gbps 采用 400 Gbps 等排队时间外推。

## P0-B

在可选入口接入真实 QP，区分 TX 完成、连续 RX 和 ACK。8 卡 G1 观测的最后输入、Dispatch ACK 和最终归约分别为 3036、4017、5766 ns。原 smoke 的 1/4 MiB 分别为 255.894 和 275.912 µs。旧 8 卡 rail AlltoAll 两组均完成 56 个 QP。移除了完全没有读取者的交换机三维计数，实际准入仍使用 SwitchMmu。采用单时钟 optimized 构建，未启用多线程分区。
