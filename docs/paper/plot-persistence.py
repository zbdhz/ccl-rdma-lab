"""Plot paired changes across held-out round-robin start seeds."""
import csv
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import PercentFormatter

root = Path(__file__).resolve().parent
with (root / "data/persistence-runs.csv").open() as source:
    data = {(r["scenario"], r["mode"], int(r["seed"])): float(r["primary_us"])
            for r in csv.DictReader(source) if r["size_mib"] == "16"}
names = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams["font.family"] = next((n for n in ("Noto Sans CJK SC", "Noto Sans CJK JP", "SimHei")
                                    if n in names), "sans-serif")
scenes = [("fixed", "固定热点"), ("repeat", "两批同上行"), ("overlap", "两批异上行"),
          ("ring", "异速 Ring"), ("clean", "对称 200 Gbps"), ("broad", "对称 50 Gbps"),
          ("tight", "50 Gbps 低阈值")]
fig, axes = plt.subplots(1, 2, figsize=(11, 5.7), sharey=True)
fig.subplots_adjust(top=.74, bottom=.19, left=.175, right=.93, wspace=.29)
fig.text(.035, .915, "加入时间跨度后，哪些场景变快了？", weight="bold", size=18, color="#14364A")
fig.text(.035, .843, "纵向错开的圆点代表 5 个配对起点，菱形为两组均值计算的降幅。向右表示耗时缩短。", size=11, color="#536878")
seeds = sorted({k[2] for k in data})
for ax, (other, title, color) in zip(axes, [("ecn-gated-25", "相对常规降权", "#00746C"),
                                           ("ecn-persist", "相对只看连续三次 CE", "#6840A7")]):
    ax.set_title(title, loc="left", weight="bold", color=color, pad=9)
    for index, (scene, label) in enumerate(scenes):
        y = 6 - index
        target = [data[scene, "ecn-duration", i] for i in seeds]
        base = [data[scene, other, i] for i in seeds]
        gains = [100 * (1 - a / b) for a, b in zip(target, base)]
        val = 100 * (1 - sum(target) / sum(base))
        ax.plot([min(gains), max(gains)], [y, y], alpha=.35, color=color, lw=2)
        ax.scatter(gains, [y + .105 * (k-2) for k in range(len(gains))],
                   s=19, edgecolor=color, facecolor="white", zorder=3)
        ax.scatter(val, y, marker="D", s=45, color=color, edgecolor="white", zorder=4)
        ax.text(1.02, y, f"{val:.1f}%", transform=ax.get_yaxis_transform(),
                va="center", color=color, weight="bold", fontsize=9.5)
        ax.axhline(y-.5, lw=.7, color="#E3EBEF")
    ax.set_yticks(list(range(6,-1,-1)), labels=[s[1] for s in scenes])
    ax.axvline(0, color="#7996A6", lw=1)
    ax.set_xticks([-10, 0, 10, 20, 30])
    ax.set_xlim(-11, 36)
    ax.xaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    ax.tick_params(length=0, pad=7, colors="#334E60")
    ax.grid(axis="x", color="#DFE8EC", lw=.7)
    for spine in ax.spines.values():
        spine.set_visible(False)
fig.text(.035, .046, "每 rank 16 MiB。AllToAll 取前台 QP 完成跨度，Ring AllReduce 取 rank 0 通信耗时。", color="#526779")
fig.savefig(root / "figures/persistence.png", dpi=170)
