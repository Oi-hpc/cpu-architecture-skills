#!/usr/bin/env python3
"""Compare aggregate direct-branch and sequential curves on held-out code layouts."""
import argparse
import hashlib
import json
import math
import re
import sys
import tempfile
from itertools import product
from pathlib import Path
from statistics import median


SCHEMA = "btb-model-curves-v1"
UNIT = "core cycles / visited site"
MODES = ("direct", "sequential")
FIELDS = ("sites", "stride", "offset", "mode")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def finite_pos(x):
    return type(x) in (int, float) and math.isfinite(x) and x > 0


def hash_id(x):
    return isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x)


def key(row):
    return tuple(row[f] for f in FIELDS)


def read_native(folder):
    m = json.loads((folder / "manifest.json").read_text())
    digest = sha((folder / "native").read_bytes())
    require(digest == m["sha256"]["native"], "native ELF hash mismatch")
    cases = m["cases"]
    grids = [sorted({c[f] for c in cases}) for f in FIELDS[:3]]
    unique = {key(c) for c in cases}
    require(len(cases) == len(unique) and unique == set(product(*grids, MODES)), "incomplete hardware control grid")
    require(len(grids[0]) >= 2 and len(grids[1]) >= 2 and len(grids[2]) >= 2,
            "at least two site counts, strides and origins are needed for layout validation")
    require(m["trials"] >= 3, "at least three hardware trials are needed")
    visits, data = {}, {}
    for line in (folder / "samples.jsonl").read_text().splitlines():
        r = json.loads(line)
        i, trial = r["case"], r["trial"]
        require(type(i) is int and 0 <= i < len(cases) and type(trial) is int and 0 <= trial < m["trials"],
                "bad case or trial index in hardware data")
        c = cases[i]
        k = key(c)
        laps = max(8, (m["target_sites"] + c["sites"] - 1) // c["sites"])
        units = c["sites"] * laps
        require(r["laps"] == laps and r["units"] == units and r["cpu_after"] == m["cpu"], "hardware work or CPU mismatch")
        require(finite_pos(r["cycles"]) and r["cycles_enabled_ns"] == r["cycles_running_ns"] > 0,
                "comparable hardware PMU cycles are required for all samples")
        require(finite_pos(r["instructions"]) and r["instructions_enabled_ns"] == r["instructions_running_ns"] > 0 and
                abs(r["instructions"] - r["expected_instructions"]) <= 2048 + 0.005 * r["expected_instructions"],
                "hardware instruction count did not confirm the ROI")
        require(r["end_pc"]-r["first_pc"] == c["sites"]*c["stride"] and r["first_pc"] % 4096 == c["offset"],
                "hardware code span or origin mismatch")
        recipe = dict(c, first_pc=r["first_pc"], end_pc=r["end_pc"], laps=laps, units=units)
        require(k not in visits or visits[k] == recipe, "hardware PCs or work changed across trials")
        require((k, trial) not in data, "duplicate hardware trial")
        visits[k] = recipe
        data[k, trial] = r["cycles"] / units
    require(len(data) == len(cases) * m["trials"], "incomplete hardware trials")
    return m, digest, visits, data


def template(m, elf, visits):
    return dict(schema=SCHEMA, model_id=None, simulator_sha256=None, fixed_config_sha256=None,
                config_sha256=None, btb_levels=[], elf_sha256=elf, isa=m["isa"], unit=UNIT,
                warm_laps=m["warm_laps"], rows=[dict(v, roi_cycles=None) for v in visits.values()])


def load_models(files, m, elf, visits):
    models, ids, configs = [], set(), set()
    family = None
    for f in files:
        d = json.loads(f.read_text())
        require(d["schema"] == SCHEMA and d["unit"] == UNIT, "model requires core cycles per visited site: " + str(f))
        require(d["elf_sha256"] == elf and d["isa"] == m["isa"] and d["warm_laps"] == m["warm_laps"],
                "ELF, ISA or warmup mismatch: " + str(f))
        for field in ("simulator_sha256", "fixed_config_sha256", "config_sha256"):
            require(hash_id(d[field]), "expected a SHA-256 for " + field)
        frozen = (d["simulator_sha256"], d["fixed_config_sha256"])
        require(family is None or family == frozen, "model family or settings outside BTB changed")
        family = frozen
        require(isinstance(d["model_id"], str) and d["model_id"].strip() and d["model_id"] not in ids,
                "duplicate or missing model ID")
        require(d["config_sha256"] not in configs, "duplicate configuration hash")
        ids.add(d["model_id"])
        configs.add(d["config_sha256"])
        require(isinstance(d["btb_levels"], list) and d["btb_levels"], "declare levels from the actual model configuration")
        for level in d["btb_levels"]:
            require(type(level["entries"]) is int and type(level["ways"]) is int and
                    0 < level["ways"] <= level["entries"] and level["entries"] % level["ways"] == 0,
                    "invalid entries or ways")
        values = {}
        for r in d["rows"]:
            k = key(r)
            require(k in visits and k not in values, "extra or duplicate simulated layout")
            for item, val in visits[k].items():
                require(r[item] == val, "mismatched layout/control/address/work: " + item)
            require(finite_pos(r["roi_cycles"]), "positive ROI cycle counts required")
            values[k] = r["roi_cycles"] / r["units"]
        require(values.keys() == visits.keys(), "model missing a hardware layout or control")
        models.append((d, values, sha(f.read_bytes())))
    require(len(models) >= 2, "supply at least two different candidate configurations")
    require(len({tuple((x["entries"], x["ways"]) for x in d["btb_levels"]) for d, _, _ in models}) >= 2,
            "no candidate level/geometry variation")
    return models


def errors(values, data, trial, origins):
    absolute = [[], [], []]
    for (n, s, o, mode), direct in values.items():
        if o not in origins or mode != "direct":
            continue
        ctrl = values[n, s, o, "sequential"]
        ref_d, ref_c = (data[(n, s, o, v), trial] for v in MODES)
        for terms, ratio in zip(absolute, (direct/ref_d, ctrl/ref_c, (direct/ctrl)/(ref_d/ref_c))):
            terms.append(100 * abs(ratio - 1))
    parts = [sum(t) / len(t) for t in absolute]
    return parts + [sum(parts)/len(parts)]


def score(m, visits, data, models, holdout, margin, limit):
    origins = {k[2] for k in visits}
    holdout = set(holdout)
    fit = origins - holdout
    require(holdout and holdout <= origins and fit, "hold out at least one measured origin and retain training layouts")
    # Score across the entire sweep for each randomized hardware trial.
    def group(selected):
        trials, table = {}, {}
        for model, values, _ in models:
            trial_errors = [errors(values, data, t, selected) for t in range(m["trials"])]
            parts = [median(col) for col in zip(*trial_errors)]
            name = model["model_id"]
            trials[name] = [e[-1] for e in trial_errors]
            table[name] = dict(zip(("direct_mape", "control_mape", "direct_control_ratio_mape", "score"), parts))
        def beats(a, b):
            return sum(y-x > margin for x,y in zip(trials[a],trials[b])) * 5 >= 4 * m["trials"]
        contenders = [a for a in trials if not any(beats(b, a) for b in trials if b != a)]
        winners = [a for a in contenders if all(beats(a, b) for b in trials if b != a) and
                   max(table[a][k] for k in ("direct_mape","control_mape","direct_control_ratio_mape")) <= limit]
        return dict(origins=sorted(selected), metrics=table, trial_scores=trials,
                    contenders=sorted(contenders or trials), winner=winners[0] if len(winners) == 1 else None)
    training, validation = group(fit), group(holdout)
    winner = training["winner"] if training["winner"] == validation["winner"] else None
    # A validation reversal keeps both models; a tie or an inadequate absolute fit may keep the entire family.
    retained = sorted(set(training["contenders"] + validation["contenders"]))
    if winner is None and len(retained) < 2:
        retained = sorted(d["model_id"] for d, _, _ in models)
    return dict(status="stable_best_in_supplied_family" if winner else "unresolved", selected_model=winner,
                retained_models=[winner] if winner else retained, physical_ways=None,
                training=training, holdout=validation, required_margin_pp=margin, maximum_component_mape_percent=limit,
                candidates={d["model_id"]:dict(levels=d["btb_levels"], config_sha256=d["config_sha256"],
                            simulator_sha256=d["simulator_sha256"], fixed_config_sha256=d["fixed_config_sha256"],
                            curve_file_sha256=origin) for d, _, origin in models})


def compare(folder, files, held, margin, limit):
    require(math.isfinite(margin) and margin >= 0 and finite_pos(limit), "invalid comparison tolerances")
    m, elf, visits, data = read_native(folder)
    models = load_models(files, m, elf, visits)
    default = [max(k[2] for k in visits)]
    result = score(m, visits, data, models, default if held is None else held, margin, limit)
    result.update(elf_sha256=elf, unit=UNIT)
    return result


def write_new(path, obj):
    with path.open("x", encoding="utf-8") as f:
        print(json.dumps(obj, indent=2, allow_nan=False), file=f)


def selftest():
    """Analytic lookup-cost curves with known labels, equal curves and a deliberately reversed holdout."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cases, rows, pc = [], [], 0x400000
        for n, stride, o, mode in product((32,128,512), (8,32), (0,64), MODES):
            c = dict(sites=n, stride=stride, offset=o, mode=mode, span_bytes=n*stride)
            pc = ((pc+4095)//4096)*4096 + o
            cost = (2 if n < 256 else 4) if mode=="direct" else stride/4
            laps = max(8, 4096//n)
            for t in range(5):
                rows.append(dict(case=len(cases), trial=t, laps=laps, units=n*laps,
                                 first_pc=pc, end_pc=pc+c["span_bytes"], cpu_after=1, expected_instructions=12345,
                                 instructions=12345, cycles=cost*n*laps*(1+(t-2)*0.001), cycles_enabled_ns=5,
                                 cycles_running_ns=5, instructions_enabled_ns=5, instructions_running_ns=5))
            cases.append(c)
            pc += c["span_bytes"]
        binary = b"synthetic-BTB-fixture"
        (root/"native").write_bytes(binary)
        manifest = dict(cases=cases,sha256={"native":sha(binary)},cpu=1,trials=5,target_sites=4096,
                        warm_laps=16,isa="synthetic")
        write_new(root/"manifest.json",manifest)
        (root/"samples.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
        m, elf, visits, _ = read_native(root)
        files = []
        for case_type in ("separated", "identical", "reversed"):
            pair = []
            for i in (0,1):
                d = template(m,elf,visits)
                d.update(model_id="candidate"+str(i),simulator_sha256=sha(b"binary"),fixed_config_sha256=sha(b"family"),
                         config_sha256=sha(bytes([i])),btb_levels=[dict(entries=256,ways=2**i)])
                for r in d["rows"]:
                    cost = (2 if r["sites"]<256 else 4) if r["mode"]=="direct" else r["stride"]/4
                    deviates = (i==1) if case_type=="separated" else (i!=r["offset"]//64 and case_type=="reversed")
                    if deviates and r["mode"]=="direct": cost *= 1.5
                    r["roi_cycles"]=round(cost*r["units"])
                f = root/(case_type+str(i)+".json")
                write_new(f,d)
                pair.append(f)
            out = compare(root,pair,[64],3,20)
            require(out["selected_model"] == ("candidate0" if case_type=="separated" else None), case_type)
            if case_type!="separated": require(len(out["retained_models"])==2,case_type)
            files = pair
        for issue in ("grid", "address", "unit"):
            d = json.loads(files[0].read_text())
            if issue == "grid": d["rows"].pop()
            elif issue == "address": d["rows"][0]["first_pc"] += 8
            else: d["unit"]="ns"
            path=root/(issue+".json")
            write_new(path,d)
            try: compare(root,[path,files[1]],None,3,20)
            except ValueError: continue
            raise ValueError("invalid model accepted: "+issue)
    return {"positive_control":"candidate0","tie":"unresolved","holdout_reversal":"unresolved",
            "invalid_grid_address_unit":"rejected"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command",required=True)
    sub.add_parser("selftest")
    for action in ("template","compare"):
        s = sub.add_parser(action)
        s.add_argument("--native",required=True,type=Path)
        s.add_argument("--out",required=True,type=Path,help="new JSON file")
        if action=="compare":
            s.add_argument("--models",type=Path,nargs="+",required=True)
            s.add_argument("--holdout-offsets",type=lambda x:[int(v) for v in x.split(",")])
            s.add_argument("--margin-pp",type=float,default=3)
            s.add_argument("--max-mape",type=float,default=20)
    a = p.parse_args()
    if a.command=="selftest": print(json.dumps(selftest()))
    elif a.command=="template":
        m,elf,visits,_=read_native(a.native)
        write_new(a.out,template(m,elf,visits))
    else: write_new(a.out,compare(a.native,a.models,a.holdout_offsets,a.margin_pp,a.max_mape))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError) as err:
        sys.exit(str(err))
