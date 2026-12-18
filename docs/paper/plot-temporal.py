"""Plot controlled bottleneck duration and evidence availability on the same ACK history."""
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager, pyplot as plt
from matplotlib.ticker import PercentFormatter

root = Path(__file__).resolve().parent
with (root / "data/temporal-means.csv").open() as source:
    data = {(r["scenario"], r["mode"], int(r["stride"])): r
            for r in csv.DictReader(source) if r["size_mib"] == "16"}
names = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams["font.family"] = next((n for n in ("Noto Sans CJK SC", "Noto Sans CJK JP", "SimHei")
                                    if n in names), "sans-serif")
fig, (left, right) = plt.subplots(1, 2, figsize=(12, 5.8))
fig.subplots_adjust(top=.72, bottom=.235, left=.072, right=.974, wspace=.30)
fig.text(.032, .91, "ACK 采样间隔如何影响迁流判断？", weight="bold", size=18, color="#14364A")
fig.text(.032, .837, "每组取 5 个轮询起点。左图保持逐包观测，右图固定常规降权轨迹，仅改变选取三次反馈的间隔。",
         color="#526779", size=11)
left.set_title("A    相对常规降权的前台耗时降幅", loc="left", pad=13, weight="bold", color="#14364A")
right.set_title("B    降权时能取到三个新鲜样本的比例", loc="left", pad=13, weight="bold", color="#14364A")
durations = [32, 64, 128, 256, 512]
for mode, label, color, marker in [("ecn-span", "仅跨度", "#b05218", "s"),
                                    ("ecn-persist", "仅连续 CE", "#6741A5", "^"),
                                    ("ecn-duration", "连续 CE 与跨度", "#00746C", "o")]:
    y = [float(data[f"pulse{d}", mode, 1]["gain_vs_gated_pct"]) for d in durations]
    left.plot(range(5), y, marker=marker, ms=7, lw=1.9, color=color,
              markeredgecolor="white", markeredgewidth=.65, label=label)
left.set_xticks(range(5), [str(i) for i in durations])
left.set_xlabel("上行限带时长（µs）", color="#334E60", labelpad=8)
left.axhline(0, color="#7996A6", lw=.9)
left.legend(loc="upper center", bbox_to_anchor=(.5, -.225), ncol=3, frameon=False,
            columnspacing=1.0, handlelength=1.5, fontsize=9)
scenarios = ["fixed", "repeat", "overlap", "ring", "pulse128"]
for k, dx, color in [(1, -.24, "#A3B5C4"), (2, 0, "#167A82"), (4, .24, "#6841A7")]:
    rows = [data[sc, "ecn-gated-25", k] for sc in scenarios]
    y = [100 * float(r["triples"]) / float(r["opportunities"]) for r in rows]
    right.bar([i + dx for i in range(len(rows))], y, width=.22, color=color, label=f"步长 {k}", zorder=3)
right.set_xticks(range(5), ["固定热点", "两批同路", "两批异路", "异速 Ring", "限带 128 µs"])
right.set_ylim(0, 107)
right.legend(loc="upper center", bbox_to_anchor=(.5, -.225), ncol=3, frameon=False,
             columnspacing=1.2, handlelength=1.5, fontsize=9)
for ax in (left, right):
    ax.tick_params(length=0, pad=7, colors="#334E60", labelsize=9.5)
    ax.grid(axis="y", color="#d9e3e9", lw=.7)
    ax.yaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    for spine in ax.spines.values():
        spine.set_visible(False)
fig.text(.032, .026, "左图正值表示更快。右图要求最早样本距当前不超过 256 µs，Ring 统计覆盖 4 与 16 MiB 两个算子。",
         color="#526779", fontsize=10)
fig.savefig(root / "figures/temporal.png", dpi=175)
