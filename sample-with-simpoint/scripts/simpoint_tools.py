#!/usr/bin/env python3
"""Check BBVs, plan fixed-window SimPoint measurements, and aggregate CPI.
Does not collect BBVs, cluster, create checkpoints, or run a simulator.
"""
import argparse
import csv
from fractions import Fraction
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import sys

class InputError(ValueError):
    pass

def need(ok, message):
    if not ok:
        raise InputError(message)

def integer(value, name, minimum=0):
    need(not isinstance(value, bool) and re.fullmatch(r"[0-9]+", str(value).strip()) is not None, f"{name}: expected integer")
    value = int(value)
    need(value >= minimum, f"{name}: must be >= {minimum}")
    return value

def number(value, name, positive=False):
    need(not isinstance(value, bool), f"{name}: boolean is not numeric data")
    try:
        value = float(value)
    except (ValueError, TypeError):
        raise InputError(f"{name}: expected finite number") from None
    need(math.isfinite(value) and (value > 0 if positive else value >= 0), f"{name}: expected finite {'positive' if positive else 'nonnegative'} number")
    return value

def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return {"path": str(Path(path).resolve()), "sha256": h.hexdigest()}

def textfile(path):
    return gzip.open(path, "rt", encoding="utf-8-sig") if str(path).endswith(".gz") else open(path, encoding="utf-8-sig")

def inspect_bbv(path, interval=None):
    n = mass_total = metadata = differing = 0
    low = high = last = None
    mismatches = []
    with textfile(path) as f:
        for line_no, raw in enumerate(f, 1):
            line = raw.strip()
            if not line:
                continue
            if not line.startswith("T"):
                metadata += 1
                continue
            terms = line[1:].split()
            need(terms, f"{path}:{line_no}: empty T vector")
            ids = set()
            mass = 0
            for term in terms:
                m = re.fullmatch(r":([0-9]+):([0-9]+)", term)
                need(m is not None, f"{path}:{line_no}: malformed BBV term {term!r}")
                block, count = map(int, m.groups())
                need(block not in ids, f"{path}:{line_no}: duplicate basic block")
                need(count > 0, f"{path}:{line_no}: nonpositive contribution")
                ids.add(block)
                mass += count
            if interval is not None and mass != interval:
                differing += 1
                if len(mismatches) < 20:
                    mismatches.append({"interval_index": n, "vector_mass": mass})
            n += 1
            mass_total += mass
            low = mass if low is None else min(low, mass)
            high = mass if high is None else max(high, mass)
            last = mass
    need(n > 0, f"{path}: no T vectors")
    return {"intervals": n, "total_vector_mass": mass_total,
            "minimum_vector_mass": low, "maximum_vector_mass": high,
            "last_vector_mass": last, "ignored_metadata_lines": metadata,
            "declared_interval": interval, "mass_mismatch_count": differing,
            "mass_mismatch_examples": mismatches,
            "warning": "Vector mass does not prove equivalent simulator instruction boundaries."}

def pairs(path, is_weight=False):
    rows = {}
    with textfile(path) as f:
        for line_no, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            cells = line.split()
            need(len(cells) == 2, f"{path}:{line_no}: expected VALUE CLUSTER_LABEL")
            label = integer(cells[1], "cluster label")
            need(label not in rows, f"{path}:{line_no}: duplicate cluster label")
            if is_weight:
                number(cells[0], "weight", True)
                rows[label] = Fraction(cells[0])
            else:
                rows[label] = integer(cells[0], "interval index")
    need(rows, f"{path}: no data")
    return rows

def workload_digest(path, start, length):
    manifest = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    need(isinstance(manifest, dict), "workload manifest must be a JSON object")
    command, platform, roi = (manifest.get(key) for key in ("command", "platform", "roi"))
    need(all(isinstance(group, dict) for group in (command, platform, roi)),
         "workload requires command, platform and roi objects")
    argv = command.get("argv")
    need(isinstance(argv, list) and argv and all(isinstance(arg, str) for arg in argv)
         and argv[0].strip(), "workload requires executable argv")
    need(re.fullmatch(r"[0-9a-fA-F]{64}", str(command.get("binary_sha256"))),
         "workload requires a binary SHA-256")
    inputs = command.get("input_files")
    need(isinstance(inputs, list), "list all input files and their SHA-256 hashes (use [] for no files)")
    for item in inputs:
        need(isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip()
             and re.fullmatch(r"[0-9a-fA-F]{64}", str(item.get("sha256"))),
             "each input file needs a path and SHA-256")
    need(integer(platform.get("threads"), "workload threads", 1) == 1,
         "this estimator requires one thread")
    need(integer(roi.get("absolute_start_inst"), "workload ROI start") == start
         and integer(roi.get("instructions"), "workload ROI length", 1) == length,
         "workload ROI differs from plan")
    need(isinstance(roi.get("counting_convention"), str) and roi["counting_convention"].strip(),
         "specify the workload instruction counter")
    return digest(path)["sha256"]

def record(sid, label, index, length, offset, roi_start, warmup, earliest, raw_weight, weight):
    start = roi_start + offset
    need(earliest <= start, f"{sid}: measurement starts before earliest restorable instruction")
    warm_start = max(earliest, start - warmup)
    return {"sample_id": sid, "cluster_label": label, "interval_index": index,
            "start_inst": start, "end_inst": start + length,
            "measure_instructions": length, "warmup_start_inst": warm_start,
            "warmup_instructions": start - warm_start,
            "warmup_shortfall": warmup - (start - warm_start),
            "original_cluster_weight": raw_weight, "roi_instruction_weight": weight}

def make_plan(a):
    interval = integer(a.interval, "interval", 1)
    roi = integer(a.roi_instructions, "ROI length", 1)
    start = integer(a.roi_start, "ROI start")
    warmup = integer(a.warmup, "warmup")
    earliest = integer(a.earliest_restorable_inst, "earliest restorable instruction")
    coverage = number(a.coverage, "coverage", True)
    requested = Fraction(str(a.coverage))
    need(requested <= 1, "coverage must be <= 1")
    n, tail = divmod(roi, interval)
    need(n > 0, "ROI has no complete interval: run detailed simulation directly")
    need(tail == 0 or a.tail_policy != "error",
         "Partial tail: isolate before clustering; choose --tail-policy separate or omit")
    bbv = inspect_bbv(a.bbv, interval)
    need(bbv["intervals"] == n, f"BBV must contain {n} complete ROI windows; found {bbv['intervals']}. Separate any partial tail before clustering.")
    points, weights = pairs(a.simpoints), pairs(a.weights, True)
    need(points.keys() == weights.keys(), "simpoints and weights have different cluster labels")
    need(all(w <= 1 + 1e-6 for w in weights.values()), "cluster weight exceeds 1")
    need(len(set(points.values())) == len(points), "duplicate representative interval")
    need(all(i < n for i in points.values()), "representative index outside complete-window population")
    exact_total = sum(weights.values())
    total = float(exact_total)
    need(abs(total - 1) <= 1e-6,
         f"Full original weights must sum to 1 within 1e-6; got {total}. Use --coverage for explicit truncation.")
    order = sorted(points, key=lambda x: (-weights[x], x))
    target = requested * exact_total
    chosen, acc = [], 0
    for label in order:
        if acc >= target:
            break
        chosen.append(label)
        acc += weights[label]
    prefix = Fraction(n * interval, roi)
    samples = [record(f"cluster-{c}", c, points[c], interval, points[c] * interval,
                      start, warmup, earliest, float(weights[c]), float(weights[c] / exact_total * prefix))
               for c in chosen]
    if tail and a.tail_policy == "separate":
        samples.append(record("tail", None, n, tail, n * interval, start, warmup, earliest, None, tail / roi))
    samples.sort(key=lambda row: row["start_inst"])
    fraction = math.fsum(row["roi_instruction_weight"] for row in samples)
    chosen_labels = set(chosen)
    omitted_labels = [label for label in order if label not in chosen_labels]
    omitted_weights = [float(weights[c] / exact_total * prefix) for c in omitted_labels]
    if tail and a.tail_policy == "omit":
        omitted_weights.append(tail / roi)
    plan = {"schema_version": "simpoint-plan-v1", "method": "official-simpoint-fixed-instruction-windows",
            "roi_start_inst": start, "roi_instructions": roi, "interval_instructions": interval,
            "complete_profile_intervals": n, "partial_tail_instructions": tail, "tail_policy": a.tail_policy,
            "requested_cluster_coverage": coverage, "input_cluster_weight_sum": total,
            "weight_roundoff_scale": 1 / total, "represented_instruction_fraction": fraction,
            "omitted_instruction_fraction": math.fsum(omitted_weights),
            "omitted_cluster_labels": omitted_labels,
            "warmup_requested": warmup, "earliest_restorable_inst": earliest,
            "counting_convention": "zero-based absolute counts; half-open instruction intervals; one thread",
            "alignment_status": "requires_backend_verification",
            "detailed_instruction_fraction": sum(row["measure_instructions"] for row in samples) / roi,
            "sources": {"bbv": digest(a.bbv), "simpoints": digest(a.simpoints), "weights": digest(a.weights)},
            "bbv_inspection": bbv, "samples": samples}
    if a.workload:
        plan.update(schema_version="simpoint-plan-v2", workload_sha256=workload_digest(a.workload, start, roi))
    return plan

def load_plan(path):
    p = json.loads(Path(path).read_text(encoding="utf-8"))
    need(isinstance(p, dict), "plan must be a JSON object")
    need(p.get("schema_version") in ("simpoint-plan-v1", "simpoint-plan-v2"), "unsupported plan schema")
    if p["schema_version"] == "simpoint-plan-v2":
        need(re.fullmatch(r"[0-9a-f]{64}", str(p.get("workload_sha256"))), "missing workload SHA-256")
    need(isinstance(p.get("samples"), list) and p["samples"], "plan has no samples")
    start = integer(p.get("roi_start_inst"), "ROI start")
    roi = integer(p.get("roi_instructions"), "ROI length", 1)
    ids = set()
    for row in p["samples"]:
        need(isinstance(row, dict), "sample must be an object")
        sid = row.get("sample_id")
        need(isinstance(sid, str) and sid and sid not in ids, "invalid or duplicate sample id")
        ids.add(sid)
        first = integer(row.get("start_inst"), "sample start")
        last = integer(row.get("end_inst"), "sample end")
        length = integer(row.get("measure_instructions"), "sample length", 1)
        need(last - first == length and start <= first < last <= start + roi, "sample bounds are inconsistent")
        row["start_inst"] = first
        row["measure_instructions"] = length
        row["roi_instruction_weight"] = number(row.get("roi_instruction_weight"), "sample weight", True)
    total = math.fsum(row["roi_instruction_weight"] for row in p["samples"])
    fraction = number(p.get("represented_instruction_fraction"), "represented fraction", True)
    omitted = number(p.get("omitted_instruction_fraction"), "omitted fraction")
    need(total <= 1 + 1e-12 and math.isclose(total, fraction, rel_tol=0, abs_tol=1e-12), "plan weights disagree with represented fraction")
    need(math.isclose(total + omitted, 1, rel_tol=0, abs_tol=1e-12), "plan omitted fraction disagrees with weights")
    p.update(roi_instructions=roi, represented_instruction_fraction=total, omitted_instruction_fraction=omitted)
    return p

def score_run(p, plan_source, measurement_path, config_id):
    need(config_id.strip(), "config-id must be nonempty")
    samples = {row["sample_id"]: row for row in p["samples"]}
    flags = ("valid", "warmup_excluded", "alignment_verified", "state_verified")
    required = {"sample_id", "config_id", "instructions", "cycles", *flags}
    bound = p["schema_version"] == "simpoint-plan-v2"
    if bound:
        required.update(("plan_sha256", "workload_sha256", "start_inst"))
    measured = {}
    with Path(measurement_path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        need(len(reader.fieldnames or []) == len(set(reader.fieldnames or [])), "CSV has duplicate column names")
        need(required <= set(reader.fieldnames or []), f"CSV requires {sorted(required)}")
        for line_no, row in enumerate(reader, 2):
            need(None not in row and all(row[x] is not None for x in required), f"line {line_no}: malformed CSV")
            sid = row["sample_id"].strip()
            need(sid in samples and sid not in measured, f"line {line_no}: unplanned or duplicate sample {sid}")
            need(row["config_id"].strip() == config_id, f"{sid}: config_id mismatch")
            if not bound:
                need(not row.get("plan_sha256") and not row.get("workload_sha256"),
                     f"{sid}: measurement has a binding; use its original v2 plan")
            if bound:
                need(row["plan_sha256"] == plan_source["sha256"], f"{sid}: plan SHA-256 mismatch")
                need(row["workload_sha256"] == p["workload_sha256"], f"{sid}: workload SHA-256 mismatch")
                need(integer(row["start_inst"], f"{sid} observed start") == samples[sid]["start_inst"],
                     f"{sid}: observed measurement start differs from plan")
            for flag in flags:
                need(row[flag].strip().lower() == "true", f"{sid}: {flag} must be explicitly true after verification")
            instructions = integer(row["instructions"], f"{sid} instructions", 1)
            need(instructions == samples[sid]["measure_instructions"], f"{sid}: measurement length differs from plan")
            cycles = number(row["cycles"], f"{sid} cycles", True)
            measured[sid] = {"instructions": instructions, "cycles": cycles, "cpi": cycles / instructions}
    need(measured.keys() == samples.keys(), f"missing samples: {sorted(samples.keys() - measured.keys())}")
    contribution = math.fsum(samples[sid]["roi_instruction_weight"] * row["cpi"] for sid, row in measured.items())
    need(math.isfinite(contribution) and contribution > 0, "nonfinite or zero aggregate CPI")
    fraction = p["represented_instruction_fraction"]
    skipped_tail = p.get("tail_policy") == "omit" and p.get("partial_tail_instructions", 0) > 0
    complete = (not skipped_tail and not p.get("omitted_cluster_labels")
                and p["omitted_instruction_fraction"] <= 1e-12)
    cpi = contribution / fraction
    return {"schema_version": "simpoint-summary-v1", "config_id": config_id,
              "measurement_binding": "plan_workload_and_start" if bound else "legacy_unbound",
              "scope": "full_roi_estimate" if complete else "represented_regions_only",
              "represented_instruction_fraction": fraction,
              "omitted_instruction_fraction": p["omitted_instruction_fraction"],
              "weighted_cpi_contribution": contribution,
              "represented_regions_cpi_estimate": cpi, "represented_regions_ipc_estimate": 1 / cpi,
              "full_roi_cpi_estimate": contribution if complete else None,
              "full_roi_ipc_estimate": 1 / contribution if complete else None,
              "full_roi_cycles_estimate": p["roi_instructions"] * contribution if complete else None,
              "detailed_instructions_measured": sum(row["instructions"] for row in measured.values()),
              "per_sample": measured, "validation": {"status": "no_full_roi_reference"},
              "sources": {"plan": plan_source, "measurements": digest(measurement_path)}}

def aggregate(a):
    p = load_plan(a.plan)
    result = score_run(p, digest(a.plan), a.measurements, a.config_id)
    if a.reference_cpi is not None:
        reference = number(a.reference_cpi, "reference CPI", True)
        tolerance = number(a.max_relative_error, "max relative error")
        estimate = result["full_roi_cpi_estimate"]
        need(estimate is not None, "Cannot validate full ROI CPI against partial coverage")
        error = abs(estimate - reference) / reference
        result["validation"] = {"status": "passed" if error <= tolerance else "failed",
                                "reference_cpi": reference, "relative_error": error,
                                "max_relative_error": tolerance,
                                "scope": "same-workload full detailed simulation reference; sampling error only"}
    return result

def compare(a):
    p = load_plan(a.plan)
    need(p["schema_version"] == "simpoint-plan-v2", "paired comparison requires a plan made with --workload")
    need(a.baseline_id != a.candidate_id, "use distinct configuration IDs")
    plan_source = digest(a.plan)
    baseline = score_run(p, plan_source, a.baseline, a.baseline_id)
    candidate = score_run(p, plan_source, a.candidate, a.candidate_id)
    base_cpi = baseline["represented_regions_cpi_estimate"]
    cand_cpi = candidate["represented_regions_cpi_estimate"]
    reduction = 100 * (1 - cand_cpi / base_cpi)
    result = {"schema_version": "simpoint-comparison-v1", "scope": baseline["scope"],
            "represented_instruction_fraction": p["represented_instruction_fraction"],
            "workload_sha256": p["workload_sha256"], "plan_sha256": plan_source["sha256"],
            "baseline": {"config_id": a.baseline_id, "cpi": base_cpi, "source": baseline["sources"]["measurements"]},
            "candidate": {"config_id": a.candidate_id, "cpi": cand_cpi, "source": candidate["sources"]["measurements"]},
            "represented_cycle_reduction_pct": reduction,
            "full_roi_cycle_reduction_pct": reduction if baseline["full_roi_cpi_estimate"] is not None else None,
            "paired_samples": len(p["samples"]), "validation": {"status": "no_full_roi_reference"}}
    if a.reference_baseline_cpi is not None or a.reference_candidate_cpi is not None:
        need(a.reference_baseline_cpi is not None and a.reference_candidate_cpi is not None,
             "supply both continuous reference CPIs")
        need(result["full_roi_cycle_reduction_pct"] is not None, "cannot validate full ROI from partial coverage")
        ref_a = number(a.reference_baseline_cpi, "baseline reference CPI", True)
        ref_b = number(a.reference_candidate_cpi, "candidate reference CPI", True)
        ref_reduction = 100 * (1 - ref_b / ref_a)
        result["validation"] = {"status": "compared_to_continuous_detailed_simulation",
                                "baseline_reference_cpi": ref_a, "candidate_reference_cpi": ref_b,
                                "baseline_cpi_error_pct": 100 * (base_cpi / ref_a - 1),
                                "candidate_cpi_error_pct": 100 * (cand_cpi / ref_b - 1),
                                "reference_cycle_reduction_pct": ref_reduction,
                                "reduction_error_pp": reduction - ref_reduction}
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    check = subs.add_parser("inspect-bbv", help="stream and inspect T-format BBV")
    check.add_argument("--bbv", required=True)
    check.add_argument("--interval", type=int)
    plan = subs.add_parser("plan", help="plan fixed-window samples from official outputs")
    for flag in ("bbv", "simpoints", "weights"):
        plan.add_argument("--" + flag, required=True)
    plan.add_argument("--interval", type=int, required=True)
    plan.add_argument("--roi-instructions", type=int, required=True)
    plan.add_argument("--roi-start", type=int, default=0)
    plan.add_argument("--warmup", type=int, required=True)
    plan.add_argument("--earliest-restorable-inst", type=int, default=0)
    plan.add_argument("--workload", help="frozen workload manifest; binds the plan to measurement receipts")
    plan.add_argument("--coverage", default="1")
    plan.add_argument("--tail-policy", choices=("error", "separate", "omit"), default="error")
    agg = subs.add_parser("aggregate", help="aggregate verified measurements using instruction weights")
    agg.add_argument("--plan", required=True)
    agg.add_argument("--measurements", required=True)
    agg.add_argument("--config-id", required=True)
    agg.add_argument("--reference-cpi", type=float)
    agg.add_argument("--max-relative-error", type=float, default=0.05)
    paired = subs.add_parser("compare", help="compare two hardware configurations on the same bound windows")
    for name in ("plan", "baseline", "candidate", "baseline-id", "candidate-id"):
        paired.add_argument("--" + name, required=True)
    for side in ("baseline", "candidate"):
        paired.add_argument("--reference-" + side + "-cpi", type=float)
    for child in (check, plan, agg, paired):
        child.add_argument("--out", help="JSON file; stdout when omitted")
    a = parser.parse_args()
    try:
        if a.command == "inspect-bbv":
            interval = integer(a.interval, "interval", 1) if a.interval is not None else None
            result = inspect_bbv(a.bbv, interval)
        elif a.command == "plan":
            result = make_plan(a)
        elif a.command == "aggregate":
            result = aggregate(a)
        else:
            result = compare(a)
        encoded = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if a.out:
            target = Path(a.out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        return 2 if result.get("validation", {}).get("status") == "failed" else 0
    except (InputError, OSError, EOFError, OverflowError, json.JSONDecodeError, csv.Error, UnicodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
