"""Controlled one-PC LabVault trials. Run from Ubuntu using make benchmark."""
import argparse
import csv
from hashlib import sha256, shake_256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
from statistics import median
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
M = 1 << 20
COLUMNS = ("case config trial step operation status elapsed_ms user_us sys_us peak_kib "
           "read_bytes written_bytes scanner_wait_ns worker_wait_ns queue_peak hash_waits "
           "new_objects reused_objects new_payload_bytes reused_bytes new_header_bytes "
           "manifest_bytes sampled compressed skipped sample_cpu_ns input_bytes "
           "logical_before logical_after allocated_before allocated_after runs_bytes "
           "runs_allocated expected_sha256 restored_sha256 command error").split()


def generate(root, case):
    root.mkdir()
    if case == "small":
        for i in range(2000):
            (root / f"{i:04}.c").write_bytes(f"int value_{i} = {i};\n".encode() + b"// note\n" * 125)
    elif case == "mixed":
        (root / "main.c").write_bytes(b"".join(
            f"int f{i}(int x) {{ return x + {i}; }}\n".encode() for i in range(50000)))
        (root / "notes.txt").write_bytes((b"repeat this lab note\n" * 100000)[:2*M])
        random = shake_256(b"zip-input").digest(2*M)
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(zipfile.ZipInfo("archive.dat"), random, compress_type=zipfile.ZIP_DEFLATED)
        (root / "input.zip").write_bytes(buf.getvalue())
        (root / "noise.bin").write_bytes(shake_256(b"lab-noise").digest(2*M))
    else:
        count, size = (16, 8*M) if case == "large" else (8, 4*M)
        for i in range(count):
            (root / f"{i}.bin").write_bytes(shake_256(f"lab-{i}".encode()).digest(size))


def edit(src, case, step):
    path = src / "0.bin"
    if case == "mixed":
        path = src / "main.c"
    if case == "small":
        (src / "0000.c").write_text("int edited = 42;\n")
    elif case == "edges" and step == 2:
        return
    elif case == "edges" and step == 3:
        (src / "7.bin").rename(src / "renamed.bin")
    elif case == "edges" and step == 5:
        path.write_bytes(b"Z" + path.read_bytes())
    else:
        with path.open("r+b") as f:
            f.seek(M - 2048 if case == "edges" else M)
            f.write(bytes([88 + step]) * 4096)


def fingerprint(root):
    paths = {}
    total = 0
    for p in sorted(root.rglob("*")):
        name = str(p.relative_to(root))
        if p.is_dir():
            paths[name] = None
        else:
            data = p.read_bytes()
            paths[name] = sha256(data).hexdigest()
            total += len(data)
    return sha256(json.dumps(paths, sort_keys=True).encode()).hexdigest(), total


def usage(store):
    sizes = [0, 0, 0, 0]
    if store.exists():
        for p in [store, *store.rglob("*")]:
            st = p.stat()
            n = 2 if "runs" in p.relative_to(store).parts else 0
            if p.is_file():
                sizes[n] += st.st_size
            sizes[n+1] += st.st_blocks * 512
    return sizes


def options(config):
    if config in ("full", "whole"):
        return ["--mode", config]
    kib, policy, workers = config.split("-")
    opts = ["--block-size", kib, "--workers", workers, "--queue", "8"]
    if policy.startswith("s"):
        return opts + ["--codec", "selective", "--threshold", policy[1:]]
    return opts + ["--codec", policy]


def attempt(writer, folder, case, config, trial):
    src, store = folder / "src", folder / "store"
    generate(src, case)
    refs = {}
    steps = {"overwrite": 10, "edges": 5}.get(case, 2)
    for operation in ("save", "restore"):
        for step in range(1, steps + 1):
            row = dict(case=case, config=config, trial=trial, step=step, operation=operation, status="failed")
            try:
                if operation == "save":
                    if step > 1:
                        edit(src, case, step)
                    refs[step] = fingerprint(src)
                    args = ["save", "src", "store", f"v{step}", *options(config)]
                else:
                    args = ["restore", "store", str(step), "out"]
                row["expected_sha256"], row["input_bytes"] = refs[step]
                row["command"] = shlex.join(["labvault", *args])
                row["logical_before"], row["allocated_before"], _, _ = usage(store)
                res = subprocess.run([folder / "labvault", *args], cwd=folder,
                                     env=dict(os.environ, LABVAULT_METRICS="1"),
                                     capture_output=True, text=True, timeout=300)
                fields = dict(re.findall(r"(\w+)=([\d.]+)", res.stdout + "\n" + res.stderr))
                row.update({k: v for k, v in fields.items() if k in COLUMNS and k != "step"})
                if res.returncode or "elapsed_ms" not in row:
                    raise ValueError(res.stderr[:500])
                row["logical_after"], row["allocated_after"], row["runs_bytes"], row["runs_allocated"] = usage(store)
                if operation == "save":
                    row["new_header_bytes"] = int(row["new_objects"]) * 24
                    row["manifest_bytes"] = (store / "versions" / str(step) / "manifest").stat().st_size
                    if row["logical_after"] - row["logical_before"] != (
                        int(row["new_payload_bytes"]) + row["new_header_bytes"] + row["manifest_bytes"]
                    ):
                        raise ValueError("logical size mismatch")
                    if case == "edges" and step in (2, 3) and int(row["new_objects"]):
                        raise ValueError("unchanged or renamed file added objects")
                else:
                    row["restored_sha256"], size = fingerprint(folder / "out")
                    if (row["restored_sha256"], size) != refs[step]:
                        raise ValueError("independent verification failed")
                    shutil.rmtree(folder / "out")
                row["status"] = "ok"
            except Exception as exc:
                row["error"] = str(exc)
            writer.writerow(row)
            if row["status"] != "ok":
                print("FAIL", row, flush=True)
                return False
    return True


def run_group(opts, case, configs):
    out = opts.output / (case + ".csv")
    with out.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for trial in range(1, opts.trials + 1):
            order = configs if trial % 2 else configs[::-1]
            for cfg in order:
                with tempfile.TemporaryDirectory(dir=opts.temp) as tmp:
                    folder = Path(tmp)
                    shutil.copyfile(ROOT / "labvault", folder / "labvault")
                    (folder / "labvault").chmod(0o700)
                    ok = attempt(writer, folder, case, cfg, trial)
                    f.flush()
                    print(case, trial, cfg, "PASS" if ok else "FAIL", flush=True)
    with out.open() as f:
        rows = list(csv.DictReader(f))
    if any(r["status"] != "ok" for r in rows):
        raise RuntimeError(f"failed trials in {out}")
    return rows


def med(rows, config, step, key):
    return median(float(r[key]) for r in rows if r["config"] == config and
                  r["operation"] == "save" and int(r["step"]) == step)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--trials", type=int, default=5)
    p.add_argument("--temp", type=Path, default=Path("/var/tmp"))
    p.add_argument("--output", type=Path, default=ROOT / "results" / "local")
    p.add_argument("--resume", action="store_true", help="reuse completed workload files")
    opts = p.parse_args()
    opts.output.mkdir(exist_ok=True, parents=True)
    if opts.trials < 1:
        p.error("positive trial count required")
    def group(case, configs, steps):
        path = opts.output / (case + ".csv")
        if opts.resume and path.exists():
            with path.open() as f:
                rows = list(csv.DictReader(f))
            if len(rows) == opts.trials * len(configs) * 2 * steps and all(
                    r["status"] == "ok" and r["config"] in configs for r in rows):
                return rows
        return run_group(opts, case, configs)
    env = dict(kernel=platform.release(), cpu=next(s.split(":")[1].strip() for s in
               Path("/proc/cpuinfo").read_text().splitlines() if s.startswith("model name")),
               threads=os.cpu_count(), python=platform.python_version(), trials=opts.trials,
               fs=subprocess.check_output(["findmnt","-n","-o","FSTYPE","-T",opts.temp],text=True).strip(),
               temp=str(opts.temp), compiler=subprocess.check_output(["gcc","--version"],text=True).splitlines()[0])
    (opts.output / "host.json").write_text(json.dumps(env, indent=2))
    blocks = [f"{k}-raw-1" for k in (16, 64, 256)]
    base = group("overwrite", ["full", "whole", *blocks], 10)
    k = min(blocks, key=lambda c: med(base, c, 10, "allocated_after")).split("-")[0]
    policies = [f"{k}-{pol}-1" for pol in ("raw", "always", "s0", "s5", "s10")]
    mixed = group("mixed", policies, 2)
    smallest = min(med(mixed, c, 2, "allocated_after") for c in policies)
    eligible = [c for c in policies if med(mixed, c, 2, "allocated_after") <= smallest*1.01]
    best = min(eligible, key=lambda c: med(mixed, c, 1, "elapsed_ms"))
    pool = [best[:-1]+str(i) for i in (1, 2, 4)]
    group("edges", ["whole", "64-raw-1"], 5)
    large = group("large", pool, 2)
    small = group("small", pool, 2)
    def score(c):
        return max(med(rows, c, 1, "elapsed_ms") / min(med(rows, j, 1, "elapsed_ms")
                   for j in pool) for rows in (large, small))
    candidates = [c for c in pool if score(c) <= 1.05]
    chosen = min(candidates, key=lambda c: (max(med(d, c, 1, "peak_kib")
                 for d in (large, small)), c)) if candidates else min(pool, key=score)
    (opts.output / "selected.txt").write_text(chosen + "\n")
    print("Chosen:", chosen)


if __name__ == "__main__":
    main()
