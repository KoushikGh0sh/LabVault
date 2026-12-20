"""Exercise the compiled CLI only. All source and store data is disposable."""

import fcntl
import hashlib
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import tempfile
import unittest
import zlib

CLI = Path(os.environ.get("LABVAULT_BIN", Path(__file__).resolve().parents[1] / "labvault")).resolve()
TEST_CLI = Path(os.environ.get("LABVAULT_TEST_BIN", CLI.with_name("labvault-test"))).resolve()


def tree(root):
    """An independent byte-for-byte record, including empty directories."""
    return {str(p.relative_to(root)): None if p.is_dir() else p.read_bytes()
            for p in root.rglob("*")}


class LabVault(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "lab source"
        self.src.mkdir()
        self.store = self.base / "backup"
        self.versions = self.store / "versions"

    def cli(self, *args, success=True, **kwargs):
        result = subprocess.run([CLI, *map(str, args)], cwd=self.base,
                                capture_output=True, text=True, timeout=15, **kwargs)
        self.assertEqual(result.returncode == 0, success,
                         (args, result.returncode, result.stdout, result.stderr))
        if not success:
            self.assertGreater(result.returncode, 0, result.stderr)
        return result

    def save(self, label="first"):
        return self.cli("save", self.src.name, self.store.name, label, "--mode", "full")

    def snapshot(self, label, *options):
        result = self.cli("save", self.src, self.store, label, *options)
        return {k: int(v) for k, v in
                (pair.split("=") for pair in result.stdout.splitlines()[-1].split())}

    def test_forced_hash_race_and_owner_failure(self):
        self.snapshot("empty")
        block = b"race" * 16384
        for name in ["one", "two"]:
            (self.src / name).write_bytes(block)
        for outcome in ["fail", "success"]:
            result = subprocess.run(
                [TEST_CLI, "save", self.src, self.store, outcome, "--queue", "1", "--workers", "2"],
                env=dict(os.environ, LABVAULT_TEST_RACE=outcome),
                capture_output=True, text=True, timeout=10)
            output = result.stdout + result.stderr
            self.assertIn("workers_joined=2", output)
            self.assertIn("hash_waits=1", output)
            if outcome == "fail":
                self.assertEqual(result.returncode, 1, output)
                self.assertFalse((self.versions / "2").exists())
                self.assertFalse(list((self.store / "objects").iterdir()))
                self.cli("restore", self.store, 1, "old")
                self.assertEqual(tree(self.base / "old"), {})
            else:
                self.assertEqual(result.returncode, 0, output)
                self.assertIn("new_objects=1 reused_objects=1", output)
                self.assertEqual(len(list((self.store / "objects").iterdir())), 1)
                self.cli("restore", self.store, 2, "out")
                self.assertEqual(tree(self.base / "out"), tree(self.src))

    def test_queue_stress_one_slot(self):
        args = ["--workers", "4", "--queue", "1"]
        self.snapshot("empty", *args)
        self.cli("restore", self.store, 1, "nothing")
        self.assertEqual(tree(self.base / "nothing"), {})
        for i in range(2000):
            folder = self.src / f"{i % 20:02}"
            folder.mkdir(exist_ok=True)
            (folder / f"f{i}").write_bytes(bytes([i % 251]) * (i % 7 + 1))
        for version in [2, 3]:
            result = self.cli("save", self.src, self.store, "many", *args)
            self.assertIn("workers_joined=4 files=2000 queue_peak=1", result.stdout)
            self.cli("restore", self.store, version, f"v{version}")
            self.assertEqual(tree(self.src), tree(self.base / f"v{version}"))

    def test_codec_policies_and_reuse(self):
        random = hashlib.shake_256(b"noise").digest(65536)
        text = b"A" * 65536
        files = {"text": text, "random": random, "tiny": b"abc",
                 "short": b"abc" * 4000, "misleading": random[:4096] + text[4096:]}
        for name, data in files.items():
            (self.src / name).write_bytes(data)
        for policy in ["selective", "raw", "always"]:
            store = self.base / policy
            result = self.cli("save", self.src, store, policy, "--codec", policy)
            if policy == "selective":
                self.assertIn("compressed=2 sampled=3 skipped=2", result.stdout)
            for name, data in files.items():
                path = store / "objects" / hashlib.sha256(data).hexdigest()
                raw = path.read_bytes()
                encoded = policy == "always" or (policy == "selective" and name in ("text", "short"))
                self.assertEqual(raw[5], int(encoded))
                self.assertEqual(int.from_bytes(raw[8:16], "big"), len(data))
                self.assertEqual(int.from_bytes(raw[16:24], "big"), len(raw)-24)
                self.assertEqual(raw[24:], zlib.compress(data, 1) if encoded else data)
            result = self.cli("save", self.src, store, "reuse", "--codec", "raw")
            self.assertIn("new_objects=0 reused_objects=5", result.stdout)
            self.cli("save", self.src, store, "whole", "--mode", "whole")
            for version in [1, 2, 3]:
                dest = self.base / f"{policy}-{version}"
                self.cli("restore", store, version, dest)
                self.assertEqual(tree(dest), files)

    def test_compression_threshold_and_corrupt_stream(self):
        data = b"a" * 12
        (self.src / "tiny").write_bytes(data)
        # 11 compressed bytes versus 12 raw. With a 24-byte header the saving is < 5%.
        self.assertEqual(len(zlib.compress(data, 1)), 11)
        for threshold, expected in [(0, 1), (5, 0), (10, 0)]:
            store = self.base / str(threshold)
            self.cli("save", self.src, store, "tiny", "--threshold", threshold)
            raw = next((store / "objects").iterdir()).read_bytes()
            self.assertEqual(raw[5], expected)
        self.snapshot("compressed", "--codec", "always")
        obj = next((self.store / "objects").iterdir())
        raw = obj.read_bytes()
        obj.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        self.cli("restore", self.store, 1, "bad", success=False)
        self.assertFalse((self.base / "bad").exists())
        self.cli("save", self.src, self.store, "bad", success=False)
        self.assertFalse((self.versions / "2").exists())

    def test_queue_write_error_drains_and_joins(self):
        self.snapshot("before")
        for i in range(100):
            (self.src / str(i)).write_bytes(b"same" * 10000)

        def limit():
            resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)

        result = self.cli("save", self.src, self.store, "failure", "--workers", "4",
                          "--queue", "1", "--codec", "raw", preexec_fn=limit, success=False)
        self.assertIn("workers_joined=4", result.stderr)
        self.assertFalse((self.versions / "2").exists())
        self.assertFalse(list((self.store / "objects").iterdir()))
        self.cli("restore", self.store, 1, "previous")

    def test_demo_wait_states(self):
        for i in range(25):
            (self.src / str(i)).write_bytes(str(i).encode())
        with subprocess.Popen([CLI, "save", self.src, self.store, "demo", "--demo",
                               "--queue", "2", "--workers", "2"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as p:
            try:
                log = []
                for state, command in [("queue=2/2 scanner=waiting-full w1=paused w2=paused", "s"),
                                       ("queue=0/2 scanner=paused w1=waiting-empty w2=waiting-empty", "r")]:
                    for _ in range(40):
                        self.assertTrue(select.select([p.stderr], [], [], 3)[0])
                        line = p.stderr.readline()
                        self.assertTrue(line, "".join(log))
                        log.append(line)
                        if state in line:
                            break
                    else:
                        self.fail(f"missing {state} in {''.join(log)}")
                    p.stdin.write(command + "\n")
                    p.stdin.flush()
                stdout, stderr = p.communicate(timeout=5)
                self.assertEqual(p.returncode, 0, stderr)
                self.assertIn("files=25", stdout)
            finally:
                if p.poll() is None:
                    p.kill()
        self.cli("restore", self.store, 1, "demo-out")
        self.assertEqual(tree(self.base / "demo-out"), tree(self.src))

    def test_parallel_option_validation(self):
        for args in [("--workers", 0), ("--queue", 0), ("--workers", 65),
                     ("--threshold", 101), ("--codec", "bad"),
                     ("--codec", "always", "--threshold", 0), ("--mode", "full", "--live")]:
            self.cli("save", self.src, self.store, "bad", *args, success=False)
        self.assertFalse(self.store.exists())

    def test_metrics_log_includes_failures_and_excludes_its_own_io(self):
        (self.src / "file").write_bytes(b"hello")
        save = self.cli("save", self.src, self.store, "one", "--codec", "raw",
                        env=dict(os.environ, LABVAULT_METRICS="1"))
        self.assertIn("metrics time=", save.stderr)
        self.cli("restore", self.store, 1, "out")
        self.cli("restore", self.store, 1, "out", success=False)
        log = (self.store / "runs/activity.log").read_text().splitlines()
        events = [dict(x.split("=") for x in row.split()) for row in log]
        self.assertEqual([e["status"] for e in events], ["ok", "ok", "failed"])
        manifest = (self.versions / "1/manifest").stat().st_size
        self.assertEqual(int(events[0]["written_bytes"]), manifest + 24 + 5)
        self.assertEqual(int(events[1]["read_bytes"]), manifest + 24 + 5)
        self.assertEqual(int(events[1]["written_bytes"]), 5)
        self.assertGreater(int(events[0]["peak_kib"]), 0)
        self.assertGreater(float(events[0]["elapsed_ms"]), 0)
        self.assertEqual(len(self.cli("list", self.store).stdout.splitlines()), 2)

    def test_measured_defaults(self):
        # Choose a tiny block whose full encoded saving is between 5% and 10%.
        data = b"a" * 14
        saving = 1 - (len(zlib.compress(data, 1)) + 24) / (len(data) + 24)
        self.assertTrue(.05 < saving < .10)
        (self.src / "tiny").write_bytes(data)
        (self.src / "multiple").write_bytes(b"X" * 65536 + b"Y" * 65536)
        result = self.cli("save", self.src, self.store, "defaults", "--live")
        self.assertIn("workers_joined=4", result.stdout)
        self.assertIn("queue=0/8", result.stderr)
        self.assertIn("compressed=2", result.stdout)
        self.assertIn("new_objects=3", result.stdout)
        self.cli("restore", self.store, 1, "out")
        self.assertEqual(tree(self.base / "out"), tree(self.src))

    def test_block_reuse_rename_and_duplicate_paths(self):
        b = 65536
        repeated = b"A" * b
        (self.src / "empty").mkdir()
        (self.src / "zero").touch()
        (self.src / "empty/a").write_bytes(repeated * 2 + b"tail")
        (self.src / "b").write_bytes(repeated + b"tail")
        original = tree(self.src)
        self.assertEqual(self.snapshot("first", "--codec", "raw"), {
            "new_objects": 2, "reused_objects": 3,
            "new_payload_bytes": b + 4, "reused_bytes": 2*b + 4})
        objects = self.store / "objects"
        ids = {hashlib.sha256(buf).hexdigest() for buf in (repeated, b"tail")}
        self.assertEqual({p.name for p in objects.iterdir()}, ids)
        unchanged = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in objects.iterdir()}
        self.assertEqual(self.snapshot("same")["new_payload_bytes"], 0)
        (self.src / "b").rename(self.src / "new")
        self.assertEqual(self.snapshot("renamed")["reused_objects"], 5)
        self.assertEqual(unchanged, {p: (p.stat().st_ino, p.stat().st_mtime_ns)
                                     for p in objects.iterdir()})
        self.assertEqual(self.cli("diff", self.store, 1, 3).stdout, "removed\tb\nadded\tnew\n")
        self.cli("restore", self.store, 1, "old")
        self.cli("restore", self.store, 3, "latest")
        self.cli("restore", self.store, 3, "single", "empty/a")
        self.assertEqual(tree(self.base / "old"), original)
        self.assertEqual(tree(self.base / "latest"), tree(self.src))
        self.assertEqual(tree(self.base / "single"), {"empty": None, "empty/a": repeated*2 + b"tail"})

    def test_mixed_formats_and_boundaries(self):
        data = hashlib.shake_256(b"boundaries").digest(600000)
        path = self.src / "file"
        path.write_bytes(data)
        self.save("legacy")
        self.assertEqual(self.snapshot("whole", "--mode", "whole")["new_objects"], 1)
        self.assertEqual(self.snapshot("duplicate", "--mode", "whole")["reused_objects"], 1)
        for kib in (16, 64, 256):
            self.snapshot(str(kib), "--block-size", str(kib))
        self.assertEqual(self.cli("diff", self.store, 1, 6).stdout, "")
        with path.open("r+b") as f:
            f.seek(65536 - 2048)
            f.write(b"Z" * 4096)
        self.assertEqual(self.snapshot("crossing", "--codec", "raw")["new_payload_bytes"], 2 * 65536)
        for version in range(1, 8):
            dest = self.base / f"v{version}"
            self.cli("restore", self.store, version, dest)
            self.assertEqual((dest / "file").read_bytes(), data if version < 7 else path.read_bytes())
        for args in [("--block-size", "0"), ("--block-size", "32"), ("--mode", "bad"),
                     ("--mode", "whole", "--block-size", "16")]:
            self.cli("save", self.src, self.store, "invalid", *args, success=False)
        self.assertFalse((self.versions / "8").exists())

    def test_missing_corrupt_objects_and_manifest(self):
        (self.src / "a").write_bytes(b"independent")
        (self.src / "b").write_bytes(b"shared")
        self.snapshot("first")
        self.snapshot("second")
        p = self.store / "objects" / hashlib.sha256(b"shared").hexdigest()
        original = p.read_bytes()
        p.write_bytes(original[:-1] + b"!")
        for version in [1, 2]:
            result = self.cli("restore", self.store, version, "out", success=False)
            self.assertIn(f"version {version}, file b", result.stderr)
            self.assertFalse((self.base / "out").exists())
        self.cli("save", self.src, self.store, "damaged", success=False)
        self.assertFalse((self.versions / "3").exists())
        self.assertEqual(p.read_bytes(), original[:-1] + b"!")
        p.write_bytes(b"BAD!" + original[4:])
        self.assertNotIn("first", self.cli("list", self.store).stdout)
        p.unlink()
        self.assertNotIn("second", self.cli("list", self.store).stdout)
        self.cli("restore", self.store, 1, "intact", "a")
        self.cli("restore", self.store, 1, "out", success=False)
        p.write_bytes(original)
        manifest = self.versions / "1/manifest"
        body = manifest.read_bytes()[32:]
        for bad in [body[:-1], body.replace(b"65536\0", b"1024\0"), body[:-32] + body[-32:][::-1]]:
            manifest.write_bytes(hashlib.sha256(bad).digest() + bad)
            self.cli("restore", self.store, 1, "out", success=False)
            self.assertFalse((self.base / "out").exists())
        self.cli("restore", self.store, 2, "out")
        self.assertEqual(tree(self.base / "out"), tree(self.src))

    def test_stop_on_both_sides_of_publication(self):
        path = self.src / "main.c"
        path.write_bytes(b"v1")
        self.snapshot("v1")
        path.write_bytes(b"v2")
        self.snapshot("v2")
        path.write_bytes(b"v3")
        for point in ["before", "after"]:
            result = subprocess.run([TEST_CLI, "save", self.src, self.store, "v3"],
                                    env=dict(os.environ, LABVAULT_TEST_INTERRUPT=point),
                                    timeout=15)
            self.assertEqual(result.returncode, -signal.SIGKILL)
            history = self.cli("list", self.store).stdout
            self.assertEqual("v3" in history, point == "after")
            self.cli("restore", self.store, 2, point)
            self.assertEqual(tree(self.base / point), {"main.c": b"v2"})
            orphan = self.store / "objects" / hashlib.sha256(b"v3").hexdigest()
            if point == "before":
                inode = orphan.stat().st_ino
                self.assertTrue(list(self.versions.glob(".labvault-*")))
            else:
                self.assertEqual(orphan.stat().st_ino, inode)
                self.assertFalse(list(self.versions.glob(".labvault-*")))
                self.cli("restore", self.store, 3, "new")
                self.assertEqual(tree(self.base / "new"), tree(self.src))

    def test_valid_objects_in_wrong_order_fail_whole_file_check(self):
        (self.src / "two").write_bytes(b"a" * 65536 + b"b" * 65536)
        self.snapshot("ordered")
        manifest = self.versions / "1/manifest"
        body = manifest.read_bytes()[32:]
        swapped = body[:-64] + body[-32:] + body[-64:-32]
        manifest.write_bytes(hashlib.sha256(swapped).digest() + swapped)
        result = self.cli("restore", self.store, 1, "out", success=False)
        self.assertIn("verification failed for version 1, file two", result.stderr)
        self.assertFalse((self.base / "out").exists())

    def test_interrupted_object_write(self):
        path = self.src / "file"
        path.write_bytes(b"saved")
        self.snapshot("good")
        path.write_bytes(b"x" * 65536)

        def interrupt():
            resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))
            signal.signal(signal.SIGXFSZ, signal.SIG_DFL)

        result = subprocess.run([CLI, "save", self.src, self.store, "partial", "--codec", "raw"],
                                preexec_fn=interrupt, timeout=15)
        self.assertEqual(result.returncode, -signal.SIGXFSZ)
        objects = self.store / "objects"
        self.assertTrue(list(objects.glob(".lv-object-*")))
        self.assertNotIn("partial", self.cli("list", self.store).stdout)
        self.cli("restore", self.store, 1, "out")
        self.assertEqual(tree(self.base / "out"), {"file": b"saved"})
        self.assertEqual(self.snapshot("retry")["new_objects"], 1)
        self.assertFalse(list(objects.glob(".lv-object-*")))

    def test_week_one_recovery(self):
        (self.src / "src").mkdir()
        (self.src / "empty").mkdir()
        main = self.src / "src/main.c"
        main.write_bytes(b"int main(void) { return 0; }\n")
        (self.src / ".config").write_bytes(b"")
        (self.src / "a.bin").write_bytes(bytes(range(256)) * 1025)
        (self.src / "old").write_bytes(b"delete later")
        original = tree(self.src)
        self.save("before edits")

        main.write_bytes(b"broken")
        (self.src / "old").unlink()
        (self.src / "new folder").mkdir()
        (self.src / "notes.txt").write_text("keep my later work")
        edited = tree(self.src)
        self.save("after edits")

        history = self.cli("list", self.store).stdout.splitlines()
        self.assertEqual([row.split("\t")[-1] for row in history[1:]],
                         ["before edits", "after edits"])
        listing = self.cli("list", self.store, 1).stdout
        self.assertIn("dir\t0\tempty\n", listing)
        self.assertIn("file\t0\t.config\n", listing)
        self.assertEqual(self.cli("diff", self.store, 1, 2).stdout.splitlines(),
                         ["added\tnew folder", "added\tnotes.txt", "removed\told",
                          "changed\tsrc/main.c"])
        self.cli("restore", self.store, 1, "single", "src/main.c")
        self.assertEqual(tree(self.base / "single"),
                         {"src": None, "src/main.c": original["src/main.c"]})
        for version, expected in [(1, original), (2, edited)]:
            dest = self.base / f"recovered {version}"
            self.cli("restore", self.store, version, dest)
            self.assertEqual(tree(dest), expected)
            payload = (self.versions / str(version) / "data").read_bytes()
            self.assertEqual(payload, b"".join(expected[k] for k in sorted(expected)
                                               if expected[k] is not None))
        self.assertEqual(tree(self.src), edited)

    def test_empty_tree_and_numeric_order(self):
        for i in range(1, 13):
            self.save(str(i))
        rows = self.cli("list", self.store).stdout.splitlines()[1:]
        self.assertEqual([int(row.split("\t")[0]) for row in rows], list(range(1, 13)))
        self.cli("restore", self.store, 12, "empty")
        self.assertEqual(tree(self.base / "empty"), {})

    def test_storage_pilot_full_copy(self):
        # Same deterministic input and two independent edits as LabVault_Storage_Pilot.py.
        mib = 1024 * 1024
        for i in range(8):
            data = hashlib.shake_256(f"lab-{i}".encode()).digest(4 * mib)
            (self.src / f"{i}.bin").write_bytes(data)
        first = self.src / "0.bin"
        original = first.read_bytes()
        overwrite = original[:mib] + b"Z" * 4096 + original[mib + 4096:]
        for version, (label, content) in enumerate([
            ("initial", original), ("overwrite", overwrite), ("insert", b"Z" + original)
        ], start=1):
            first.write_bytes(content)
            self.save(label)
            size = (self.versions / str(version) / "data").stat().st_size
            self.assertEqual(size, 28 * mib + len(content))
            with tempfile.TemporaryDirectory(dir=self.base) as tmp:
                out = Path(tmp) / "restored"
                self.cli("restore", self.store, version, out)
                for path in self.src.iterdir():
                    self.assertEqual((out / path.name).read_bytes(), path.read_bytes())

    def test_special_names_links_and_fifo(self):
        name = "a\tb\nλ\\test"
        (self.src / name).write_bytes(b"\x00")
        (self.src / "link").symlink_to(self.src)
        os.mkfifo(self.src / "pipe")
        result = self.save("odd\nlabel")
        self.assertIn("skipped symbolic link", result.stderr)
        self.assertIn("skipped special file", result.stderr)
        self.assertIn(r"odd\x0alabel", self.cli("list", self.store).stdout)
        self.cli("restore", self.store, 1, "out")
        self.assertEqual(tree(self.base / "out"), {name: b"\x00"})

    def test_alias_overlap_guards(self):
        # Exercise DrvFS case aliases on a Windows checkout, symlinks on Linux.
        with tempfile.TemporaryDirectory(dir=CLI.parent) as tmp:
            base = Path(tmp)
            src, store = base / "source", base / "store"
            src.mkdir()
            (src / "file").write_bytes(b"keep")
            self.cli("save", src, store, "first")
            for name in ("SOURCE", "STORE"):
                if not (base / name).exists():
                    (base / name).symlink_to(base / name.lower())
            self.cli("save", src, base / "SOURCE/nested", "bad", success=False)
            self.assertEqual(tree(src), {"file": b"keep"})
            self.cli("save", store / "versions", base / "STORE", "bad", success=False)
            self.cli("restore", store, 1, base / "STORE/versions/bad", success=False)
            self.assertFalse((store / "versions/bad").exists())

    def test_cleanup_preserves_unrelated_files(self):
        self.snapshot("first")
        other = self.versions / ".labvault-ABC123"
        other.mkdir()
        files = [other / "data", other / "manifest",
                 self.store / "objects/.lv-object-0123456789abcdef"]
        for path in files:
            path.write_bytes(b"unrelated")
        self.snapshot("next")
        self.assertEqual([path.read_bytes() for path in files], [b"unrelated"] * 3)

    def test_restore_invalid_store_does_not_write_log(self):
        self.versions.mkdir(parents=True)
        self.cli("restore", self.store, 1, "out", success=False)
        self.assertEqual(tree(self.store), {"versions": None})

    def test_full_log_cannot_fail_completed_operation(self):
        self.save()
        log = self.store / "runs/activity.log"
        log.write_bytes(b"x" * 4096)

        def limit():
            resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
            signal.signal(signal.SIGXFSZ, signal.SIG_DFL)

        self.cli("save", self.src, self.store, "second", preexec_fn=limit)
        self.cli("restore", self.store, 2, "out", preexec_fn=limit)
        self.assertTrue((self.base / "out").is_dir())

    def test_whole_file_damage_is_not_a_source_change(self):
        data = b"original file"
        (self.src / "file").write_bytes(data)
        self.snapshot("first", "--mode", "whole")
        obj = self.store / "objects" / hashlib.sha256(data).hexdigest()
        obj.write_bytes(obj.read_bytes()[:-1] + b"!")
        result = self.cli("save", self.src, self.store, "next", "--mode", "whole", success=False)
        self.assertIn("damaged object", result.stderr)
        self.assertNotIn("file changed", result.stderr)
        self.assertFalse((self.versions / "2").exists())

    def test_destination_and_overlap_guards(self):
        (self.src / "main.c").write_bytes(b"keep")
        link = self.base / "alias"
        link.symlink_to(self.src)
        self.cli("save", self.src, link / "nested", "bad", success=False)
        self.assertFalse((self.src / "nested").exists())
        self.save()
        self.cli("restore", self.store, 1, self.src, success=False)
        self.cli("restore", self.store, 1, self.store / "bad", success=False)
        for name in ("../main.c", "/main.c", "missing"):
            self.cli("restore", self.store, 1, "out", name, success=False)
            self.assertFalse((self.base / "out").exists())
        self.assertEqual(tree(self.src), {"main.c": b"keep"})
        self.assertFalse(list(self.base.glob(".labvault-*")))

    def test_checksum_and_path_validation(self):
        (self.src / "file").write_bytes(b"test")
        self.save()
        path = self.versions / "1/manifest"
        raw = path.read_bytes()
        body = raw[32:].replace(b"file\0", b"../outside\0")
        for malformed in (raw[:-1], hashlib.sha256(body).digest() + body):
            path.write_bytes(malformed)
            self.assertNotIn("first", self.cli("list", self.store).stdout)
            self.cli("restore", self.store, 1, "out", success=False)
            self.assertFalse((self.base / "out").exists())
            self.assertFalse((self.base / "outside").exists())

    def test_corrupt_payload_does_not_publish_partial_tree(self):
        (self.src / "a").write_bytes(b"good")
        (self.src / "b").write_bytes(b"good")
        self.save()
        self.save("second")
        data = self.versions / "2/data"
        data.write_bytes(b"goodoops")
        result = self.cli("restore", self.store, 2, "out", success=False)
        self.assertIn("version 2, file b", result.stderr)
        self.assertFalse((self.base / "out").exists())
        self.assertFalse(list(self.base.glob(".labvault-*")))
        self.cli("restore", self.store, 2, "one", "a")
        self.assertEqual(tree(self.base / "one"), {"a": b"good"})
        data.write_bytes(b"short")
        self.assertNotIn("second", self.cli("list", self.store).stdout)
        self.cli("restore", self.store, 1, "out")
        self.assertEqual(tree(self.base / "out"), tree(self.src))

    def test_exclusive_writer(self):
        self.save()
        fd = os.open(self.versions, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.cli("save", self.src, self.store, "locked", success=False)
        finally:
            os.close(fd)
        self.assertFalse((self.versions / "2").exists())

    def test_failed_write_and_interruption_before_publication(self):
        file = self.src / "lab"
        file.write_bytes(b"original")
        self.save()
        file.write_bytes(b"x" * 131072)

        # Force the kernel to stop the writer partway through the data file.
        def limit(action):
            def apply():
                resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
                signal.signal(signal.SIGXFSZ, action)
            return apply

        args = ["save", self.src, self.store, "unfinished", "--mode", "full"]
        self.cli(*args, success=False, preexec_fn=limit(signal.SIG_IGN))
        self.assertFalse(list(self.versions.glob(".labvault-*")))
        killed = subprocess.run([CLI, *args], cwd=self.base, timeout=15,
                                preexec_fn=limit(signal.SIG_DFL))
        self.assertEqual(killed.returncode, -signal.SIGXFSZ)
        self.assertTrue(list(self.versions.glob(".labvault-*")))
        self.assertNotIn("unfinished", self.cli("list", self.store).stdout)
        self.cli("restore", self.store, 1, "out")
        self.assertEqual(tree(self.base / "out"), {"lab": b"original"})
        self.save("retry")
        self.assertTrue((self.versions / "2/manifest").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
