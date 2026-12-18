from collections import Counter


def topology(d, c, root):
    n, g, p, l, s = (
        c[k]
        for k in (
            "world_size",
            "ranks_per_server",
            "planes",
            "servers_per_leaf",
            "spines_per_plane",
        )
    )
    h = n // g
    leaves = h // l
    up, rem = divmod(g * l * 200, p * s * c["oversubscription"])
    if rem or h % l or not up:
        raise ValueError("invalid fabric")
    links = []
    for i in range(p):
        base = n + h + i * (leaves + s)
        links.extend(
            (r, base + r // (g * l), "access", i, r // (g * l), -1, 200 // p, 25) for r in range(n)
        )
        links.extend(
            (base + j, base + leaves + k, "fabric", i, j, k, up, 500)
            for j in range(leaves)
            for k in range(s)
        )
    links.extend((r, n + r // g, "local", -1, -1, -1, 2400, 25) for r in range(n))
    switches = p * (leaves + s)
    nodes = n + h + switches
    text = (
        (root / "inputs/SimAI.conf")
        .read_text()
        .replace("BUFFER_SIZE 32", f"BUFFER_SIZE {c['buffer_mib']}")
    )
    for key in ("KMIN_MAP", "KMAX_MAP", "PMAX_MAP"):
        row = next(x for x in text.splitlines() if x.startswith(key))
        rates = dict(zip(row.split()[2::2], row.split()[3::2]))
        if up == 800:
            rates["800000000000"] = str(
                float(rates["400000000000"]) * (1 if key == "PMAX_MAP" else 2)
            ).removesuffix(".0")
            text = text.replace(
                row, f"{key} {len(rates)} " + " ".join(f"{k} {v}" for k, v in rates.items())
            )
        if not {str(x * 10**9) for x in (up, 200 // p)} <= rates.keys():
            raise ValueError("ECN map incomplete")
    (d / "SimAI.conf").write_text(text)
    counts = Counter()
    reserve = Counter()
    with (d / "topology.txt").open("w") as t, (d / "ports.csv").open("w") as f:
        t.write(
            f"{nodes} {g} {h} {switches} {len(links)} A100\n"
            + " ".join(map(str, range(n, nodes)))
            + "\n"
        )
        f.write("node,peer,role,plane,leaf,spine,rate_bps,delay_ns,actual_ifindex\n")
        for a, b, role, i, j, k, rate, delay in links:
            t.write(f"{a} {b} {rate}Gbps {delay/1e6:.6f}ms 0\n")
            for x, y in ((a, b), (b, a)):
                counts[x] += 1
                if x >= n:
                    reserve[x] += 4096 + 3 * (rate * delay // 8) + 4 * (9000 + 64)
                f.write(f"{x},{y},{role},{i},{j},{k},{rate*10**9},{delay},{counts[x]}\n")
    if max(reserve.values()) >= c["buffer_mib"] * 2**20 or max(counts.values()) > 255:
        raise ValueError("insufficient PFC buffer or port overflow")
