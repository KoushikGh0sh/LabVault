# LabVault

LabVault saves a local project folder as numbered recovery points. You can restore
one file or a whole version into a fresh folder and keep the working copy intact.

## Video demo

Watch the full LabVault walkthrough (6:02).

https://github.com/user-attachments/assets/e7d77c06-fc38-450c-9e2f-4d9bdf16b7b4

## How backups work

New saves use 64 KiB blocks, four workers, eight queue slots and selective
compression with a 10% minimum saving.
The parallel engine reads every file
and reuses identical content across paths and versions. It preserves
file bytes, relative paths and empty directories. It reports and skips symbolic links
and special files. Permissions, ownership, timestamps and hard-link relationships are
outside the current scope.

## Build and test

Run these commands in Ubuntu or an Ubuntu WSL 2 terminal. From WSL the project
directory is `/mnt/e/projects/LabVault`.

```sh
sudo apt install build-essential libssl-dev zlib1g-dev python3 python3-tk python3-venv
make
make test
make audit     # verify recorded CSVs without repeating the benchmark
make gui       # optional Tk interface on Ubuntu desktop or WSLg
./labvault --help
```

The tests generate their own data in temporary directories. They exercise real CLI
processes, including one stopped by the kernel during an object write. The separate
`labvault-test` binary also allows the tests to kill the writer immediately before
and after publication. It can also hold the first block owner until another
worker registers for the same hash and then force success or failure. The normal
binary excludes these test hooks. Use a Linux filesystem for the test data to
support FIFOs, symlinks and POSIX filenames.

## Desktop workflow

1. Choose a project folder and a separate store. You can type a new store path
   with an existing parent. Give the version a label and click **Save version**.
   The counter line shows queue occupancy, files, object reuse and payload bytes.
2. **Refresh history** opens an existing store. Choose a version to browse it.
   **Compare with previous** reports added, changed and removed paths against
   the next older usable version. Labels and paths escape control characters.
   The desktop client also shows invalid UTF-8 bytes as hexadecimal escapes.
   Folder names retain leading and trailing spaces.
3. Use **Choose parent** to suggest a fresh destination under that directory.
   Select a file and click **Restore selected file**, or **Restore entire version**.
   A single file retains its relative path inside the new destination.
4. **Open log** shows the latest 200 recorded operations in the selected store.
   Damaged log lines are skipped and counted. History uses committed manifests,
   so a missing log never hides a version.

The [five-minute demonstration](DEMO.md) includes a safe interruption exercise.
`make demo` runs the desktop check on a 24-bit X11 display, including WSLg,
with disposable data. It overwrites [the test screenshot](results/recovery.png).
Use the CLI on systems without a graphical display.

## Final evaluation

Across 90 trials, all 410 restored versions matched their independent source
digests. After ten saves with nine aligned 4 KiB overwrites, the raw 64 KiB
store used a median of **34.90 MiB** compared with **68.16 MiB** for whole-file
reuse. That is **48.8% less allocated space**, exceeding the 40% target.
Whole-file reuse saved V10 faster (184 ms versus 249 ms). In separate worker
trials, four workers reduced median initial save time from 16.66 to 8.02 seconds
for sixteen large files and from 14.19 to 6.85 seconds for 2,000 small files.

The [report](results/week4/LabVault_Report.pdf) covers the measured results and
the selection of settings. The [benchmark guide](BENCHMARKS.md) documents the
commands, inputs and CSV columns. The [summary](results/week4/summary.csv)
includes medians, minimums, maximums and failure counts. Individual operation
rows retain both the source and restored SHA-256 records.

- [Ten saves](results/week4/overwrite.csv) and [storage plot](results/week4/storage.png)
- [Rename, boundary and insertion cases](results/week4/edges.csv)
- [Compression trials](results/week4/mixed.csv) and [block-size trade-off](results/week4/space-restore.png)
- [Large files](results/week4/large.csv), [small files](results/week4/small.csv) and [worker comparison](results/week4/workers.png)

Run `make benchmark` to collect new results in `results/local`. The recorded
submission stays in `results/week4`. To regenerate the optional report and
plots, install the Python report dependencies in an isolated environment.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-report.txt
make report PYTHON=.venv/bin/python
make report PYTHON=.venv/bin/python REPORT_DIR=results/local  # after make benchmark
```

## Try recovering an older file

Run the following from the build directory. It creates a disposable workspace and
prints the location so you can inspect both copies.

```sh
demo=$(mktemp -d)
echo "$demo"
mkdir -p "$demo/lab/src" "$demo/lab/empty"
printf 'int main(void) { return 0; }\n' > "$demo/lab/src/main.c"
printf 'original notes\n' > "$demo/lab/notes.txt"
./labvault save "$demo/lab" "$demo/store" "working build"

printf 'broken edit\n' > "$demo/lab/src/main.c"
printf 'new notes\n' >> "$demo/lab/notes.txt"
./labvault save "$demo/lab" "$demo/store" "after changes"
./labvault list "$demo/store"
./labvault list "$demo/store" 1
./labvault diff "$demo/store" 1 2

./labvault restore "$demo/store" 1 "$demo/one" src/main.c
./labvault restore "$demo/store" 1 "$demo/all"
cmp "$demo/one/src/main.c" "$demo/all/src/main.c"
cat "$demo/lab/src/main.c" "$demo/lab/notes.txt"
```

The two recovered copies of `src/main.c` match. The working folder still contains
the broken edit and the new notes.

| Command | Behavior |
| --- | --- |
| `save SOURCE STORE LABEL [--mode full\|whole\|block] [--block-size 16\|64\|256]` | Assign the next numeric ID under an exclusive writer lock. Block sizes are in KiB. |
| `list STORE` | Show IDs, UTC timestamps, entry counts, logical file bytes, storage modes and labels. |
| `list STORE VERSION` | Browse directories and files in path order. |
| `diff STORE OLD NEW` | Report added, removed and changed paths. A rename appears as removal and addition. |
| `restore STORE VERSION NEW_DIRECTORY [RELATIVE_FILE]` | Restore the entire version or one exact file, preserving its relative path under a new directory. |

Use separate source and store trees. The parent of a new store or restore directory
must already exist. Keep the source quiet while saving. LabVault compares file identity,
size and modification details during each read and retries an unstable file once.
Changes between separate reads can still produce a mixed snapshot.

## Storage modes

- `--mode full` keeps the Week 1 full-copy format. Old versions need no conversion.
- `--mode whole` uses one object per distinct nonempty file. New files are streamed
  twice to calculate the ID and then write the payload without buffering the entire file.
- `--mode block` splits each file independently into 64 KiB blocks by default.
  Use `--block-size 16` or `--block-size 256` to compare alternatives. A final
  block can be shorter. All object modes can coexist in one store.

The save summary counts newly published objects, reused references, new payload
bytes and reused bytes. A rename or an unchanged save adds only a manifest in
the reuse modes. Identical blocks within one file also share storage.

## Parallel backup and compression

The following options apply to block mode. Full-copy and whole-file comparison
runs stay sequential and write new payloads raw.

| Option | Default | Behavior |
| --- | --- | --- |
| `--workers N` | 4 | Start 1–64 file workers. |
| `--queue N` | 8 | Hold 1–65,536 file tasks in the bounded queue. |
| `--codec raw` | | Keep every new block unchanged. |
| `--codec always` | | Store every new block with zlib level 1, even if it grows. |
| `--codec selective` | Selected | Sample large blocks and keep compression only when it meets the threshold. |
| `--threshold PERCENT` | 10 | Set the minimum saving for selective mode from 0 to 100. |
| `--live` | Off | Print queue occupancy, scanner and worker states, file counts and storage counters to stderr. |
| `--demo` | Off | Enable live output and interactive pause controls. Start with workers paused. |

Selective mode tests the first 4 KiB of each new block of at least 16 KiB.
If the sample saves too little, the worker skips the full compression attempt.
For smaller blocks it tries the entire block directly. The final decision
includes the 24-byte header on both alternatives. A sample can miss later
compressible content. The first stored encoding stays in use for that hash
across policies, so compare settings with separate fresh stores.

One scanner submits tasks as it traverses the source. The scanner waits on
`empty_slots` and workers wait on `ready_tasks`. A mutex protects the ring
buffer. A separate hash index chooses one owner per block. Workers waiting for
an owner release the index mutex and sleep on that block's semaphore. Success
or failure wakes each registered waiter. On failure the workers drain the queue
and exit. The coordinator joins the scanner and workers before it can publish
a manifest. Only then are the completed entries sorted by path.

The summary includes the queue peak, joined workers, duplicate waits and
nanoseconds spent acquiring the queue semaphores. Worker wait time sums across
threads. `sample_cpu_ns` measures thread CPU time for sample compression.
`new_payload_bytes` counts encoded payloads, excluding headers. `reused_bytes`
counts logical bytes. Use runs without live output for timing comparisons.

### Demonstrate both queue waits

Run this in a WSL terminal. Each command below uses a disposable directory.

```sh
demo=$(mktemp -d)
mkdir "$demo/lab"
for i in $(seq 1 20); do head -c 65536 /dev/zero > "$demo/lab/file-$i"; done
./labvault save "$demo/lab" "$demo/store" "queue demo" --workers 2 --queue 2 --demo
```

1. Wait for `queue=2/2 scanner=waiting-full` with both workers paused.
2. Type `s` and press Enter. The scanner pauses while workers drain the queue.
   Look for `queue=0/2` and both workers in `waiting-empty`.
3. Type `r` and press Enter to resume everyone and finish. The summary should
   show one new object and 19 reused references. Use `w` to pause workers again
   during a longer run. Closing standard input also resumes everyone.

```sh
./labvault restore "$demo/store" 1 "$demo/recovered"
diff -r "$demo/lab" "$demo/recovered"
```

## Object format v2

Each version in `STORE/versions/<id>/` contains a checksummed `manifest`.
The text fields follow v1 below with magic `LabVault/2 objects` and an additional
NUL-terminated block size in bytes after the label. Zero means whole-file reuse.
After each regular file's hash come its ordered binary 32-byte SHA-256 IDs.
The count is the file size divided by the block size rounded up, or one for a
nonempty whole file. Empty files carry zero IDs.

Each `STORE/objects/<lowercase SHA-256>` contains a 24-byte header followed by
the stored payload. The header contains `LVOB`, version 1, codec 0 (raw) or 1 (zlib),
two reserved zero bytes and two big-endian 64-bit lengths (raw and encoded).
The ID hashes only the raw bytes. The writer verifies existing objects before reuse.
It syncs new temporary objects and publishes them without overwriting previous
objects. It then checks all references, syncs the object directory and writes
the manifest in a private directory. Renaming that directory publishes the version.
The versions directory is synced before the save reports success.

History validates manifests, object headers and lengths. A restore additionally
verifies each selected object's SHA-256 and each reconstructed file's size and
SHA-256 before exposing the destination. Damage to a shared object can affect
multiple versions. An unrelated file can still be restored by its exact path.

## Full-copy format v1

Each committed version is one directory under `STORE/versions/<id>/`.

- `data` contains every regular file's raw bytes concatenated in bytewise relative-path
  order. A file starts at the sum of all preceding file sizes. Empty files consume no
  payload. No version depends on another.
- `manifest` begins with the 32 raw bytes of the SHA-256 digest of the remaining
  manifest. Every following field ends with a NUL byte, including the last one.
  The first four fields are `LabVault/1 full`, version ID, Unix timestamp and label.
  Each directory contributes `D`, path. Each file contributes `F`, path, byte count
  and lowercase hexadecimal SHA-256. Numbers are unsigned decimal. Paths are relative,
  unique and sorted, with parent directories listed before children.

A save writes and syncs both files in a hidden sibling directory, then publishes
the directory by renaming it. History checks manifest structure, checksum and total
payload size. Restore also hashes each selected file as it copies the bytes and
checks its size and digest before publishing the staged directory. The checks detect
accidental damage. Use a trusted local store since anyone who can alter it can also
recompute its checksums.

## Week 2 storage pilot

`make pilot` uses one worker and raw storage on eight deterministic 4 MiB files, with a
fresh store per edit and mode. It checks both versions against the original
inputs after each edit. The [raw results](results/week2-pilot.csv) include
payload, header, manifest and allocated bytes. The table shows one WSL 2 ext4
trial per case, using `/var/tmp`. Set `LABVAULT_PILOT_TMP` to change the parent.
Allocation includes files and directories measured via `st_blocks × 512`.

| Mode | New payload for 4 KiB overwrite | New payload for 1-byte insertion | Total allocated after overwrite, V1 + V2 | Total allocated after insertion, V1 + V2 |
| --- | ---: | ---: | ---: | ---: |
| Full | 32 MiB | 32 MiB + 1 B | 64.02 MiB | 64.03 MiB |
| Whole | 4 MiB | 4 MiB + 1 B | 36.06 MiB | 36.06 MiB |
| 16 KiB | 16 KiB | 4 MiB + 1 B | 40.38 MiB | 45.39 MiB |
| 64 KiB | 64 KiB | 4 MiB + 1 B | 34.18 MiB | 38.38 MiB |
| 256 KiB | 256 KiB | 4 MiB + 1 B | 32.80 MiB | 36.62 MiB |

At 64 KiB, the aligned overwrite at 1 MiB reused 511 of 512 blocks. Inserting
one byte at the start shifted every boundary in the edited file. The 16 KiB
case used the least new payload for the overwrite but its many small objects
increased total disk allocation. The ten-version target and repeated timing
measurements appear in the final report.

## Limits

- An interrupted save can leave temporary files. History ignores them. Under the
  writer lock the next save cleans abandoned version directories with a staging
  marker. The next object-mode save cleans temporary objects with recognizable
  headers. Unmarked directories from older builds and partial headers may remain.
  Published objects stay available for reuse even without a manifest reference.
- Prefer the WSL Linux filesystem. Where the filesystem rejects `RENAME_NOREPLACE`,
  the program checks the destination immediately before a plain rename. Keep the
  destination parent free of concurrent changes on such mounts.
- This is a local recovery prototype. Keep an independent backup of important work.
  Power loss and physical disk failure have not been tested.

## Milestones

All four milestones have passed their exit tests. This completes the planned
one-PC prototype. Timing and storage results apply to the documented machine
and workloads.

| Week | Status | Scope |
| --- | --- | --- |
| 1 | Complete | Sequential CLI, manifests, full-copy storage, verified single-file and full V1 recovery after V2 edits. |
| 2 | Complete | Whole-file and fixed-block reuse, immutable objects, verified recovery, interruption tests and the two-edit storage pilot. |
| 3 | Complete | Bounded queue, workers, per-hash coordination, compression, counters and failure tests. |
| 4 | Complete | Controlled trials, CSV results, plots, measured defaults, desktop interface, report and [defense slides](page://page_8f51b505b28081918b3784cdf8a3aa37). |
