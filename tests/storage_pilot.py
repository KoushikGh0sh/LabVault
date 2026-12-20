"""Run the proposal's two independent edits through the compiled C CLI."""

import csv
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "labvault"
MIB = 1024 * 1024
MODES = [
    ("full", ["--mode", "full"], 32 * MIB),
    ("whole", ["--mode", "whole"], 4 * MIB),
    *[(f"{k}KiB", ["--block-size", str(k), "--codec", "raw", "--workers", "1"], k * 1024)
      for k in [16, 64, 256]],
]


def run(*args):
    result = subprocess.run([CLI, *args], check=True, stdout=subprocess.PIPE,
                            text=True, timeout=180)
    return result.stdout


def allocated(store):
    return sum(p.stat().st_blocks * 512 for p in [store, *store.rglob("*")]
               if "runs" not in p.relative_to(store).parts)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def trial(original, edit, changed, mode, options, expected):
    with tempfile.TemporaryDirectory(dir=os.environ.get("LABVAULT_PILOT_TMP", "/var/tmp")) as tmp:
        src, store = Path(tmp) / "src", Path(tmp) / "store"
        src.mkdir()
        for name, data in original.items():
            (src / name).write_bytes(data)
        run("save", src, store, "initial", *options)
        objdir = store / "objects"
        prior = set(objdir.iterdir()) if objdir.exists() else set()
        before = allocated(store)
        (src / "0.bin").write_bytes(changed)
        saved = run("save", src, store, edit, *options)
        stats = {k: int(v) for k, v in (field.split("=") for field in saved.splitlines()[-1].split())}
        after = allocated(store)
        v2 = store / "versions" / "2"
        if mode == "full":
            payload = (v2 / "data").stat().st_size
            headers = 0
        else:
            added = set(objdir.iterdir()) - prior
            check(len(added) == stats["new_objects"], "object count mismatch")
            headers = 24 * len(added)
            payload = sum(p.stat().st_size for p in added) - headers
        check(stats["new_payload_bytes"] == payload == expected, f"unexpected payload: {saved}")
        check(payload + stats["reused_bytes"] == 28 * MIB + len(changed), "byte totals differ")
        for version, files in [("1", original), ("2", {**original, "0.bin": changed})]:
            out = Path(tmp) / version
            run("restore", store, version, out)
            check({p.name for p in out.iterdir()} == set(files), "restored paths differ")
            for name, data in files.items():
                check((out / name).read_bytes() == data, f"wrong bytes in v{version}/{name}")
        return dict(edit=edit, mode=mode, **stats, new_header_bytes=headers,
                    new_manifest_bytes=(v2 / "manifest").stat().st_size,
                    allocated_v1_bytes=before, allocated_v1_v2_bytes=after,
                    verified_versions=2)


def main():
    original = {f"{i}.bin": hashlib.shake_256(f"lab-{i}".encode()).digest(4 * MIB)
                for i in range(8)}
    data = original["0.bin"]
    overwrite = data[:MIB] + b"Z" * 4096 + data[MIB + 4096:]
    rows = []
    for edit, changed in [("overwrite", overwrite), ("insert", b"Z" + data)]:
        for mode, options, expected in MODES:
            if edit == "insert":
                expected = (32 if mode == "full" else 4) * MIB + 1
            row = trial(original, edit, changed, mode, options, expected)
            rows.append(row)
            print(f"{edit:10} {mode:8} {row['new_payload_bytes']:>10,} new bytes  V1/V2 PASS",
                  flush=True)
    output = ROOT / "results" / "week2-pilot.csv"
    output.parent.mkdir(exist_ok=True)
    with output.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {output}")


if __name__ == "__main__":
    main()
