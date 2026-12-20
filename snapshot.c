#include "labvault.h"

#include <dirent.h>
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef LABVAULT_TESTING
#include <signal.h>
static void interrupt_at(const char *point)
{
    const char *requested = getenv("LABVAULT_TEST_INTERRUPT");
    if (requested && !strcmp(point, requested))
        raise(SIGKILL);
}
#else
#define interrupt_at(point) ((void)0)
#endif

static int version_name(const struct dirent *entry)
{
    uint64_t id;
    return number(entry->d_name, &id) && id;
}

static int versions_in(const char *dir, struct dirent ***names)
{
    require_directory(dir);
    int n = scandir(dir, names, version_name, versionsort);
    if (n < 0)
        err(1, "read %s", dir);
    return n;
}

static uint64_t next_id(const char *dir)
{
    struct dirent **names;
    int n = versions_in(dir, &names);
    uint64_t last = 0;
    if (n)
        number(names[n - 1]->d_name, &last);
    for (int i = 0; i < n; i++)
        free(names[i]);
    free(names);
    if (last == UINT64_MAX)
        errx(1, "out of version IDs");
    return last + 1;
}

bool same_file(const struct stat *a, const struct stat *b)
{
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino &&
           a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec &&
           a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec &&
           a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

static void save_file(const char *path, Entry *e, int output, int block_size, StorageStats *stats)
{
    for (int attempt = 0; attempt < 2; attempt++) {
        struct stat before, after, named;
        int fd = open_input(path);
        if (fstat(fd, &before))
            err(1, "%s", path);
        if (before.st_size < 0 || before.st_size > INT64_MAX - e->offset)
            errx(1, "snapshot too large: %s", path);
        uint64_t reused = stats->reused, reused_bytes = stats->reused_bytes;
        e->size = block_size == FULL_COPY
            ? copy_bytes(fd, output, before.st_size, e->hash, path)
            : store_whole(fd, output, before.st_size, e, stats);
        if (fstat(fd, &after) || close(fd))
            err(1, "%s", path);
        bool stable = !lstat(path, &named) && same_file(&before, &after) && same_file(&after, &named);
        if (stable && e->size < 0)
            errx(1, "could not read or store whole file: %s", path);
        if (stable && e->size == before.st_size)
            return;
        /* Completed objects remain reusable, even if this attempt became unstable. */
        stats->reused = reused;
        stats->reused_bytes = reused_bytes;
        free(e->refs);
        e->refs = NULL;
        if (block_size == FULL_COPY &&
            (ftruncate(output, e->offset) || lseek(output, e->offset, SEEK_SET) < 0))
            err(1, "reset interrupted file copy");
    }
    errx(1, "file changed during both reads: %s", path);
}

static bool collect(void *s, const char *path, bool directory)
{
    append_entry(s, path, directory);
    return true;
}

void save(const char *source, const char *store, const char *label, Options options)
{
    int block_size = options.block_size;
    char src[PATH_MAX], root[PATH_MAX], versions[PATH_MAX], path[PATH_MAX];
    if (!*label)
        errx(2, "empty label");
    if (!realpath(source, src))
        err(1, "%s", source);
    require_directory(src);
    bool create = !realpath(store, root);
    if (create) {
        if (errno != ENOENT)
            err(1, "%s", store);
        resolve_target(store, root);
    }
    if (inside_directory(root, src) || (!create && inside_directory(src, root)))
        errx(1, "source and store must be separate directories");
    if (create && mkdir(root, 0700))
        err(1, "create %s", root);
    require_directory(root);
    format_path(versions, "%s/versions", root);
    if (mkdir(versions, 0700) && errno != EEXIST)
        err(1, "%s", versions);
    int lock = open(versions, O_DIRECTORY | O_RDONLY | O_NOFOLLOW);
    if (lock < 0 || flock(lock, LOCK_EX | LOCK_NB))
        err(1, "cannot lock %s for saving", versions);

    clean_stages(lock);
    Snapshot s = { .id = next_id(versions), .created = time(NULL), .label = strdup(label),
                   .block_size = block_size };
    StorageStats stats = {0};
    metrics_store(root, "save", s.id);
    if (!s.label || s.created < 0)
        err(1, "create version");
    const char *stage = start_stage(versions);
    format_path(path, "%s/" STAGE_MARKER, stage);
    finish_output(create_output(path), path);
    int data;
    if (block_size == FULL_COPY) {
        format_path(path, "%s/data", stage);
        data = create_output(path);
    } else {
        data = prepare_objects(root);
    }
    if (block_size > 0) {
        if (!parallel_save(&s, src, root, data, &options, &stats)) {
            close(data);
            free_snapshot(&s);
            errx(1, "save failed, no version published");
        }
    } else {
        if (!scan(src, root, collect, &s))
            errx(1, "scan failed");
        sort_entries(&s);
        for (size_t i = 0; i < s.count; i++) {
            Entry *e = &s.entries[i];
            if (e->directory)
                continue;
            format_path(path, "%s/%s", src, e->path);
            e->offset = s.bytes;
            save_file(path, e, data, block_size, &stats);
            s.bytes += e->size;
        }
    }
    if (block_size == FULL_COPY)
        stats.payload = s.bytes;
    else if (!check_objects(&s, data))
        errx(1, "aborting incomplete snapshot");
    finish_output(data, block_size == FULL_COPY ? "snapshot data" : "object directory");
    int store_fd = open(root, O_DIRECTORY | O_RDONLY);
    if (store_fd < 0 || fsync(store_fd) || close(store_fd))
        err(1, "sync %s", root);
    write_manifest(&s, stage);
    format_path(path, "%s/%" PRIu64, versions, s.id);
    interrupt_at("before");
    int dir = open(stage, O_RDONLY | O_DIRECTORY);
    if (dir < 0 || unlinkat(dir, STAGE_MARKER, 0) || fsync(dir) || close(dir))
        err(1, "finish %s", stage);
    publish(path);
    interrupt_at("after");
    if (fsync(lock))
        err(1, "version %" PRIu64 " published, durability uncertain", s.id);
    close(lock);
    printf("Saved version %" PRIu64 " (%zu entries, %jd bytes)  ", s.id, s.count, (intmax_t)s.bytes);
    print_field(s.label);
    if (block_size > 0)
        printf("compressed=%" PRIu64 " sampled=%" PRIu64 " skipped=%" PRIu64
               " sample_cpu_ns=%" PRIu64 "\n",
               stats.compressed, stats.sampled, stats.skipped, stats.sample_ns);
    printf("new_objects=%" PRIu64 " reused_objects=%" PRIu64
           " new_payload_bytes=%" PRIu64 " reused_bytes=%" PRIu64 "\n",
           stats.added, stats.reused, stats.payload, stats.reused_bytes);
    free_snapshot(&s);
}

void history(const char *store)
{
    char dir[PATH_MAX];
    format_path(dir, "%s/versions", store);
    struct dirent **names;
    int n = versions_in(dir, &names);
    puts("VERSION\tUTC\tENTRIES\tBYTES\tMODE\tLABEL");
    for (int i = 0; i < n; i++) {
        Snapshot s = {0};
        uint64_t id;
        number(names[i]->d_name, &id);
        free(names[i]);
        int fd = load_snapshot(&s, store, id);
        if (fd < 0)
            continue;
        if (s.block_size != FULL_COPY && !check_objects(&s, fd)) {
            close(fd);
            free_snapshot(&s);
            continue;
        }
        close(fd);
        char date[32] = "unknown";
        struct tm utc;
        if (gmtime_r(&s.created, &utc))
            strftime(date, sizeof date, "%Y-%m-%dT%H:%M:%SZ", &utc);
        printf("%" PRIu64 "\t%s\t%zu\t%jd\t", id, date, s.count, (intmax_t)s.bytes);
        if (s.block_size > 0)
            printf("%dKiB\t", s.block_size / 1024);
        else
            printf("%s\t", s.block_size == FULL_COPY ? "full" : "whole");
        print_field(s.label);
        free_snapshot(&s);
    }
    free(names);
}

static void read_index(Snapshot *s, const char *store, uint64_t id)
{
    int fd = load_snapshot(s, store, id);
    if (fd < 0)
        exit(1);
    close(fd);
}

void browse(const char *store, uint64_t id)
{
    Snapshot s = {0};
    read_index(&s, store, id);
    puts("TYPE\tBYTES\tPATH");
    for (size_t i = 0; i < s.count; i++) {
        Entry *e = &s.entries[i];
        printf("%s\t%jd\t", e->directory ? "dir" : "file", (intmax_t)e->size);
        print_field(e->path);
    }
    free_snapshot(&s);
}

void diff(const char *store, uint64_t from, uint64_t to)
{
    Snapshot old = {0}, new = {0};
    read_index(&old, store, from);
    read_index(&new, store, to);
    size_t i = 0, j = 0;
    while (i < old.count || j < new.count) {
        Entry *a = i < old.count ? &old.entries[i] : NULL;
        Entry *b = j < new.count ? &new.entries[j] : NULL;
        int order = !a ? 1 : !b ? -1 : strcmp(a->path, b->path);
        if (order < 0) {
            printf("removed\t");
            print_field(a->path);
            i++;
        } else if (order > 0) {
            printf("added\t");
            print_field(b->path);
            j++;
        } else {
            if (a->directory != b->directory || a->size != b->size || strcmp(a->hash, b->hash)) {
                printf("changed\t");
                print_field(a->path);
            }
            i++;
            j++;
        }
    }
    free_snapshot(&old);
    free_snapshot(&new);
}
