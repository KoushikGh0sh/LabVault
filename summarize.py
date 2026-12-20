"""Validate every saved/restored pair and summarize the complete benchmark."""
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys
from bench import options
import shlex

DATA = Path(__file__).resolve().parent / "results/week4"
CASES = {"overwrite": (5, 10), "mixed": (5, 2), "edges": (2, 5),
         "large": (3, 2), "small": (3, 2)}
METRICS = ("elapsed_ms user_us sys_us peak_kib read_bytes written_bytes scanner_wait_ns "
           "worker_wait_ns queue_peak hash_waits new_objects reused_objects new_payload_bytes "
           "reused_bytes new_header_bytes manifest_bytes sampled compressed skipped sample_cpu_ns "
           "input_bytes logical_before logical_after allocated_before allocated_after runs_bytes "
           "runs_allocated reuse_pct").split()


def summarize(folder):
    trials = json.loads((folder / "host.json").read_text())["trials"]
    rows, invalid, failures = [], [], []
    for case, (configs, steps) in CASES.items():
        with (folder / (case + ".csv")).open() as f:
            raw = list(csv.DictReader(f))
        names = sorted({r["config"] for r in raw})
        if len(names) != configs:
            invalid.append(f"{case}: expected {configs} configurations")
        groups = defaultdict(list)
        seen, bad, expected = set(), set(), {}
        for r in raw:
            key = r["config"], int(r["trial"]), int(r["step"]), r["operation"]
            if key in seen or r["case"] != case or not 1 <= key[1] <= trials or not 1 <= key[2] <= steps:
                invalid.append(f"bad row {case} {key}")
            seen.add(key)
            if (r["status"] != "ok" or not r["expected_sha256"] or
                    (key[3] == "restore" and r["restored_sha256"] != r["expected_sha256"])):
                failures.append((case, key, r["error"]))
                bad.add(key[:2])
                continue
            cmd = ["labvault", "save", "src", "store", f"v{key[2]}", *options(key[0])] if key[3] == "save" else [
                "labvault", "restore", "store", str(key[2]), "out"]
            if key[3] not in ("save", "restore") or r["command"] != shlex.join(cmd):
                invalid.append(f"unexpected command {case} {key}")
            for field in ("elapsed_ms", "user_us", "sys_us", "peak_kib", "read_bytes", "written_bytes"):
                if not r[field] or not math.isfinite(float(r[field])) or float(r[field]) < 0:
                    invalid.append(f"invalid {field} {case} {key}")
            if key[3] == "save":
                growth = int(r["logical_after"]) - int(r["logical_before"])
                if growth != sum(int(r[col]) for col in ["new_payload_bytes", "new_header_bytes", "manifest_bytes"]):
                    invalid.append(f"unexplained store growth {case} {key}")
            elif int(r["written_bytes"]) != int(r["input_bytes"]):
                invalid.append(f"restore output length differs {case} {key}")
            if expected.setdefault(key[2], r["expected_sha256"]) != r["expected_sha256"]:
                invalid.append(f"input changed {case} {key}")
            if r["reused_bytes"] and int(r["input_bytes"]):
                r["reuse_pct"] = 100 * int(r["reused_bytes"]) / int(r["input_bytes"])
            groups[key[0], key[2], key[3]].append(r)
        for name in names:
            for v in range(1, steps + 1):
                for op in ["save", "restore"]:
                    group = [r for r in groups[name, v, op] if (name, int(r["trial"])) not in bad]
                    n = len(group)
                    if n != trials:
                        invalid.append(f"{case}/{name}/{op}/{v}: {n} valid trials, expected {trials}")
                    record = dict(case=case, config=name, step=v, operation=op, verified=n,
                                  failed_or_missing=trials-n)
                    for metric in METRICS:
                        vals = [float(r[metric]) for r in group if r.get(metric) not in (None, "")]
                        for fn in (median, min, max):
                            record[metric + "_" + fn.__name__] = round(fn(vals), 6) if vals else ""
                    rows.append(record)
    index = {(r["case"], r["config"], r["step"], r["operation"]): r for r in rows}
    for r in rows:
        r["full_storage_saved_pct"] = r["baseline_speedup"] = ""
        case = r["case"]
        base = "full" if case == "overwrite" else r["config"][:-1] + "1" if case in ("small", "large") else None
        if base:
            other = index.get((case, base, r["step"], r["operation"]))
            if other and other["verified"] and r["elapsed_ms_median"]:
                r["baseline_speedup"] = round(other["elapsed_ms_median"] / r["elapsed_ms_median"], 6)
                if case == "overwrite" and other["allocated_after_median"]:
                    r["full_storage_saved_pct"] = round(100 * (1 - r["allocated_after_median"] /
                                                               other["allocated_after_median"]), 6)
    if not rows:
        raise ValueError("No benchmark operations found")
    with (folder / "summary.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    if failures or invalid:
        raise ValueError(f"Review raw results before reporting: {failures} {invalid}")
    count = sum(r["verified"] for r in rows if r["operation"] == "restore")
    print(f"{count} saved versions, {count} verified restores, 0 failures.")
    return rows


if __name__ == "__main__":
    summarize(Path(sys.argv[1]) if len(sys.argv) > 1 else DATA)
