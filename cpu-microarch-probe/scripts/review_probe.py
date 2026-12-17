#!/usr/bin/env python3
"""Short, pinned AArch64 review panels. See references/single-platform.md."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import platform
import random
from statistics import median
import subprocess
import time

from strategy import topology, snapshot, changes, dump

HERE = Path(__file__).resolve().parent
FIELDS = "cpu begin end blocks cycles inst enabled running switches faults".split()
PANELS = ("frontend", "memory", "rename", "forward", "ports", "gradient")


def kernels(out, panels, dense):
    asm=[".text"]
    tasks=[]
    jobs=[]
    def kernel(name,x,body,reps,work,trip,unit,mem=4096,ring=0):
        k=len(tasks)
        tasks.append(dict(name=name,x=x,reps=reps,work=work,trip=trip,unit=unit,mem=mem,ring=ring))
        asm.extend([".p2align 12",f".global bench{k}",f"bench{k}:",*body])
        return k

    def basic(seq):
        return ["1:",*seq,"subs x0,x0,#1","b.ne 1b","ret"]

    light=kernel("tiny",0,basic(["add x5,x5,#1"]),8192,1,3,"ops/cycle")
    def modes(k,allowed=("alone","tiny","twin")):
        for mode in allowed:
            peer=k
            if mode=="twin" and tasks[k]["name"] in ("btb","code"):
                # Separate PC and I-cache footprints. Clone only this symbol.
                start=asm.index(f"bench{k}:")+1
                t=tasks[k]
                peer=kernel(t["name"],t["x"],asm[start:],t["reps"],t["work"],t["trip"],t["unit"])
            jobs.append([k,mode,light if mode=="tiny" else peer,0,0])

    if set(panels) & {"ports", "gradient"}:
        from issue_mix import build
        build(kernel, basic, jobs, panels)
    if "rename" in panels:
        for name,op in (("mov","mov x4,x5"),("independent","mov x4,x1"),("add","add x4,x5,#1")):
            second="mov x5,x4" if name=="mov" else "mov x5,x2" if name=="independent" else "add x5,x4,#1"
            body=["mov x5,#7",*basic([".rept 64",op,second,".endr"])]
            modes(kernel(name,1,body,512,128,130,"ops/cycle"))
    if "frontend" in panels:
        for n in [16,64,128,256,512,768,1024,1536,2048,3072,4096,6144,8192,12288,16384,24576,32768]:
            reps=max(8,65536//n//8*8)
            body=basic([f".rept {n}","b 2f",".space 12","2:",".endr"])
            modes(kernel("btb",n,body,reps,n,n+2,"cycles/site"))
            for name,flag in [("always","cmp x0,#0"),("seven","tst x0,#7")]:
                body=basic([flag,f".rept {n}","b.ne 2f","nop","2:",".endr"])
                modes(kernel(name,n,body,reps,n,n+3+(n//8 if name=="seven" else 0),"cycles/site"),("alone",))
        for kb in [4,16,32,48,64,96,128,160,256,384,512,640,768,896,1024,1280,1536,2048,4096]:
            n=kb*256
            body=["1:",f".rept {n-3}","nop",".endr","subs x0,x0,#1","b.eq 2f","b 1b","2:","ret"]
            modes(kernel("code",kb,body,max(1,512//kb),4*(n-3),n,"B/cycle"))
    if "memory" in panels:
        for kb in [8,16,32,48,64,80,96,128,256,384,512,640,768,1024,1536,2048,4096,8192,16384,32768,65536]:
            size=kb*1024
            # Sequential NEON pair loads with a fixed 512 B inner block.
            body=["1:","mov x4,x1",f"mov x5,#{size//512}" if size//512<65536 else
                  f"movz x5,#{size//512//65536},lsl #16","2:"]
            body.extend(f"ldp q{2*(i%4)},q{2*(i%4)+1},[x4,#{i*32}]" for i in range(16))
            body+=["add x4,x4,#512","subs x5,x5,#1","b.ne 2b","subs x0,x0,#1","b.ne 1b","ret"]
            modes(kernel("read",kb,body,max(1,512//kb),size,19*(size//512)+4,"B/cycle",size),
                  ("alone","tiny","twin") if kb<=2048 else ("alone",))
            if kb<=2048:
                body=["mov x4,#0",*basic([".rept 16","ldr w4,[x1,x4]",".endr"])[:-1],"mov x0,x4","ret"]
                modes(kernel("ring",kb,body,max(8192,kb)//kb*kb,16,18,"cycles/load",size,size),("alone","tiny"))
    if "forward" in panels:
        for width,reg in [(8,"x4"),(16,"q0")]:
            body=["mov x4,#5","movi v0.16b,#5",*basic([".rept 32",f"str {reg},[x1]",f"ldr {reg},[x2]",".endr"])]
            k=kernel("copy",width,body,256,32,66,"cycles/pair")
            offsets=range(64) if dense else [0,1,4,8,12,15,16,20,24,28,31,32,36,40,44,48,52,56,60,63]
            jobs.extend([k,"alone",k,a,b] for a in offsets for b in offsets)
    asm.append('.section .note.GNU-stack,"",%progbits')
    hdr=["typedef unsigned long (*fn)(unsigned long,void*,void*);",
         f"#define NCASES {len(tasks)}", f"#define MAX_BYTES {max(t['mem'] for t in tasks)}ul"]
    hdr.extend(f"extern unsigned long bench{i}(unsigned long,void*,void*);" for i in range(len(tasks)))
    hdr.append("static fn functions[]={"+",".join("bench"+str(i) for i in range(len(tasks)))+"};")
    hdr.append("static const unsigned footprint[]={"+",".join(str(t["mem"]) for t in tasks)+"};")
    (out/"review_cases.h").write_text("\n".join(hdr)+"\n")
    (out/"review.S").write_text("\n".join(asm)+"\n")
    return tasks,jobs


def reject(r,plan):
    idx,mode,peer,a,b=plan["jobs"][r["job"]]
    topology=plan["topology"]
    why=[]
    n=1 if mode=="alone" else 2
    if len(r["samples"])!=n:
        raise ValueError("missing thread")
    for j,v in enumerate(r["samples"]):
        t=plan["tasks"][idx if j==0 else peer]
        expect=v["blocks"]*t["reps"]*t["trip"]
        if v["cpu"]!=([topology["cpu"],plan["peer"]][j]) or v["faults"] or v["switches"]:
            why.append("interference")
        if not (0<v["enabled"]==v["running"]<=v["end"]-v["begin"] and v["cycles"]>0 and v["blocks"]>0):
            why.append("counters")
        if not 0<=v["inst"]-expect<=300*v["blocks"]+256:
            why.append("retired")
    if n==2:
        x,y=r["samples"]
        overlap=min(x["end"],y["end"])-max(x["begin"],y["begin"])
        union=max(x["end"],y["end"])-min(x["begin"],y["begin"])
        if overlap<.90*union:
            why.append("overlap")
    if r["sibling"]!=0 or r["other"] is None or r["other"]>max(90000,(r["samples"][0]["end"]-r["samples"][0]["begin"])//4):
        why.append("activity")
    a,b=r["khz"]
    if a and b and abs(a/b-1)>.02:
        why.append("frequency")
    return why


def summarize(plan,rows):
    values=defaultdict(dict)
    for r in rows:
        i=r["job"]
        if not (0<=i<len(plan["jobs"]) and 0<=r["trial"]<plan["trials"]):
            raise ValueError("sample outside plan")
        if r["reject"]!=reject(r,plan):
            raise ValueError("invalid window classification")
        if r["reject"]:
            continue
        if r["trial"] in values[i]:
            raise ValueError("duplicate observation")
        idx,mode,peer,a,b=plan["jobs"][i]
        t=plan["tasks"][idx]
        threads=r["samples"]
        u=t["work"]*t["reps"]
        def throughput(v):
            rate=u*v["blocks"]/v["cycles"]
            return 1/rate if t["unit"].startswith("cycles/") else rate
        result={"front":throughput(threads[0])}
        if mode=="tiny" and "gradient" in plan.get("panels",[]):
            p=plan["tasks"][peer]
            result["peer_rate"]=threads[1]["blocks"]*p["reps"]*p["work"]/threads[1]["cycles"]
        # Only equivalent work may be combined. Use the union wall-clock interval.
        if mode!="tiny":
            span=max(v["end"] for v in threads)-min(v["begin"] for v in threads)
            result["core_per_ns"]=sum(v["blocks"] for v in threads)*u/span
            if mode=="twin":
                result["second"]=throughput(threads[1])
        values[i][r["trial"]]=result
    points=[]
    for i,(idx,mode,peer,a,b) in enumerate(plan["jobs"]):
        t=plan["tasks"][idx]
        raw=list(values[i].values())
        p=dict(name=t["name"],x=t["x"],mode=mode,store=a,load=b,n=len(raw),unit=t["unit"])
        if mode=="tiny" and "gradient" in plan.get("panels",[]):
            p.update(peer=plan["tasks"][peer]["name"],chains=plan["tasks"][peer]["x"])
        if len(raw)==plan["trials"]:
            for key in raw[0]:
                s=[v[key] for v in raw]
                p[key]=[median(s),min(s),max(s)]
        points.append(p)
    return dict(points=points,unavailable=sum("front" not in p for p in points),attempts=len(rows))

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for flag in ("cpu","peer","control"):
        ap.add_argument("--"+flag,type=int,required=True)
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--node",type=int,required=True)
    ap.add_argument("--trials",type=int,default=5)
    ap.add_argument("--attempts",type=int,default=6,help="bounded retries per cell, including the first observation")
    ap.add_argument("--dense",action="store_true",help="all byte offsets, only for the forward panel")
    ap.add_argument("--panels",default="rename,frontend,memory")
    args=ap.parse_args()
    selected=args.panels.split(",")
    if args.trials<3 or not 1<=args.attempts<=40 or not set(selected)<=set(PANELS):
        ap.error("select valid panels and at least 3 trials")
    if platform.machine()!="aarch64" or platform.system()!="Linux":
        ap.error("requires native Linux AArch64")
    topo=topology(args.cpu)
    if topo["data_lines"]!=[64] or topo["page_size"]!=4096:
        ap.error("review layout expects 64 B data lines and 4 KiB pages")
    ids={args.cpu,args.peer,args.control}
    if not (len(ids)==3 and ids<=os.sched_getaffinity(0) and args.peer in topo["siblings"] and
            args.control not in topo["shared"]+topo["siblings"] and
            all("node"+str(args.node) in topology(c)["nodes"] for c in ids)):
        ap.error("pin to a sibling pair and a control core outside that L3, on the chosen node")
    os.sched_setaffinity(0,{args.control})
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    tasks,jobs=kernels(out,selected,args.dense)
    worker=HERE/"review_worker.c"
    exe=out/"worker"
    subprocess.run(["cc","-O2","-pthread","-Wall","-Wextra","-Werror","-no-pie","-I",out,
                    worker,out/"review.S","-o",exe],check=True)
    plan=dict(topology=topo,peer=args.peer,node=args.node,control=args.control,trials=args.trials,attempts=args.attempts,
              tasks=tasks,jobs=jobs,seed=9731,panels=selected,sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (worker,Path(__file__),exe,out/"review.S",out/"review_cases.h")})
    if set(selected) & {"ports","gradient"}:
        plan["sha256"]["issue_mix.py"]=hashlib.sha256((HERE/"issue_mix.py").read_bytes()).hexdigest()
    dump(out/"plan.json",plan)
    def quiet():
        for _ in range(120):
            a,_=snapshot(topo)
            time.sleep(.15)
            b,_=snapshot(topo)
            mask={args.peer,*topo["shared"]}
            if changes(mask,a,b) is not None and changes(mask,a,b)<15000000:
                return
        raise RuntimeError("LLC domain busy or schedstat unavailable")
    quiet()
    rng=random.Random(plan["seed"])
    rows=[]
    with (out/"raw.jsonl").open("x") as log, subprocess.Popen(
            ["taskset","-c",str(args.cpu),exe,str(args.cpu),str(args.peer)],text=True,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
        if p.stdout.readline().strip()!="ready":
            raise RuntimeError("worker init failed")
        maps=Path(f"/proc/{p.pid}/numa_maps").read_text()
        import re
        if {int(v) for line in maps.splitlines() if "anon=" in line for v in re.findall(r"\bN(\d+)=",line)}!={args.node}:
            raise RuntimeError("unexpected memory placement")
        bad=0
        for trial in range(args.trials):
            ok=0
            for j,i in enumerate(rng.sample(range(len(jobs)),len(jobs))):
                if j%512==0:
                    quiet()
                idx,mode,peer,a,b=jobs[i]
                t=tasks[idx]
                for attempt in range(args.attempts):
                    if attempt and attempt%6==0:
                        quiet()
                    print(idx,t["reps"],t["ring"],a,b,int(t["name"]=="copy"),
                          ("alone","tiny","twin").index(mode),peer,tasks[peer]["reps"],file=p.stdin,flush=True)
                    if p.stdout.readline().strip()!="warm":
                        raise RuntimeError("worker did not finish warmup")
                    x,khz=snapshot(topo)
                    print(1,file=p.stdin,flush=True)
                    v=list(map(int,p.stdout.readline().split()))
                    y,after=snapshot(topo)
                    samples=[dict(zip(FIELDS,v[k:k+len(FIELDS)],strict=True)) for k in range(0,len(v),len(FIELDS))]
                    sib=set(topo["siblings"])-({args.peer} if mode!="alone" else set())
                    row=dict(job=i,trial=trial,attempt=attempt,samples=samples,khz=[khz,after],
                             sibling=changes(sib,x,y),other=changes(topo["shared"],x,y))
                    row["reject"]=reject(row,plan)
                    print(json.dumps(row),file=log,flush=True)
                    rows.append(row)
                    if not row["reject"]:
                        bad=0
                        ok+=1
                        break
                    bad+=1
                    if bad>48:
                        raise RuntimeError("repeated interference or work mismatch: "+str(row))
            print("round",trial+1,ok,"/",len(jobs),flush=True)
        p.stdin.close()
        if p.wait():
            raise RuntimeError("worker failed")
    result=summarize(plan,rows)
    dump(out/"score.json",result)
    if result["unavailable"]:
        raise SystemExit(f"{result['unavailable']} incomplete cells; see score.json")


if __name__=="__main__":
    main()
