"""Drive the actual Tk client on WSLg/X11 and capture its own window only."""
import ctypes as ct
import os
from pathlib import Path
import signal
import struct
import sys
import tempfile
import time
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import labvault_gui as ui


def screenshot(window, dest):
    """Read the mapped 24-bit X11 window, then write its pixels as a PNG."""
    lib = ct.CDLL("libX11.so.6")
    ptr, ul, num = ct.c_void_p, ct.c_ulong, ct.c_int

    def fn(name, ret, *args):
        func = getattr(lib, name)
        func.argtypes, func.restype = list(args), ret
        return func

    display = fn("XOpenDisplay", ptr, ct.c_char_p)(None)
    w, h = window.winfo_width(), window.winfo_height()
    if not display or window.winfo_depth() != 24:
        raise RuntimeError("Use a 24-bit X11 display for this optional screenshot.")
    image = fn("XGetImage", ptr, ptr, ul, num, num, num, num, ul, num)(
        display, window.winfo_id(), 0, 0, w, h, 0xFFFFFF, 2)
    if not image:
        raise RuntimeError("Could not capture the demo window.")
    get = fn("XGetPixel", ul, ptr, num, num)
    pixels = bytearray()
    for y in range(h):
        pixels.append(0)
        for x in range(w):
            pixels.extend(get(image, x, y).to_bytes(3, "big"))
    fn("XDestroyImage", num, ptr)(image)
    fn("XCloseDisplay", num, ptr)(display)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", w, h, 8, 2, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def run(folder):
    app = ui.LabVault()
    src = folder / "Programming lab"
    store = folder / "Backups"
    src.mkdir()
    (src / "src").mkdir()
    (src / "README.md").write_text("Week 4 lab\n")
    (src / "src" / "helpers.c").write_bytes(b"// unmodified helper\n" * 1024)
    main = src / "src" / "main.c"
    app.fields["source"].set(str(src))
    app.fields["store"].set(str(store))

    def settle():
        end = time.monotonic() + 15
        while time.monotonic() < end:
            app.update()
            time.sleep(.025)
            if not app.busy:
                app.update()
                if not app.busy:
                    return
        raise RuntimeError("GUI timed out")

    try:
        settle()
        for i, label in enumerate(["Initial project", "Working build"], 1):
            main.write_text(f"int main(void) {{ return {i}; }}\n")
            app.fields["label"].set(label)
            app.save()
            settle()
            assert app.versions.selection() == (str(i),), app.log.get("1.0", "end")
        expected = main.read_bytes()
        main.write_bytes(b"broken edit")
        app.fields["label"].set("Interrupted edit")
        cli = ui.CLI
        ui.CLI = ROOT / "labvault-test"
        os.environ["LABVAULT_TEST_INTERRUPT"] = "before"
        try:
            app.save()
            settle()
        finally:
            del os.environ["LABVAULT_TEST_INTERRUPT"]
            ui.CLI = cli
        assert f"exit {-signal.SIGKILL}" in app.log.get("1.0", "end")
        assert list((store / "versions").glob(".labvault-*"))
        app.note("V3 stopped before publication. Reopening the backup store.", True)
        app.history()
        settle()
        assert app.versions.get_children() == ("2", "1")
        details = []
        app.show_detail = lambda title, lines: details.append((title, lines))
        app.diff()
        settle()
        assert details[-1][1] == ["changed\tsrc/main.c"]
        target = folder / "Recovered"
        app.fields["target"].set(str(target))
        item = next(key for key, (_, path) in app.paths.items() if path == "src/main.c")
        app.files.selection_set(item)
        app.restore(True)
        settle()
        assert (target / "src/main.c").read_bytes() == expected
        assert not (target / "README.md").exists() and main.read_bytes() == b"broken edit"
        app.note("V2 matches the original main.c byte for byte. The project still contains the later edit.")
        app.update()
        screenshot(app, ROOT / "results" / "recovery.png")
        app.fields["target"].set(str(folder / "Full restore"))
        app.restore(False)
        settle()
        assert (folder / "Full restore/src/main.c").read_bytes() == expected
        assert (folder / "Full restore/README.md").read_bytes() == (src / "README.md").read_bytes()
        app.activity()
        assert len(details[-1][1]) == 4 and "restore" in details[-1][1][0]
        with (store / "runs/activity.log").open("a") as log:
            log.write("time=123 interrupted\n")
        app.activity()
        assert len(details[-1][1]) == 5 and "Skipped 1" in details[-1][1][-1]

        # The source and destination have significant trailing spaces. Each
        # escaped filename has a visually similar, but distinct, neighbour.
        special = folder / "Programming lab "
        special.mkdir()
        names = [os.fsdecode(b"bad_\xff"), "bad_\ufffd", r"bad_\xff", "é\tfile"]
        for i, name in enumerate(names):
            (special / name).write_bytes(bytes([i]))
        app.fields["source"].set(str(special))
        app.fields["label"].set("files=999")
        app.save()
        settle()
        assert app.counters.get().startswith("4 files "), app.counters.get()
        assert {path for _, path in app.paths.values()} == set(names), app.paths
        for i, name in enumerate(names):
            dest = folder / f"exact-{i} "
            app.fields["target"].set(str(dest))
            item = next(key for key, (_, path) in app.paths.items() if path == name)
            app.files.selection_set(item)
            app.restore(True)
            settle()
            assert list(dest.iterdir()) == [dest / name]
            assert (dest / name).read_bytes() == bytes([i])
        print(app.log.get("1.0", "end"))
    finally:
        app.destroy()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="LabVault-") as tmp:
        run(Path(tmp))
