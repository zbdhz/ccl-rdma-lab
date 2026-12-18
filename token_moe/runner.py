"""Single-process runs in isolated directories, including failed attempts."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from .routes import ROOT, OUT, plan, resolve, write, digest


def execute(c, events=(), started=None):
    d = OUT / (
        "-".join(str(c[x]) for x in ("world_size", "profile", "policy", "seed"))
        + f"-{time.time_ns()}"
    )
    if started:
        started(d)
    plan(d, c, events)
    for name in ("flow", "trace"):
        (d / f"{name}.txt").write_text("0\n")
    (d / "placeholder.txt").write_bytes((ROOT / "inputs/allreduce.txt").read_bytes())
    binary = (ROOT / "SimAI/bin/SimAI_simulator").resolve(strict=True)
    argv = [
        str(binary),
        "-t",
        "1",
        "-w",
        "placeholder.txt",
        "-n",
        "topology.txt",
        "-c",
        "SimAI.conf",
    ]
    params = dict(
        SIMAI_TOKEN_PLAN=str(d / "plan.txt"),
        SIMAI_RDMA_LB="ecmp",
        AS_NVLS_ENABLE="0",
        AS_PXN_ENABLE="0",
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AS_", "SIMAI_", "LD_LIBRARY_PATH"))
    }
    info = dict(argv=argv, env=params, binary_sha=digest(binary), build=binary.name.split("-")[-1])
    start = time.monotonic()
    with (d / "run.log").open("wb") as log:
        p = subprocess.Popen(
            argv, cwd=d, stdout=log, stderr=subprocess.STDOUT, env={**env, **params}
        )
        rss = 0
        budget = int(
            int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]) * 0.70
        )
        cgroup = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::")[
            -1
        ].lstrip("/")
        for parent in [cgroup, *cgroup.parents]:
            if (parent / "memory.max").is_file():
                limit = (parent / "memory.max").read_text().strip()
                if limit != "max":
                    budget = min(
                        budget, (int(limit) - int((parent / "memory.current").read_text())) // 1024
                    )
        while p.poll() is None:
            try:
                mem = Path(f"/proc/{p.pid}/status").read_text()
                if "VmHWM:" in mem:
                    rss = max(rss, int(mem.split("VmHWM:")[1].split()[0]))
            except (FileNotFoundError, ProcessLookupError):
                pass
            if rss > budget:
                info["stop_reason"] = "memory budget"
                p.kill()
            time.sleep(0.1)
    info.update(
        output_bytes=sum(f.stat().st_size for f in d.iterdir()),
        returncode=p.returncode,
        wall_s=time.monotonic() - start,
        rss_kib=rss,
        budget_kib=budget,
    )
    write(d / "invocation.json", info)
    print(d.name, info["returncode"], round(info["wall_s"], 2), flush=True)
    return d


def verify(d):
    from .oracle import validate

    code = json.loads((d / "invocation.json").read_text())["returncode"]
    try:
        if code:
            raise ValueError(f"simulator exit {code}")
        v = validate(d)
        from .oracle import recovery_checks

        v.update(recovery_checks(d))
    except Exception as e:
        v = dict(status="TIMEOUT" if code == 2 else "INVALID", timeout=code == 2, error=repr(e))
    v["unsupported"] = [
        "physical failure and replay",
        "persistent DCQCN state across WQEs",
        "hardware calibration",
    ]
    write(d / "validation.json", v)
    return v


def batch_write(path, batch):
    tmp = path.with_suffix(".tmp")
    write(tmp, batch)
    tmp.replace(path)


def reusable(d,c):
    try:
        validation=json.loads((d/"validation.json").read_text())
        info=json.loads((d/"invocation.json").read_text())
        manifest=json.loads((d/"manifest.json").read_text())
        return (validation['status']=='PASS' and info['returncode']==0
                and manifest['config']==c
                and info['binary_sha']==digest(ROOT/'SimAI/bin/SimAI_simulator')
                and all((d/name).exists() for name in ('chunks.csv','stages.csv','results.csv','matrix.csv'))
                and all(digest(d/name)==value for name,value in manifest['hashes'].items()))
    except (OSError, KeyError, ValueError):
        return False


def run(args):
    from .suites import suite, timeline
    from .metrics import report

    path = args.manifest.resolve()
    if args.command == "report":
        return report(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    work = []
    for seed in args.seeds:
        if args.config:
            c = json.loads(args.config.read_text())
            work.append(resolve(**c))
            break
        work.extend(suite(args.suite, seed))
    batch = dict(
        suite=args.suite,
        argv=sys.argv,
        runs=[dict(config=c, status="PLANNED") for c in work],
    )
    previous = {}
    if path.exists():
        cached = json.loads(path.read_text())
        if (
            cached["suite"] == args.suite
            and cached["runs"]
            and [x["config"] for x in cached["runs"]] == work
        ):
            previous = {i: v for i, v in enumerate(cached["runs"])}
        else:
            batch_write(path.with_name(f"previous-{time.time_ns()}.json"), cached)
    # Preserve previous progress across interruption, including future cached runs.
    for i, x in previous.items():
        if x.get("status") == "PASS":
            batch["runs"][i].update(x)
    refs = {}
    failed = False
    for i, entry in enumerate(batch["runs"]):
        c = entry["config"]
        refkey = (c["world_size"], c["seed"], c["rounds"])
        history = previous.get(i, {})
        if history.get("status") == "PASS" and reusable(OUT / history["run_id"], c):
            entry.update(history)
            d = OUT / entry["run_id"]
        else:
            entry["status"] = "RUNNING"
            batch_write(path, batch)
            try:
                events = timeline(c, refs.get(refkey))

                def started(d):
                    entry["run_id"] = d.name
                    batch_write(path, batch)

                d = execute(c, events, started)
                v = verify(d)
                entry.update(status=v["status"], error=v.get("error"))
                print(i + 1, "/", len(work), entry["status"], entry["error"] or "", flush=True)
            except Exception as exc:
                entry.update(status="INVALID", error=repr(exc))
                print(entry["error"], flush=True)
        if entry["status"] == "PASS" and c["policy"] == "M3":
            refs[refkey] = d
        if entry["status"] != "PASS" and not (
            c["fault_profile"] == "Fall_timeout" and entry["status"] == "TIMEOUT"
        ):
            failed = True
        batch_write(path, batch)
    return report(path) or failed
