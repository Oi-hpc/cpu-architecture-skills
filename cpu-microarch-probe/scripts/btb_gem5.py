#!/usr/bin/env python3
"""Run the same marked BTB ELF on known SimpleBTB configurations of a compatible gem5 SE model."""
import argparse
import configparser
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from btb_candidates import compare, key, read_native, require, sha, template, write_new
from probe import csv_numbers, positive


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for data in iter(lambda: f.read(1 << 20), b""):
            digest.update(data)
    return digest.hexdigest()


def read_roi(window, recipe, warm, entries, ways):
    cfg = configparser.RawConfigParser(strict=False)
    cfg.read(window/"config.ini")
    btb = cfg["system.detailed.branchPred.btb"]
    index = cfg["system.detailed.branchPred.btb.btbIndexingPolicy"]
    require(btb["type"]=="SimpleBTB" and btb.getint("numEntries")==entries and
            btb.getint("associativity")==ways and index.getint("assoc")==ways and
            index.getint("num_entries")==entries, "instantiated SimpleBTB/indexing parameters differ from plan")
    log = (window/"console.log").read_text(errors="replace")
    records = [json.loads(l) for l in log.splitlines() if l.startswith('{"value":')]
    require(len(records)==1 and records[0]==dict(value=recipe["laps"],warm_value=warm,
            first_pc=recipe["first_pc"],end_pc=recipe["end_pc"]), "guest PCs, warmup or checksum mismatch")
    events=json.loads((window/"roi-events.json").read_text())
    require([e["cause"] for e in events[:3]]==["switchcpu","workbegin","workend"] and events[-1]["code"]==0,
            "invalid gem5 ROI marker sequence or guest exit")
    stats_text=(window/"stats.txt").read_text()
    blocks=re.findall(r"Begin Simulation Statistics(.*?)End Simulation Statistics",stats_text,re.S)
    for block in blocks:
        stats={w[0]:w[1] for line in block.splitlines() if len(w:=line.split())>=2}
        if int(stats.get("finalTick",-1))==events[2]["tick"]:
            cycles=int(stats["system.detailed.numCycles"])
            require(cycles>0,"empty gem5 ROI")
            return dict(recipe, roi_cycles=cycles, config_ini_sha256=file_hash(window/"config.ini"),
                        marker_sha256=file_hash(window/"roi-events.json"), stats_sha256=file_hash(window/"stats.txt"),
                        log_sha256=file_hash(window/"console.log"))
    raise ValueError("no stats block matches the measured workend")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("native","out","gem5","config","profile"):
        p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("--entries",type=positive,default=128)
    p.add_argument("--ways",type=csv_numbers,default=[1,4])
    p.add_argument("--jobs",type=positive,default=1)
    p.add_argument("--timeout",type=positive,default=600,help="seconds allowed for each simulator run")
    a=p.parse_args()
    require(len(a.ways)>=2 and all(0<w<=a.entries and a.entries%w==0 and
            (a.entries//w & (a.entries//w-1))==0 for w in a.ways),"need two different valid power-of-two set geometries")
    paths={k:getattr(a,k).resolve(strict=True) for k in ("gem5","config","profile","native")}
    m,elf_hash,visits,_ = read_native(paths["native"])
    require(m["isa"]=="aarch64" and "m5ops_sha256" in m,"rerun native btb.py with --m5ops")
    elf=paths["native"]/"native"
    original=paths["config"].read_text()
    anchor="root = Root(full_system=fs, system=system)"
    require(original.count(anchor)==1,"expected one Root initialization point in the SE script")
    out=a.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    inputs={k:file_hash(paths[k]) for k in ("gem5","config","profile")}
    frozen=sha(json.dumps(inputs,sort_keys=True).encode())
    write_new(out/"plan.json",dict(inputs=inputs, elf_sha256=elf_hash,entries=a.entries,ways=a.ways,
                                  ncases=len(visits),holdout_offsets=[max(k[2] for k in visits)]))
    outputs=[]
    for ways in a.ways:
        tag="btb%d-%dway"%(a.entries,ways)
        cfg=out/(tag+".py")
        cfg.write_text(original.replace(anchor,
            "system.detailed.branchPred.btb.numEntries = %d\nsystem.detailed.branchPred.btb.associativity = %d\n" %
            (a.entries,ways) + anchor),encoding="utf-8")
        model=template(m,elf_hash,visits)
        model.update(model_id=tag,simulator_sha256=inputs["gem5"],fixed_config_sha256=frozen,
                     config_sha256=sha((file_hash(cfg) + inputs["profile"]).encode()),
                     btb_levels=[dict(type="SimpleBTB",entries=a.entries,ways=ways)])

        def simulate(i):
            c=m["cases"][i]
            recipe=visits[key(c)]
            folder=out/(tag+"-case%d"%i)
            folder.mkdir()
            cmd=[paths["gem5"],"--listener-mode=off","-d",folder,cfg,"--profile",paths["profile"],elf,
                 str(i),"-1",str(recipe["laps"]),str(m["warm_laps"]),"se","-"]
            env=os.environ.copy()
            env["PYTHONPATH"]=str(paths["config"].parent)+os.pathsep+env.get("PYTHONPATH","")
            with (folder/"console.log").open("w") as log:
                subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,check=True,env=env,timeout=a.timeout)
            row=read_roi(folder,recipe,m["warm_laps"],a.entries,ways)
            print(tag,i,row["roi_cycles"],flush=True)
            return row
        with ThreadPoolExecutor(max_workers=a.jobs) as workers:
            model["rows"]=list(workers.map(simulate,range(len(m["cases"]))))
        path=out/(tag+".json")
        write_new(path,model)
        outputs.append(path)
    write_new(out/"fit.json",compare(paths["native"],outputs,None,3,20))


if __name__=="__main__":
    try:
        main()
    except (OSError,KeyError,ValueError,subprocess.SubprocessError) as err:
        sys.exit(str(err))
