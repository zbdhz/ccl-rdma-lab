"""Plot gains and the incremental effect of sending-generation checks."""
import csv
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager, pyplot as plt
from matplotlib.ticker import PercentFormatter

root = Path(__file__).resolve().parent
with (root / "data/verification-means.csv").open() as f:
    data = {r["scenario"]: r for r in csv.DictReader(f)
            if r["mode"] == "ecn-verify" and r["size_mib"] == "16"}
names = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams["font.family"] = next((s for s in ("Noto Sans CJK SC", "Noto Sans CJK JP", "SimHei")
                                    if s in names), "sans-serif")
scenes = [("pulse" + str(d), f"限带 {d} µs") for d in (32, 64, 128, 256, 512)]
scenes += [("fixed", "固定后台热点"), ("repeat", "两批同上行"), ("overlap", "两批异上行"),
           ("ring", "异速 Ring"), ("tight", "50 Gbps 低阈值"), ("clean", "无扰动")]
fig, axes = plt.subplots(1, 3, figsize=(12, 6.5), sharey=True)
fig.subplots_adjust(top=.748, bottom=.16, left=.157, right=.962, wspace=.27)
fig.text(.033, .911, "迁流后验证带来了多少额外收益？", size=18, weight="bold", color="#14364A")
fig.text(.033, .838, "每组使用相同的五个轮询起点。正值表示按发送轮次验证更快。各面板采用不同横轴范围。",
         color="#526779", size=11)
for ax, (ref, label, limit) in zip(axes, [("duration", "A    对比上一版时间判据", 20),
                                          ("hold", "B    对比只保持第一次降权", 5),
                                          ("arrival", "C    对比按 ACK 到达验证", 2)]):
    ax.set_title(label, loc="left", pad=12, size=11, weight="bold", color="#153549")
    for i, (s, _) in enumerate(scenes):
        v = float(data[s]["gain_vs_" + ref + "_pct"])
        color = "#007A73" if v > 0 else "#B54A22" if v < 0 else "#71828E"
        ax.barh(i, v, height=.54, color=color, zorder=3)
        ax.plot(v, i, "o", color=color, ms=3.5, zorder=4)
        ax.annotate(f"{v:.2f}" if not 0 < abs(v) < .005 else f"{v:.3f}", (v, i),
                    xytext=(-5 if v < 0 else 5, 0), textcoords="offset points", color=color, size=9,
                    ha="right" if v < 0 else "left", va="center")
    ax.axvline(0, lw=1, color="#94A5AC")
    ax.set_xticks([-limit, -limit/2, 0, limit/2, limit])
    ax.set_xlim(-limit*1.05, limit*1.05)
    ax.xaxis.set_major_formatter(PercentFormatter(100, decimals=1 if limit == 5 else 0))
    ax.tick_params(length=0, pad=7, labelsize=9, colors="#334E60")
    ax.grid(axis="x", color="#DEE6EB", lw=.7)
    ax.axhline(4.5, lw=.8, color="#BCCCD4")
    for spine in ax.spines.values():
        spine.set_visible(False)
axes[0].set_yticks(range(len(scenes)), [s[1] for s in scenes])
axes[0].invert_yaxis()
fig.text(.033, .04, "降幅 = 100% × (1 − 验证组平均时间 / 对照组平均时间)。AllToAll 取前台 QP 跨度，Ring 取 16 MiB 通信时间。",
         color="#526779", size=10)
fig.savefig(root / "figures/verification.png", dpi=175)
