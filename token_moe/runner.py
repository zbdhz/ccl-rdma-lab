"""Single-process runs in isolated directories, including failed attempts."""
import json
import os
import subprocess
import time
from pathlib import Path
from .routes import ROOT,OUT,plan,resolve,write,digest


def execute(c,events=()):
    d=OUT/('-'.join(str(c[x]) for x in ('world_size','profile','policy','seed'))+f'-{time.time_ns()}')
    plan(d,c,events)
    for name in ('flow','trace'):
        (d/f'{name}.txt').write_text('0\n')
    (d/'placeholder.txt').write_bytes((ROOT/'inputs/allreduce.txt').read_bytes())
    binary=(ROOT/'SimAI/bin/SimAI_simulator').resolve(strict=True)
    argv=[str(binary),'-t','1','-w','placeholder.txt','-n','topology.txt','-c','SimAI.conf']
    params=dict(SIMAI_TOKEN_PLAN=str(d/'plan.txt'),SIMAI_RDMA_LB='ecmp',AS_NVLS_ENABLE='0',AS_PXN_ENABLE='0')
    env={k:v for k,v in os.environ.items() if not k.startswith(('AS_','SIMAI_','LD_LIBRARY_PATH'))}
    info=dict(argv=argv,env=params,binary_sha=digest(binary),build=binary.name.split('-')[-1])
    start=time.monotonic()
    with (d/'run.log').open('wb') as log:
        p=subprocess.Popen(argv,cwd=d,stdout=log,stderr=subprocess.STDOUT,env={**env,**params})
        rss=0
        budget=int(int(Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0])*0.70)
        while p.poll() is None:
            try:
                mem=Path(f'/proc/{p.pid}/status').read_text()
                if 'VmHWM:' in mem:
                    rss=max(rss,int(mem.split('VmHWM:')[1].split()[0]))
            except (FileNotFoundError,ProcessLookupError):
                pass
            if rss>budget:
                info['stop_reason']='memory budget'
                p.kill()
            time.sleep(.1)
    info.update(returncode=p.returncode,wall_s=time.monotonic()-start,rss_kib=rss,budget_kib=budget)
    write(d/'invocation.json',info)
    print(d.name,info['returncode'],round(info['wall_s'],2),flush=True)
    return d


def verify(d):
    from .oracle import validate
    code=json.loads((d/'invocation.json').read_text())['returncode']
    try:
        if code:
            raise ValueError(f'simulator exit {code}')
        v=validate(d)
    except Exception as e:
        v=dict(status='TIMEOUT' if code==2 else 'INVALID',timeout=code==2,error=repr(e))
    v['unsupported']=['physical failure and replay','persistent DCQCN state across WQEs','hardware calibration']
    write(d/'validation.json',v)
    return v
