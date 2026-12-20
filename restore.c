#include "labvault.h"

#include <err.h>
#include <errno.h>
#include <inttypes.h>
#include <libgen.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

void restore(const char *store, uint64_t id, const char *dest, const char *selected)
{
    char root[PATH_MAX], target[PATH_MAX], parent[PATH_MAX], path[PATH_MAX];
    if (!realpath(store, root))
        err(1, "%s", store);
    resolve_target(dest, target);
    if (inside_directory(target, root))
        errx(1, "restore destination must be outside the store");

    Snapshot s = {0};
    int data = load_snapshot(&s, root, id);
    if (data < 0)
        exit(1);
    metrics_store(root, "restore", id);
    struct stat st;
    if (!lstat(target, &st) || errno != ENOENT)
        errx(1, "expected a fresh destination: %s", target);
    format_path(parent, "%s", target);
    const char *stage = start_stage(dirname(parent));
    size_t files = 0;
    for (size_t i = 0; i < s.count; i++) {
        Entry *e = &s.entries[i];
        if (selected && !(e->directory ? within(selected, e->path) : !strcmp(selected, e->path)))
            continue;
        format_path(path, "%s/%s", stage, e->path);
        if (e->directory) {
            if (mkdir(path, 0700))
                err(1, "restore %s", e->path);
            continue;
        }
        int out = create_output(path);
        if (s.block_size == FULL_COPY) {
            if (lseek(data, e->offset, SEEK_SET) < 0)
                err(1, "seek %s", e->path);
            char hash[65];
            off_t copied = copy_bytes(data, out, e->size, hash, e->path);
            if (copied != e->size || strcmp(hash, e->hash))
                errx(1, "verification failed for version %" PRIu64 ", file %s", id, e->path);
        } else {
            restore_objects(&s, e, data, out);
        }
        finish_output(out, path);
        files++;
    }
    close(data);
    if (selected && !files)
        errx(1, "file not found in version %" PRIu64 ": %s", id, selected);
    publish(target);
    printf("Restored and verified %zu file(s) from version %" PRIu64 "\n", files, id);
    free_snapshot(&s);
}
