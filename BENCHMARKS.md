# Reproducing the LabVault evaluation

The recorded run is in [results/week4](results/week4). Its [host record](results/week4/host.json)
describes this WSL 2 machine. The filesystem is ext4 on the Linux virtual disk.
The measurements include normal filesystem caching and the cost of syncing files.
They do not measure sudden power loss or guarantee the same speed on a different PC.
Run `make audit` to validate the submitted CSVs and regenerate the summary without
repeating the timed trials. The audit checks for missing or duplicate operations,
inconsistent source digests, failed restores, unexpected commands, invalid timing
or byte counts and unexplained repository growth.

## Rebuild and run

Use Ubuntu with GCC, Make, OpenSSL, zlib and Python 3. Run the following in the
project directory. A full run takes time because the program syncs every new
object and every restored file. Keep the PC and source data quiet during timing.

```sh
make
make test
make benchmark
```

The last command runs `python3 bench.py --output results/local` and then
`python3 summarize.py results/local`. To resume after an interruption, run
`python3 bench.py --output results/local --resume` followed by the summary command.
This reuses complete workload files with matching settings and reruns incomplete
workloads. Resume only with the same build, host, filesystem and inputs.
Use a new output directory to preserve earlier experiments.

The default runner uses five trials per configuration. To run a short check,
use `python3 bench.py --trials 1 --temp /tmp --output results/check` and
`python3 summarize.py results/check`. A short check on tmpfs does not measure
the storage device. Keep it separate from the full evaluation.

## Workloads and settings

`bench.py` generates disposable source trees from scratch. Each trial copies
the executable onto the test filesystem. It invokes one process per save and
restore, then compares every recovered path and file hash with an independent
record taken before the next edit. The raw CSV includes the exact command for
each row relative to that trial's directory. The runner reverses configuration
order on even trials. All block tests use a queue capacity of eight.

| CSV | Data, edits and modes |
| --- | --- |
| [overwrite](results/week4/overwrite.csv) | Eight 4 MiB files from SHAKE-256 with seeds `lab-0` through `lab-7`. V2–V10 each overwrite 4 KiB at offset 1 MiB of file zero with a new byte value. Compare full copy, whole file and 16, 64 and 256 KiB blocks. Each run uses raw storage and one worker. |
| [mixed](results/week4/mixed.csv) | Generated C functions, repeated notes, a deflated ZIP and independent pseudorandom bytes. Overwrite 4 KiB in the C file. Compare raw, always compress and selective at 0%, 5% and 10%. |
| [edges](results/week4/edges.csv) | Start with the same eight files. V2 stays unchanged. V3 renames file seven. V4 overwrites 4 KiB beginning 2 KiB before 1 MiB. V5 inserts one byte at the start of file zero. Compare whole-file and 64 KiB raw storage. |
| [large](results/week4/large.csv) | Sixteen distinct 8 MiB files using the numbered SHAKE-256 seeds. Overwrite 4 KiB in file zero. Compare 1, 2 and 4 workers. |
| [small](results/week4/small.csv) | 2,000 distinct, roughly 1 KiB C files with a numbered declaration and repeated comments. Replace the first file with a shorter declaration. Compare 1, 2 and 4 workers. |

The configuration name combines block size in KiB, compression policy and
worker count. For example, `64-s10-4` uses 64 KiB blocks, a selective threshold
of 10% and four workers. The corresponding save command is
`./labvault save src store v1 --block-size 64 --workers 4 --queue 8 --codec selective --threshold 10`.
`full` and `whole` use sequential reference modes.

## Reading the results

- Each raw row identifies the workload, configuration, trial number, version
  step and operation. Failures retain an error field. A failed run disqualifies
  that trial, stops selection and leaves the raw file available for review.
- `expected_sha256` hashes a sorted JSON map of relative paths to file hashes,
  with null values for directories. `restored_sha256` comes from a separate
  walk of the restored directory. The verifier also compares total bytes.
  The summary checks every version across the configurations for identical input.
- `elapsed_ms` runs from CLI initialization through the operation, including
  publication. It uses CLOCK_MONOTONIC. Comparison, dataset generation and
  activity-log writes occur outside that interval. `user_us` and `sys_us` are
  process CPU times. `peak_kib` uses Linux VmHWM, with getrusage as a fallback.
- `read_bytes` and `written_bytes` count application file data, headers and
  manifests handled through the engine. They exclude console output, logs and
  filesystem metadata operations. The kernel may cache or combine device I/O.
- Queue times are nanoseconds acquiring the scanner and worker semaphores.
  Worker time sums across threads. `hash_waits` counts actual waiting registrations.
  `sample_cpu_ns` counts CPU time for zlib sample attempts. Blank metrics do not
  apply to that operation.
- `logical_before/after` sum file sizes. `allocated_before/after` sum
  `st_blocks × 512` for the store, its files and directories, including all
  versions and any orphaned objects. The separate `runs_bytes` and
  `runs_allocated` columns report the log directory after each operation.
  New header bytes equal 24 times the number of new objects. The runner checks
  that new payload, header and manifest bytes explain logical growth.
- [summary.csv](results/week4/summary.csv) gives the count, failures, medians
  and minimum-to-maximum ranges for each version and operation. Storage savings
  compare median bytes to full copy at the same step. For the 40% goal, the
  denominator is whole-file allocation at V10. Speedup divides median baseline
  time by median candidate time. The baseline is full copy for the overwrite
  series and one worker for the worker comparisons. Reuse divides reused raw
  bytes by logical input bytes. Missing denominators yield blank fields.

## How the runner chooses defaults

1. Minimize median allocated space after ten overwrite versions among raw block
   sizes. Report the quickest save separately.
2. Keep compression settings within 1% of the smallest two-version allocation
   on mixed data. Choose the fastest median first save among them. This 1%
   tolerance is an implementation choice to break close storage ties.
3. Compare worker counts on both file workloads. Among settings within 5% of
   the best initial save time on each workload, prefer lower peak memory and
   then fewer workers. If none qualifies on both, minimize the larger slowdown
   relative to each workload's fastest setting.

The runner writes its recommendation to [selected.txt](results/week4/selected.txt).
A rerun never edits source defaults. Different hardware, background activity and
the mix of files can change the ordering. The reproducible summary and report
commands are also in [README.md](README.md).
