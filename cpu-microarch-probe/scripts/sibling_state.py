"""Read-only online-state control. Never changes CPU state. Reuse the same worker."""
import argparse
import json
import os
from pathlib import Path
import random
import re
import subprocess
from review_probe import FIELDS, reject, summarize
from strategy import sha, topology, snapshot, changes, dump, cpulist, CPU
from contrast import idle


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base",type=Path,required=True,help="trusted local review_probe gradient output")
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--state",choices=("online","offline"),required=True)
    a=ap.parse_args()
    src=a.base.resolve()
    plan=json.loads((src/"plan.json").read_text())
    cpu=plan["topology"]["cpu"]
    control,peer=plan["control"],plan["peer"]
    online=(CPU/"online").read_text().strip()
    if (peer in cpulist(online))!=(a.state=="online") or plan["topology"]["siblings"]!=[peer]:
        ap.error("need a matching baseline and sibling state")
    topo=topology(cpu)
    if (set(topo["siblings"]) - {peer} or topo["midr"]!=plan["topology"]["midr"] or
        control in topo["shared"] or not {cpu,control}<=os.sched_getaffinity(0)):
        ap.error("unexpected placement")
    topo["shared"]=sorted(set(topo["shared"]) & cpulist(online) - {peer})
    topo["siblings"]=[peer] if a.state=="online" else []
    exe=src/"worker"
    if sha(exe)!=plan["sha256"]["worker"]:
        ap.error("changed binary")
    jobs=[j for j in plan["jobs"] if j[1]=="alone" and
          plan["tasks"][j[0]]["name"] in ("add","mul","vfma","load")]
    if len(jobs)!=4:
        ap.error("requires gradient suite")
    os.sched_setaffinity(0,{control})
    plan.update(topology=topo,online=online,state=a.state,jobs=jobs,observer=sha(Path(__file__)))
    a.out.mkdir(parents=True,exist_ok=False)
    dump(a.out/"plan.json",plan)
    rows=[]
    rng=random.Random(plan["seed"])
    idle(cpu,{cpu,*topo["siblings"],*topo["shared"]},set(topo["siblings"]),5)
    with (a.out/"raw.jsonl").open("x") as log,subprocess.Popen(
            ["taskset","-c",str(cpu),exe,str(cpu),str(peer)],stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,text=True) as p:
        if p.stdout.readline().strip()!="ready":
            raise RuntimeError("worker init failed")
        maps=Path(f"/proc/{p.pid}/numa_maps").read_text()
        if {int(k) for l in maps.splitlines() if "anon=" in l for k in re.findall(r"\bN(\d+)=",l)}!={plan["node"]}:
            raise RuntimeError("NUMA mismatch")
        for trial in range(plan["trials"]):
            for i in rng.sample(range(len(jobs)),len(jobs)):
                idx=jobs[i][0]
                for attempt in range(plan["attempts"]):
                    print(idx,plan["tasks"][idx]["reps"],0,0,0,0,0,idx,0,file=p.stdin,flush=True)
                    if p.stdout.readline().strip()!="warm":
                        raise RuntimeError("warmup failed")
                    x,f=snapshot(topo)
                    print(1,file=p.stdin,flush=True)
                    sample=dict(zip(FIELDS,map(int,p.stdout.readline().split()),strict=True))
                    y,g=snapshot(topo)
                    row=dict(job=i,trial=trial,attempt=attempt,samples=[sample],khz=[f,g],
                             sibling=changes(topo["siblings"],x,y),other=changes(topo["shared"],x,y))
                    row["reject"]=reject(row,plan)
                    if (CPU/"online").read_text().strip()!=online:
                        raise RuntimeError("online set changed")
                    rows.append(row)
                    print(json.dumps(row),file=log,flush=True)
                    if not row["reject"]:
                        break
        p.stdin.close()
        if p.wait():
            raise RuntimeError("worker failed")
    result=summarize(plan,rows)
    dump(a.out/"score.json",result)
    if result["unavailable"]:
        raise SystemExit("incomplete sweep")
    print(a.state,online,{v["name"]:round(v["front"][0],3) for v in result["points"]})


if __name__=="__main__":
    main()
