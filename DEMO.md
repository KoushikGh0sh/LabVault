# Five-minute LabVault defense

Open the [project slides](page://page_8f51b505b28081918b3784cdf8a3aa37)
and [report](results/week4/LabVault_Report.pdf). In a WSL Ubuntu terminal,
run `make test` before presenting. Leave a second terminal available for
`make gui`. All examples below use a disposable folder.

## Minute 1 · Create two versions

```sh
demo=$(mktemp -d)
echo "$demo"
mkdir "$demo/lab"
python3 - "$demo/lab" <<'PY'
from pathlib import Path
from hashlib import shake_256
import sys
root = Path(sys.argv[1])
(root / "main.c").write_text("int main(void) { return 0; }\n")
for i in range(8):
    (root / f"{i}.bin").write_bytes(shake_256(f"lab-{i}".encode()).digest(4*1024*1024))
PY
./labvault save "$demo/lab" "$demo/store" "Working build" --live
python3 - "$demo/lab/0.bin" <<'PY'
import sys
with open(sys.argv[1], "r+b") as f:
    f.seek(1024*1024)
    f.write(b"Z"*4096)
PY
printf 'broken edit\n' > "$demo/lab/main.c"
./labvault save "$demo/lab" "$demo/store" "Later edits"
./labvault diff "$demo/store" 1 2
```

The changed source file and one aligned binary block are new. The remaining
binary blocks reuse existing objects. In the desktop client, open the printed
store path, refresh history and compare V2 with V1.

## Minute 2 · Recover only the earlier file

```sh
./labvault restore "$demo/store" 1 "$demo/one" main.c
cat "$demo/one/main.c" "$demo/lab/main.c"
```

The two files differ. Restoration preserves the later working copy, and the
destination contains only the selected file.

## Minute 3 · Show queue waits and recovery after interruption

```sh
./labvault save "$demo/lab" "$demo/queue-demo" "Queue waits" --workers 2 --queue 2 --demo
```

Wait for a full queue. Type `s` and press Enter. Watch the workers wait for
tasks. Type `r` and press Enter to finish. The following command deliberately
stops only the test executable just before committing V3. Run these lines
interactively so the expected termination does not stop the demonstration.

```sh
printf 'unfinished version\n' > "$demo/lab/main.c"
LABVAULT_TEST_INTERRUPT=before ./labvault-test save "$demo/lab" "$demo/store" "Interrupted V3"
./labvault list "$demo/store"
./labvault restore "$demo/store" 2 "$demo/v2"
cat "$demo/v2/main.c"
```

History contains only V1 and V2. The restored V2 file reads “broken edit”.
The [desktop screenshot](results/recovery.png) shows a separate run with V2
as the working build.

## Minutes 4–5 · Explain the measurements

Show the storage plot on page 1 and the time comparison on page 3. Explain why
the first save takes longer when each object must be synced. The storage goal
uses the whole-file baseline and all ten versions. Use the worker plot on page 5
to explain the measured defaults. Finish with the fixed-boundary limitation.

```sh
python3 - "$demo/lab/0.bin" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
p.write_bytes(b"Z" + p.read_bytes())
PY
./labvault save "$demo/lab" "$demo/store" "Shifted boundaries" --codec raw
```

Inserting one byte changes every block of file zero. The aborted save already
published the object for the unfinished source file, which the next save can
reuse. The binary file now contributes 4 MiB plus one byte of new raw payload.
