"""AArch64 random-page distance, mapping size and I/D interference controls."""
import argparse
import json
import os
from pathlib import Path
import platform
import random
import re
from statistics import median
import subprocess

from contrast import idle
from strategy import topology, snapshot, changes, events, dump, sha

RAW = "l1d_tlb_refill l2d_tlb_refill dtlb_walk l1i_tlb_refill l1d_cache_refill".split()
NAMES = ["cycles",*RAW]


def cases(huge,zoom=False):
    if zoom:
        if huge:
            raise ValueError("zoom requires base pages")
        return ([(n,s,0) for s in [1,2,3,4,8,16,17] for n in
                 [124,128,129,130,132,136,140,144,248,256,264,272,288,304,504,512,528,
                  544,576,1008,1024,1056,1088,1152,1920,2048,2112,2176,2240,2304]] +
                [(n,1,m) for n in [128,136,160,176,184,188,192,196,200,208,216,224,
                                     896,1024,1152,1280,1536,1792,2048,2304] for m in (1,2)])
    small = [8,16,24,32,40,48,56,64,72,80,88,96,104,112,120,128]
    if huge:
        return [(n,1,0) for n in small]
    sizes = small + [144,160,192,224,256,320,384,512,768,1024,1536,2048,2560,3072,
                     3584,4096,4608,5120,6144,7168,8192,10240,12288,16384]
    return ([(n,1,0) for n in sizes] +
            [(n,s,0) for s in [2,3,4,8,16,17,32,64,65,128,256,512]
             for n in sizes if n*s<=65536] +
            [(n,1,m) for n in sizes for m in (1,2)])


def valid(v,cpu):
    return (v["cpu"]==cpu and v["faults"]==v["cs"]==v["sib"]==0
            and 0<v["enabled"]==v["running"]<=v["ns"] and v["cycles"]>0
            and v["other"] is not None and 0<=v["other"]<=max(90000,v["ns"]//4)
            and
            (not all(v["freq"]) or abs(v["freq"][0]/v["freq"][1]-1)<.02))


def score(plan,rows):
    buckets=[{} for _ in plan["jobs"]]
    for v in rows:
        i,t=v["id"],v["trial"]
        if not (0<=i<len(buckets) and 0<=t<plan["trials"]):
            raise ValueError("invalid observation")
        n,_,mode=plan["jobs"][i]
        target=16384 if mode else 65536
        if v["steps"]!=n*((target+n-1)//n) or v["ok"]!=valid(v,plan["topology"]["cpu"]):
            raise ValueError("work or quality mismatch")
        if v["ok"]:
            if t in buckets[i]:
                raise ValueError("duplicate observation")
            buckets[i][t]=v
    result=[]
    for (n,stride,mode),bucket in zip(plan["jobs"],buckets,strict=True):
        if len(bucket)!=plan["trials"]:
            raise ValueError("incomplete cell")
        d=dict(pages=n,stride=stride,code=["none","compact","spread"][mode])
        for key in NAMES:
            seq=[v[key]/v["steps"] for v in bucket.values()]
            d[key]=[median(seq),min(seq),max(seq)]
        result.append(d)
    return result


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for key in ("cpu","node","control"):
        ap.add_argument("--"+key,type=int,required=True)
    size_group=ap.add_mutually_exclusive_group()
    size_group.add_argument("--huge",action="store_true")
    size_group.add_argument("--zoom",action="store_true")
    ap.add_argument("--trials",type=int,default=5)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    cpu=a.cpu
    topo=topology(cpu)
    group={cpu,*topo["siblings"],*topo["shared"]}
    if (platform.machine()!="aarch64" or a.trials<3 or topo["page_size"]!=4096 or
        topo["data_lines"]!=[64] or (a.huge and topo["thp_size"]!=2097152) or
        a.control in group or not {a.control,cpu}<=os.sched_getaffinity(0) or
        any("node"+str(a.node) not in topology(i)["nodes"] for i in [cpu,a.control])):
        ap.error("use a native core and control outside its LLC on the same node, 4 KiB pages, 64 B lines")
    os.sched_setaffinity(0,{a.control})
    ev,src=events("aarch64",cpu,"tlb")
    ev["l1i_tlb_refill"]=events("aarch64",cpu,"fetch")[0]["l1i_tlb_refill"]
    if any(k not in ev or ev[k][0]!=ev[RAW[0]][0] for k in RAW):
        ap.error("requires all documented PMU events")
    out=a.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    c=Path(__file__).with_suffix(".c")
    exe=out/"worker"
    subprocess.run(["gcc","-Wall","-Wextra","-Werror","-O2",c,"-o",exe],check=True)
    with (out/"asm").open("x") as f:
        subprocess.run(["objdump","-d",exe],stdout=f,check=True)
    plan=dict(topology=topo,node=a.node,control=a.control,huge=a.huge,pmu={k:ev[k] for k in NAMES},source=src,
              jobs=cases(a.huge,a.zoom),trials=a.trials,seed=3691,sha256={p.name:sha(p) for p in
              (Path(__file__),c,exe,out/"asm")})
    dump(out/"plan.json",plan)
    cmd=["taskset","-c",str(cpu),exe,str(int(a.huge)),str(ev[RAW[0]][0]),*[str(ev[k][1]) for k in RAW]]
    rows=[]
    rng=random.Random(plan["seed"])
    with (out/"raw.jsonl").open("x") as log,subprocess.Popen(cmd,stdin=subprocess.PIPE,
             stdout=subprocess.PIPE,text=True) as p:
        if p.stdout.readline().strip()!="ready":
            raise RuntimeError("check PMU or page coverage")
        maps=Path(f"/proc/{p.pid}/numa_maps").read_text()
        if {int(k) for l in maps.splitlines() if "anon=" in l for k in re.findall(r"\bN(\d+)=",l)}!={a.node}:
            raise RuntimeError("NUMA mismatch")
        (out/"maps").write_text(maps)
        for t in range(a.trials):
            idle(cpu,group,set(topo["siblings"]),30)
            for i in rng.sample(range(len(plan["jobs"])),len(plan["jobs"])):
                for attempt in range(32):
                    if attempt and attempt%8==0:
                        idle(cpu,group,set(topo["siblings"]),30)
                    print(*plan["jobs"][i],plan["seed"]+t,file=p.stdin,flush=True)
                    if p.stdout.readline().strip()!="warm":
                        raise RuntimeError("warmup failed")
                    x,f=snapshot(topo)
                    print(1,file=p.stdin,flush=True)
                    values=list(map(int,p.stdout.readline().split()))
                    y,g=snapshot(topo)
                    v=dict(zip("cpu steps ns cs faults enabled running".split()+NAMES,values,strict=True))
                    v.update(id=i,trial=t,attempt=attempt,sib=changes(topo["siblings"],x,y),
                             other=changes(topo["shared"],x,y),freq=[f,g])
                    v["ok"]=valid(v,cpu)
                    rows.append(v)
                    print(json.dumps(v),file=log,flush=True)
                    if v["ok"]:
                        break
                else:
                    raise RuntimeError(f"no clean observation: {v}")
            print(t+1,len(plan["jobs"]),flush=True)
        p.stdin.close()
        if p.wait():
            raise RuntimeError("worker failed")
    dump(out/"score.json",score(plan,rows))


if __name__=="__main__":
    main()
