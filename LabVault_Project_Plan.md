# LabVault

**Versioned Lab Backup and Recovery System**

CSE 323 | Operating Systems Design | Term project proposal

## Project scope and six core features

During a programming lab, a student breaks main.c after making useful edits to three other files. LabVault lets the student recover the working copy of main.c while keeping the other edits. Each saved version is called a recovery point.

### What the project will deliver

| Core feature | What the student or examiner can verify |
|---|---|
| 1. Versioned snapshots | Save a named version of a lab folder, browse its files and see which paths were added, changed or removed since the previous version. |
| 2. Block deduplication | Divide files into pieces called blocks. Reuse an identical block anywhere in the backup store, including across renamed files and earlier versions. |
| 3. Selective compression | Compress new blocks when the result saves enough space. Keep the original bytes of blocks that compress poorly. |
| 4. Parallel backup | A scanner and a fixed pool of workers share a bounded queue. Show how many tasks are waiting and which threads have paused. |
| 5. Verified restore | Recover one file or a whole version to a new destination. Verify the recovered contents before reporting success. |
| 6. Interrupted-backup recovery | Stop the program during a save. Reopen it and recover a previously completed version. Incomplete saves stay out of the version list. |

### Research question

How much storage and processing time can a student save across repeated backups, and what extra work do smaller blocks, compression and more threads introduce?

### How success will be judged

**Correctness comes first.** Every restored file must match its original bytes. A failed save must leave the previous version recoverable. For the ten-version overwrite workload, aim for at least 40% less allocated space than whole-file reuse. Treat this as an experimental target. Report the measured time and space trade-offs even if the target is missed.

**One-PC scope.** Use C on Ubuntu or Windows with WSL 2. Save ordinary files and directories from one local project to a separate local folder. The interface, activity log and benchmark script support the six features. The prototype protects against editing mistakes and interrupted saves. A physical disk failure can affect both local copies.

## A small experiment with two edits

The Python storage experiment used eight distinct 4 MiB files. Each trial started with the same 32 MiB folder and a complete first version. Both edits affected only the first file. The script reconstructed both versions and compared every byte with the originals.

### New file data needed for the second version

| Strategy | Overwrite 4 KiB | Insert 1 byte at start | Block or file references after overwrite |
|---|---|---|---|
| Full copy | 32 MiB | 32 MiB + 1 byte | None |
| Whole-file reuse | 4 MiB | 4 MiB + 1 byte | 8 |
| 16 KiB blocks | 16 KiB | 4 MiB + 1 byte | 2,048 |
| 64 KiB blocks | 64 KiB | 4 MiB + 1 byte | 512 |
| 256 KiB blocks | 256 KiB | 4 MiB + 1 byte | 128 |

**What passed.** Both versions matched the originals in all ten trials. The experiment measures new, uncompressed file data in memory. It excludes manifest size, disk allocation, compression, thread scheduling and elapsed time. The C implementation will measure those costs separately.

### Why the two edits give different results

**Overwrite.** Replacing 4 KiB at the 1 MiB offset changes exactly one 64 KiB block. The other 511 blocks are reusable. The second save adds 64 KiB of file data, which is 1/64 of the data added by whole-file reuse. An overwrite across a boundary could touch two blocks.

**Insertion.** Adding one byte at the beginning shifts every later block boundary in the edited file. In this dataset, every block in that file became new. The other seven files were still reusable. This is a real limitation of fixed-size blocks and a useful viva demonstration.

**Trade-off.** A 16 KiB block saves more data on a small overwrite but needs four times as many references as a 64 KiB block. With 32-byte hashes alone, that is 64 KiB versus 16 KiB of reference data before paths and other fields. Measure total storage before selecting a winner.

### Prediction for ten saved versions

Save the initial 32 MiB, then make nine distinct, aligned 4 KiB overwrites in the first file. A full copy each time needs 320 MiB of payload. Whole-file reuse needs 32 + 9 × 4 = 68 MiB. With 64 KiB blocks, the prediction is 32 MiB + 9 × 64 KiB = 32.5625 MiB. The disk test must add headers, manifests and filesystem overhead.

**Reproduce the two-edit experiment.** Run python3 LabVault_Storage_Pilot.py. It uses Python's standard library and generates its own data in memory. Each edit starts from the original folder.

## How the backup engine works

The project stores file contents separately from version history. A small index file called a manifest describes one complete recovery point. A restore opens that version's manifest directly and follows its block references in order.

### From a folder to a recovery point

1. **Select the source and destination.** Keep the backup store outside the source folder. Acquire an exclusive writer lock so two saves cannot publish to the same store at once.
2. **Scan the folder.** Record relative paths, directories and regular files. Queue one file task per path. Report unreadable files and explicitly list skipped symbolic links and special files.
3. **Process each file.** Read blocks in order, update the file hash and calculate a separate SHA-256 hash for each block. Look up the block hash in the store before compressing it.
4. **Store only new content.** A worker that owns a new block compresses or stores it raw, then publishes one immutable object. Other workers reuse the same object. Each worker records its own file's ordered list of block IDs.
5. **Commit the version.** Once all workers finish successfully, assemble the manifest in path order, check that its referenced objects exist and publish it. The history screen lists committed manifests only.

### What lives on disk

| Location | Stored information and purpose |
|---|---|
| objects/ | One object per unique block hash. Its header stores the format version, codec, raw length and encoded length. The remaining bytes contain the payload. |
| versions/ | One immutable manifest per completed save. Its fields include version ID, time, label, relative paths, file sizes, whole-file hashes and ordered block IDs. Empty files have an empty block list. |
| Temporary files | Use unique temporary names beside final objects and manifests. Readers ignore these files. The next writer can clean stale temporary files after acquiring the lock. |
| runs/ | Separate CSV measurements and an activity log. Report their size separately so dashboard activity does not distort backup storage measurements. |

**Example.** Version 1 records blocks A, B and C for data.csv. Version 2 records A, D and C after an edit in the middle. Restoring version 1 reads A, B and C. Its original blocks remain available because the writer never modifies published objects.

**Practical limit.** Process one block at a time per worker. With four workers and 64 KiB blocks, raw input buffers occupy 256 KiB. Compression buffers, the in-memory index and the manifests add to that figure. Measure total peak memory separately.

## Optimization decisions and trade-offs

The experiment separates three decisions. How much data can be reused? Which new blocks are worth compressing? How many workers can the PC support efficiently? Change one decision at a time.

### 1. Compare whole files with smaller blocks

Start with a whole-file hash for the comparison mode. For the proposed system, split each file independently into 16, 64 or 256 KiB blocks. The final block can be shorter. Use 64 KiB as the initial setting. Compare new payload bytes, manifest size, total allocated space, restore time and hashing CPU time.

Identical content at a different path reuses the same blocks. A rename therefore changes the manifest with no new payload. Read and hash every source file for this version of the project. Reusing a block saves writes and compression work, while the cost of reading and hashing remains.

### 2. Measure the value of compression

| Policy | Implementation | What to measure |
|---|---|---|
| Raw | Store each unique block unchanged. | Reference CPU time and storage. |
| Always compress | Use zlib level 1 on every new block and keep its encoded output. | Space saved on text and any growth on compressed media. |
| Selective | For blocks of at least 16 KiB, test the first 4 KiB. If the sample saves under 5%, skip full compression. Otherwise try the full block. For smaller blocks, try the full block directly. | Count skipped attempts, CPU cost of sampling and storage lost when the sample predicts poorly. |

For the selective policy, keep the compressed form only if the full encoded object saves at least 5% versus raw, including headers. Treat 5% as a starting hypothesis. Compare 0%, 5% and 10% on mixed files. A sample can miss compressible content later in a block.

### 3. Find a useful worker count

Try 1, 2 and 4 workers with the same inputs, block size, queue capacity and codec. Measure the time until the snapshot commits, worker idle time, CPU seconds and peak memory. Prefer the smallest worker count within 5% of the fastest median when it also uses less memory.

**Selection rule.** Reject any configuration with a restore mismatch. Among the remaining choices, report the smallest repository and fastest save separately. Explain which setting fits short programming labs using the measured cost of both.

## Threads, semaphores and system calls

One producer scans the source folder. Two worker threads initially consume file tasks. The coordinator joins them and commits the snapshot. The work queue holds eight paths at a time. Eight is a starting value that can be changed during testing.

### Where Wait and Signal happen

| Shared resource | Initial value | Coordination rule |
|---|---|---|
| empty_slots | 8 | The scanner waits for a free slot before adding a task. A worker signals one free slot after removing a task. |
| ready_tasks | 0 | A worker waits for a task. The scanner signals one available task after placing it in the queue. |
| Queue mutex | Unlocked | Hold it only while changing the queue and its indexes. Release it before file I/O, compression or a blocking wait. |
| Per-block completion | 0 per new block | If two workers find the same new hash, one writes the object. The others register and wait. Its owner publishes success or failure and signals each registered worker. |

**Producer order.** Wait on empty_slots, lock the queue, insert one path, unlock, then signal ready_tasks. The worker waits on ready_tasks, removes one task under the lock, unlocks, then signals empty_slots. Use sem_wait() and sem_post() for these operations.

**Race prevention.** Under a separate index mutex, look up or reserve each new hash and register any waiting worker. Keep the record alive until all workers finish. The owner completes the current block before requesting another. A worker waiting on a hash holds no mutex.

### OS interfaces to show in the viva

| Interface | Where it appears |
|---|---|
| open(), read(), write(), close() | Read the source and write temporary objects. Handle short writes, interrupted operations and failed reads. |
| fstat(), fsync(), rename() | Detect likely edits during a read, persist completed data and publish a finished file with a single name change. |
| pthread_create(), pthread_join() | Start the scanner and workers and wait for them to finish before publishing the manifest. |

**Live demonstration.** Set the queue capacity to two. Pause the workers to show the scanner waiting on a full queue. Resume them and pause scanning to show workers waiting on an empty queue. Use these controls only in the demonstration.

## Recovery and failure handling

The project succeeds only if an earlier version can be restored after a later save fails. A complete version is identified by its published manifest. The log helps explain failures, while the committed manifests determine what can be restored.

### Commit protocol

1. **Prepare objects.** Write each new block to a unique temporary file beside its final destination. Finish all writes, check errors, sync the file and rename it into the object store. Reuse published objects without overwriting them.
2. **Finish the workers.** After scanning, send one stop task per worker. Join the threads, check all task results and sync the affected object directories. Stop before publication if any required file failed.
3. **Publish last.** Write a temporary manifest, sync it, then rename it to its final unique version name in the same directory. Sync the versions directory before reporting a durable save. If this last sync fails, report uncertain durability and inspect the manifest on restart.
4. **Restart safely.** Ignore unfinished temporary files. Validate committed manifests before listing them as usable. Keep unreferenced completed objects for future reuse and count their space in the repository.

### Restore procedure

Choose a recovery point and one path or the complete tree. Restore into a fresh destination. Reassemble blocks in order, decode each object, verify block hashes, then compare each finished file's size and SHA-256 hash with its saved record. Publish the staged result only after every selected file passes.

| Failure to handle | Required behavior |
|---|---|
| Worker fails or disk fills | Mark the run failed. Wake any workers waiting for that block. Continue draining queued tasks so the scanner can exit. Send stop tasks and join every worker. |
| File changes during a read | Compare file identity, size and modification details before and after reading. Retry once, then abort if unstable. Use a quiet source folder for a consistent demonstration. |
| Missing or damaged block | Identify the affected file and version, discard the staged restore and keep the working folder intact. Other versions sharing that block may also be affected. |

**Guarantee to demonstrate.** Test a process interruption on one PC. A live folder can change between separate file reads, so the project assumes editing pauses during a save. Testing sudden power loss and disk failure would require separate experiments.

## A fair performance evaluation

Start each comparison with a new backup store. Save the same first version, apply a scripted edit and save again. Repeat the entire sequence at least five times per configuration. Use the same source data, machine and filesystem, and alternate the order of the configurations.

### Add one optimization at a time

| Run | Configuration | What the comparison isolates |
|---|---|---|
| A | Full copy, raw, one worker | Save every file for every version. Establish the cost of repeated full backups. |
| B | Whole-file reuse, raw, one worker | Compare A and B to isolate reuse of unchanged files. |
| C | Block reuse, raw, one worker | Compare B and C to isolate reuse within an edited file. Sweep the three block sizes. |
| D | Chosen block size, one worker, always compress versus selective | Compare both with C to measure savings and compression overhead. |
| E | Chosen size and codec, 1, 2 and 4 workers | Compare the same algorithm under different levels of concurrency. |

### Record every trial

Measure the first save, the second save and the restore separately. Use a monotonic clock for elapsed time. Record process user and system CPU time, peak resident memory, file bytes read, bytes written by the application, queue wait time and completed restores. Start a fresh process for each peak-memory reading.

**Storage.** Record new payload, manifest and header bytes separately. Measure both logical file sizes and allocated repository bytes before and after a save. Include old versions and orphaned objects in total space. Use the same measurement method for each trial.

**Calculations.** Storage saved (%) = 100 × (A bytes - candidate bytes) / A bytes. Compare the same set of saved versions. Speedup = median baseline seconds / median candidate seconds. Block reuse (%) = 100 × reused raw bytes / total logical input bytes. Mark zero-denominator results as unavailable.

**Reporting.** Show median and minimum-to-maximum range, trial count and failures. Keep unsuccessful trials visible. Verify every restored version against a separate source manifest made before editing. A fast save with a failed restore fails the test.

**Final charts.** For runs A, B and C, extend the overwrite test to ten versions using the sequence on page 2. Plot total storage after each save. Also plot median save time by worker count and allocated space versus restore time by block size. Include cases where the optimization costs more.

## Workloads and acceptance tests

Use generated data in a disposable lab folder on one PC. The small dataset makes the demo repeatable. The larger workload gives the timing experiment enough work to expose concurrency costs.

### Performance workloads

| Input and edit | Expected behavior to check |
|---|---|
| 8 distinct files of 4 MiB each. Save unchanged, then rename one. | Both saves add manifest data. Neither should add a new payload object. Check that the old and new names restore correctly. |
| Overwrite 4 KiB at the 1 MiB offset. Repeat with a boundary-crossing edit. | With 64 KiB fixed blocks and unique new data, the first edit changes one block. A 4 KiB edit split across two blocks changes two. |
| Insert one byte at the front of a file. | Record how much reuse disappears when boundaries shift. Compare the result with a whole-file backup. |
| Mix source code, repeated text, JPEG or ZIP files and random bytes. | Compare raw, always-compress and selective policies. Record skipped compression, CPU cost and final allocated bytes. |
| Compare 2,000 small files with 16 files of 8 MiB each. | Check metadata overhead on small files and worker scaling on larger ones. Keep each dataset identical across its own comparisons. |

### Correctness gates

| Test | Pass condition |
|---|---|
| Same block in two simultaneous files | Exactly one stored object for that hash. Both restored files match and all threads finish. Repeat with the owning worker forced to fail. |
| Single-file and full recovery | Restore V1 after V2 changes a file, deletes another and adds an empty folder. Compare all paths and bytes against V1. Verify the working folder is untouched. |
| Interrupted V3 | Stop before manifest publication. Reopen and restore V2. Repeat just after publication and verify that any visible V3 is complete. |
| Corruption and write failure | Damage a disposable copy of an object or inject a failed write. The program reports the error without presenting a partial restore or an incomplete snapshot as successful. |
| Queue stress | Run with capacity one, four workers, an empty source and then many files. Every trial must terminate with no lost tasks or blocked threads. |

**Evidence to keep.** Save the test inputs or seed, trial settings, benchmark CSV, independent hash checks and a screenshot of an interrupted save followed by a successful recovery.

## Build plan and one-PC demonstration

The proposed schedule assumes four weeks. Start with a sequential save and restore. That working version becomes the full-copy baseline and an independent check on every optimization added later.

### Implementation milestones

| Week | Implementation | Exit criterion |
|---|---|---|
| 1 | Build a C command-line program for saving, listing and restoring versions. Define the manifest format and full-copy mode. | Restore one file and a complete V1 after making edits for V2. Compare paths and contents. |
| 2 | Add file and block hashing, immutable storage, temporary files and manifest publication. Run the small-edit experiment. | Verify reuse, duplicate and rename cases. Stop a save midway and recover the last complete version. |
| 3 | Add the bounded queue, worker pool, per-hash coordination, selective compression and live counters. | Force a duplicate-block race and an owner failure. All workers exit. Verify raw and compressed restores. |
| 4 | Run controlled benchmarks, choose defaults, finish the interface and prepare the report and slides. | Every reported setting has a reproducible command, raw results and a verified restore. |

### Development setup and interface

Use GCC, Make, POSIX threads, OpenSSL's SHA-256 implementation and zlib in Ubuntu. Suggested packages are build-essential, libssl-dev, zlib1g-dev and python3. Use Python for datasets, verification and an optional small Tkinter interface. Keep the backup logic in C.

Group the C files by responsibility. main.c handles commands, scan.c and queue.c handle tasks, store.c and codec.c manage blocks, snapshot.c commits versions, restore.c rebuilds files and metrics.c records results. Provide Save, History and Restore controls plus live queue and storage counters.

### Five-minute supervisor demo

1. **First minute.** Save V1, overwrite 4 KiB in one file, save V2 and show the new and reused block counts.
2. **Second minute.** Restore one V1 file to a fresh location. Verify the file and show that later work remains intact.
3. **Third minute.** Pause and resume the queue to show both semaphore waits. Interrupt V3 before publication and reopen V2.
4. **Final two minutes.** Compare measured storage and time. Demonstrate the insertion case and justify the selected block size and worker count.

**Submission.** Include the C source, Makefile, setup guide, dataset generator, test script, CSV results, plots, report and slides. For synchronization and publication details consult the Linux manual pages for sem_wait(3), sem_post(3), fsync(2) and rename(2).
