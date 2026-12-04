#!/usr/bin/env python3
"""Plan reproducible stratified checkpoint samples and summarize fixed-budget runs.

This is a LiveSim-inspired workflow helper, not a simulator or LiveCache clone.
Only equal-instruction, non-overlapping windows and frame-count weights are supported.
"""

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def fail(message):
    raise ValueError(message)


def integer(value, label, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        fail(f"{label} must be an integer >= {minimum}")
    return value


def number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(f"{label} must be a finite number")
    if not math.isfinite(value):
        fail(f"{label} must be finite")
    return float(value)


def string(value, label):
    if not isinstance(value, str) or not value.strip():
        fail(f"{label} must be a nonempty string")
    return value


def mapping(value, label):
    if not isinstance(value, dict):
        fail(f"{label} must be an object")
    return value


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_json(path):
    def reject_constant(value):
        fail(f"non-finite JSON number: {value}")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle, object_pairs_hook=no_duplicate_keys,
                         parse_constant=reject_constant)


def write_json(obj, path):
    body = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
    else:
        sys.stdout.write(body)


def validate_frame(frame):
    if not isinstance(frame, dict) or frame.get("schema") != "livesim-frame-v1":
        fail("frame.schema must be livesim-frame-v1")
    for key in ("workload_fingerprint", "isa", "checkpoint_schema"):
        string(frame.get(key), key)
    integer(frame.get("threads"), "threads", 1)
    if not isinstance(frame.get("synthetic_example", False), bool):
        fail("synthetic_example must be boolean")
    length = integer(frame.get("measurement_instructions"), "measurement_instructions", 1)
    roi = mapping(frame.get("roi"), "roi")
    start = integer(roi.get("start_inst"), "roi.start_inst")
    end = integer(roi.get("end_inst"), "roi.end_inst", start + 1)
    string(roi.get("counter"), "roi.counter")
    info = mapping(frame.get("frame"), "frame")
    scope = info.get("scope")
    if scope not in ("complete_roi_partition", "checkpoint_pool"):
        fail("frame.scope must be complete_roi_partition or checkpoint_pool")
    if info.get("weight_basis") != "candidate_counts":
        fail("only frame.weight_basis=candidate_counts is supported")
    for key in ("construction", "weight_source"):
        string(info.get(key), "frame." + key)
    coverage = number(info.get("coverage_of_roi"), "frame.coverage_of_roi")
    if not 0 < coverage <= 1:
        fail("frame.coverage_of_roi must be in (0, 1]")
    contract = mapping(frame.get("state_contract"), "state_contract")
    for key in ("architectural_state", "microarchitectural_state", "compatibility"):
        string(contract.get(key), "state_contract." + key)
    candidates = frame.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        fail("candidates must be a nonempty list")
    groups, by_id, positions = defaultdict(list), {}, []
    for item in candidates:
        if not isinstance(item, dict):
            fail("each candidate must be an object")
        cid = string(item.get("checkpoint_id"), "checkpoint_id")
        if cid in by_id:
            fail(f"duplicate checkpoint_id: {cid}")
        group = string(item.get("stratum"), f"{cid}.stratum")
        sample_start = integer(item.get("start_inst"), f"{cid}.start_inst", start)
        cp_start = integer(item.get("checkpoint_start_inst"), f"{cid}.checkpoint_start_inst")
        if sample_start + length > end:
            fail(f"{cid}: measurement window extends beyond ROI")
        if cp_start > sample_start:
            fail(f"{cid}: checkpoint is after the measurement start")
        string(item.get("checkpoint_path"), f"{cid}.checkpoint_path")
        by_id[cid] = item
        groups[group].append(item)
        positions.append(sample_start)
    positions.sort()
    if any(b < a + length for a, b in zip(positions, positions[1:])):
        fail("measurement windows must be unique and non-overlapping")
    calculated_coverage = len(candidates) * length / (end - start)
    if not math.isclose(coverage, calculated_coverage, rel_tol=1e-10, abs_tol=1e-12):
        fail("coverage_of_roi disagrees with candidate instruction coverage")
    if scope == "complete_roi_partition":
        if positions[0] != start or positions[-1] + length != end or any(
                b != a + length for a, b in zip(positions, positions[1:])):
            fail("complete_roi_partition must cover the entire ROI without gaps or tail")
    declared = frame.get("strata")
    if not isinstance(declared, list):
        fail("strata must explicitly declare every stratum and its frame-count weight")
    weights = {}
    for item in declared:
        mapping(item, "stratum declaration")
        sid = string(item.get("id"), "strata.id")
        if sid in weights or sid not in groups:
            fail(f"duplicate or unknown stratum: {sid}")
        weight = number(item.get("weight"), f"{sid}.weight")
        expected = len(groups[sid]) / len(candidates)
        if weight <= 0 or not math.isclose(weight, expected, rel_tol=1e-9, abs_tol=1e-12):
            fail(f"{sid}: weight must equal its share of candidate windows ({expected})")
        weights[sid] = expected
    if set(weights) != set(groups):
        fail("strata declarations do not match candidate strata")
    return groups, by_id, weights


def make_plan(args):
    frame = load_json(args.frame)
    groups, _, weights = validate_frame(frame)
    if not 0 < args.confidence < 1:
        fail("confidence must be in (0, 1)")
    if not args.config_id.strip():
        fail("config-id must be nonempty")
    if args.per_stratum is not None:
        integer(args.per_stratum, "per-stratum", 1)
        allocation = {sid: min(args.per_stratum, len(items)) for sid, items in groups.items()}
    else:
        allocation = load_json(args.allocation)
        if not isinstance(allocation, dict) or set(allocation) != set(groups):
            fail("allocation must contain every stratum exactly once")
        for sid, count in allocation.items():
            integer(count, f"allocation[{sid}]", 1)
            if count > len(groups[sid]):
                fail(f"allocation[{sid}] exceeds the stratum population")
    rng = random.Random(args.seed)
    chosen, strata = [], []
    for sid in sorted(groups):
        items = sorted(groups[sid], key=lambda item: item["checkpoint_id"])
        rng.shuffle(items)
        count = allocation[sid]
        strata.append({"id": sid, "population": len(items), "sample_size": count,
                       "weight": weights[sid]})
        for item in items[:count]:
            selected = dict(item)
            selected["measurement_instructions"] = frame["measurement_instructions"]
            selected["warmup_instructions"] = item["start_inst"] - item["checkpoint_start_inst"]
            chosen.append(selected)
    rng.shuffle(chosen)
    for order, item in enumerate(chosen):
        item["order"] = order
        item["batch"] = order // args.batch_size
    plan = {"schema": "livesim-plan-v1", "method": "stratified-srswor-fixed-budget",
            "frame_sha256": digest(frame), "workload_fingerprint": frame["workload_fingerprint"],
            "config_id": args.config_id, "seed": args.seed, "confidence": args.confidence,
            "batch_size": args.batch_size, "inference_scope": frame["frame"]["scope"],
            "synthetic_example": frame.get("synthetic_example", False),
            "strata": strata, "samples": chosen}
    if args.bind_results:
        plan["result_binding"] = "plan_sha256"
    plan["plan_sha256"] = digest(plan)
    write_json(plan, args.out)


def validate_plan(plan, frame, groups, by_id, weights):
    if not isinstance(plan, dict) or plan.get("schema") != "livesim-plan-v1":
        fail("plan.schema must be livesim-plan-v1")
    expected_hash = digest({k: v for k, v in plan.items() if k != "plan_sha256"})
    if plan.get("plan_sha256") != expected_hash:
        fail("plan hash mismatch; use the original unmodified plan")
    if plan.get("frame_sha256") != digest(frame):
        fail("frame hash mismatch; frame or strata changed after planning")
    if plan.get("method") != "stratified-srswor-fixed-budget":
        fail("unsupported sampling method")
    string(plan.get("config_id"), "plan.config_id")
    confidence = number(plan.get("confidence"), "plan.confidence")
    if not 0 < confidence < 1:
        fail("plan.confidence must be in (0, 1)")
    integer(plan.get("batch_size"), "plan.batch_size", 1)
    allocations = {}
    if not isinstance(plan.get("strata"), list) or not isinstance(plan.get("samples"), list):
        fail("plan.strata and plan.samples must be lists")
    for item in plan["strata"]:
        mapping(item, "plan stratum")
        sid = item.get("id")
        if sid in allocations or sid not in groups:
            fail("plan has duplicate or unknown strata")
        count = integer(item.get("sample_size"), f"{sid}.sample_size", 1)
        if count > len(groups[sid]) or item.get("population") != len(groups[sid]):
            fail("plan population or sample size mismatch")
        if not math.isclose(number(item.get("weight"), f"{sid}.weight"), weights[sid]):
            fail("plan weight mismatch")
        allocations[sid] = count
    if set(allocations) != set(groups):
        fail("plan omits a stratum")
    selected, counts = {}, defaultdict(int)
    for order, sample in enumerate(plan["samples"]):
        mapping(sample, "plan sample")
        cid = string(sample.get("checkpoint_id"), "plan checkpoint_id")
        if cid not in by_id or cid in selected:
            fail("plan contains duplicate or unknown checkpoints")
        original = by_id[cid]
        for key in ("stratum", "start_inst", "checkpoint_start_inst", "checkpoint_path"):
            if sample.get(key) != original[key]:
                fail(f"plan checkpoint metadata mismatch: {cid}.{key}")
        if sample.get("measurement_instructions") != frame["measurement_instructions"]:
            fail("plan measurement length mismatch")
        if sample.get("warmup_instructions") != original["start_inst"] - original["checkpoint_start_inst"]:
            fail("plan warmup length mismatch")
        if sample.get("order") != order or sample.get("batch") != order // plan["batch_size"]:
            fail("plan execution order or batch mismatch")
        selected[cid] = sample
        counts[original["stratum"]] += 1
    if dict(counts) != allocations:
        fail("plan samples do not match the fixed allocation")
    return selected, allocations


def csv_integer(text, label, minimum=0):
    try:
        value = int(text)
    except (ValueError, TypeError):
        fail(f"{label} must be an integer")
    return integer(value, label, minimum)


def read_measurements(frame, plan, selected, path):
    required = {"checkpoint_id", "stratum", "config_id", "workload_fingerprint", "start_inst", "instructions",
                "cycles", "warmup_excluded", "status"}
    binding = plan.get("result_binding")
    if binding not in (None, "plan_sha256"):
        fail("unknown plan result binding")
    if binding:
        required.add("plan_sha256")
    results, failed, values = {}, [], {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            fail("results CSV has missing or duplicate column names")
        if not required.issubset(reader.fieldnames):
            fail("results CSV missing columns: " + ", ".join(sorted(required - set(reader.fieldnames))))
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                fail("malformed CSV row")
            cid = row["checkpoint_id"]
            if cid not in selected:
                fail(f"result was not in the fixed sample plan: {cid}")
            if cid in results:
                fail(f"duplicate result: {cid}")
            sample = selected[cid]
            if row["stratum"] != sample["stratum"] or row["config_id"] != plan["config_id"]:
                fail(f"stratum or configuration mismatch: {cid}")
            if row["workload_fingerprint"] != frame["workload_fingerprint"]:
                fail(f"workload fingerprint mismatch: {cid}")
            if binding and row["plan_sha256"] != plan["plan_sha256"]:
                fail(f"measurement plan hash mismatch: {cid}")
            if not binding and row.get("plan_sha256") and row["plan_sha256"] != plan["plan_sha256"]:
                fail(f"measurement carries a hash for a different plan: {cid}")
            start = csv_integer(row["start_inst"], f"{cid}.start_inst")
            if start != sample["start_inst"]:
                fail(f"measurement start mismatch: {cid}")
            if row["status"] not in ("ok", "failed", "incompatible"):
                fail(f"unknown status for {cid}; use ok, failed, or incompatible")
            results[cid] = row
            if row["status"] != "ok":
                failed.append({"checkpoint_id": cid, "status": row["status"]})
                continue
            if row["warmup_excluded"].lower() not in ("true", "1"):
                fail(f"warmup must be excluded from measurement counters: {cid}")
            instructions = csv_integer(row["instructions"], f"{cid}.instructions", 1)
            cycles = csv_integer(row["cycles"], f"{cid}.cycles", 1)
            if instructions != frame["measurement_instructions"]:
                fail(f"measurement instructions disagree with equal-length window: {cid}")
            values[cid] = cycles / instructions
    return results, failed, values


def summarize_values(groups, weights, values, confidence):
    strata, terms, warnings = [], [], []
    means = []
    all_census = True
    for sid in sorted(groups):
        observations = values[sid]
        n, population, weight = len(observations), len(groups[sid]), weights[sid]
        mean = statistics.mean(observations)
        means.append(weight * mean)
        sample_var = statistics.variance(observations) if n >= 2 else None
        census = n == population
        term = 0.0 if census else (
            weight ** 2 * (1 - n / population) * sample_var / n if n >= 2 else None)
        all_census = all_census and census
        strata.append({"id": sid, "population": population, "sample_size": n, "weight": weight,
                       "mean_cpi": mean, "sample_variance": sample_var,
                       "variance_contribution": term, "census": census})
        if not census:
            if n < 2:
                warnings.append(f"{sid}: fewer than two observations")
            elif sample_var == 0:
                warnings.append(f"{sid}: zero observed variance does not prove zero population variance")
            elif n < 30:
                warnings.append(f"{sid}: fewer than 30 observations for the normal approximation")
        if term is not None:
            terms.append(term)
    estimate = math.fsum(means)
    if all_census:
        status = "exact_candidate_frame_census"
        interval = {"lower_cpi": estimate, "upper_cpi": estimate, "sampling_standard_error": 0.0,
                    "confidence": None, "relative_half_width": 0.0 if estimate else None}
    elif warnings:
        status, interval = "not_available", None
    else:
        status = "nominal_fixed_budget_normal_approximation"
        se = math.sqrt(math.fsum(terms))
        half = statistics.NormalDist().inv_cdf((1 + confidence) / 2) * se
        interval = {"confidence": confidence, "lower_cpi": estimate - half, "upper_cpi": estimate + half,
                    "sampling_standard_error": se, "relative_half_width": half / abs(estimate) if estimate else None}
        warnings.append("Normal approximation is not a finite-sample guarantee; skew and rare phases can invalidate it.")
    return estimate, strata, status, interval, warnings


def summarize_run(frame, plan, frame_parts, path):
    groups, by_id, weights = frame_parts
    selected, _ = validate_plan(plan, frame, groups, by_id, weights)
    results, failed, values = read_measurements(frame, plan, selected, path)
    missing = [cid for cid in selected if cid not in results]
    complete = not missing and not failed
    batches = defaultdict(list)
    for cid, item in selected.items():
        batches[item["batch"]].append(cid)
    complete_batches = [batch for batch, ids in batches.items()
                        if all(cid in results and results[cid]["status"] == "ok" for cid in ids)]
    output = {"schema": "livesim-report-v1", "status": "complete" if complete else "incomplete",
              "synthetic_example": frame.get("synthetic_example", False),
              "frame_sha256": digest(frame), "plan_sha256": plan["plan_sha256"],
              "config_id": plan["config_id"], "inference_scope": frame["frame"]["scope"],
              "candidate_coverage_of_roi": frame["frame"]["coverage_of_roi"],
              "measurement_binding": plan.get("result_binding", "legacy_fields"),
              "planned_samples": len(selected), "successful_samples": len(values),
              "missing": missing, "failed": failed, "complete_batches": sorted(complete_batches),
              "estimate_cpi": None, "estimate_ipc": None, "interval": None,
              "interval_status": "incomplete_fixed_budget", "strata": [],
              "warnings": ["Sampling intervals do not include simulator/model or warmup bias.",
                           "Do not repeatedly inspect this interval and stop on its width."]}
    if frame["frame"]["scope"] == "checkpoint_pool":
        output["warnings"].append("This estimates the candidate pool only, not the full workload or ROI.")
    if not complete:
        output["warnings"].append("No aggregate estimate: missing or failed planned results can cause completion-time bias.")
        return output, selected, values
    grouped = defaultdict(list)
    for cid, cpi in values.items():
        grouped[selected[cid]["stratum"]].append(cpi)
    estimate, strata, status, interval, warnings = summarize_values(groups, weights, grouped, plan["confidence"])
    output.update(estimate_cpi=estimate, estimate_ipc=1 / estimate, strata=strata,
                  interval_status=status, interval=interval)
    output["warnings"].extend(warnings)
    return output, selected, values


def report(args):
    frame, plan = load_json(args.frame), load_json(args.plan)
    summary, _, _ = summarize_run(frame, plan, validate_frame(frame), args.results)
    write_json(summary, args.out)


def compare(args):
    frame = load_json(args.frame)
    parts = validate_frame(frame)
    a, b = load_json(args.baseline_plan), load_json(args.candidate_plan)
    if any(p.get("result_binding") != "plan_sha256" for p in (a, b)):
        fail("paired comparison requires both plans to use --bind-results")
    if a["config_id"] == b["config_id"] or a["confidence"] != b["confidence"]:
        fail("use distinct configurations and the same confidence level")
    ar, selected, av = summarize_run(frame, a, parts, args.baseline_results)
    br, other, bv = summarize_run(frame, b, parts, args.candidate_results)
    if selected.keys() != other.keys():
        fail("the two plans selected different checkpoint IDs")
    complete = ar["status"] == br["status"] == "complete"
    result = {"schema": "livesim-comparison-v1", "status": "complete" if complete else "incomplete",
              "frame_sha256": a["frame_sha256"], "synthetic_example": frame.get("synthetic_example", False),
              "inference_scope": ar["inference_scope"], "candidate_coverage_of_roi": ar["candidate_coverage_of_roi"],
              "planned_pairs": len(selected), "successful_pairs": len(av.keys() & bv.keys()),
              "baseline": {k: ar[k] for k in ("config_id", "plan_sha256", "missing", "failed")},
              "candidate": {k: br[k] for k in ("config_id", "plan_sha256", "missing", "failed")},
              "baseline_cpi": None, "candidate_cpi": None, "cycle_reduction_pct": None,
              "delta_cpi_candidate_minus_baseline": None, "delta_cpi_interval": None,
              "delta_cpi_interval_status": "incomplete_fixed_budget", "strata": [],
              "warnings": ["The CPI-difference interval describes sampling only. Check warmup and model error separately."]}
    if ar["inference_scope"] == "checkpoint_pool":
        result["warnings"].append("The paired estimate applies only to the checkpoint pool.")
    if complete:
        differences = defaultdict(list)
        for cid, sample in selected.items():
            differences[sample["stratum"]].append(bv[cid] - av[cid])
        groups, _, weights = parts
        delta, strata, status, interval, warnings = summarize_values(groups, weights, differences, a["confidence"])
        for item in strata:
            item["mean_delta_cpi"] = item.pop("mean_cpi")
        result.update(baseline_cpi=ar["estimate_cpi"], candidate_cpi=br["estimate_cpi"],
                      cycle_reduction_pct=100 * (1 - br["estimate_cpi"] / ar["estimate_cpi"]),
                      delta_cpi_candidate_minus_baseline=delta, delta_cpi_interval_status=status,
                      delta_cpi_interval=interval, strata=strata)
        result["warnings"].extend(warnings)
    else:
        result["warnings"].append("The fixed budget includes missing or unsuccessful pairs.")
    write_json(result, args.out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="select a fixed sample without replacement within every stratum")
    plan.add_argument("--frame", required=True)
    budget = plan.add_mutually_exclusive_group(required=True)
    budget.add_argument("--per-stratum", type=int)
    budget.add_argument("--allocation", help="JSON mapping stratum IDs to fixed sample counts")
    plan.add_argument("--seed", type=int, required=True)
    plan.add_argument("--config-id", required=True)
    plan.add_argument("--bind-results", action="store_true", help="require the launch plan hash in each result")
    plan.add_argument("--confidence", type=float, default=0.95)
    plan.add_argument("--batch-size", type=int, default=8)
    plan.add_argument("--out")
    plan.set_defaults(func=make_plan)
    summary = sub.add_parser("report", help="summarize the completed, fixed sample plan")
    for name in ("frame", "plan", "results"):
        summary.add_argument("--" + name, required=True)
    summary.add_argument("--out")
    summary.set_defaults(func=report)
    paired = sub.add_parser("compare", help="compare the same fixed sample under two configurations")
    for name in ("frame", "baseline-plan", "candidate-plan", "baseline-results", "candidate-results"):
        paired.add_argument("--" + name, required=True)
    paired.add_argument("--out")
    paired.set_defaults(func=compare)
    args = parser.parse_args()
    if args.command == "plan":
        integer(args.batch_size, "batch-size", 1)
    args.func(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, csv.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
