#include "labvault.h"

#include <err.h>
#include <fcntl.h>
#include <inttypes.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <unistd.h>

static atomic_uint_fast64_t bytes_read, bytes_written;
static struct timespec start;
static char store[PATH_MAX];
static const char *operation;
static uint64_t id;
static bool success;

void count_read(ssize_t n) { if (n > 0) atomic_fetch_add_explicit(&bytes_read, n, memory_order_relaxed); }
void count_write(ssize_t n) { if (n > 0) atomic_fetch_add_explicit(&bytes_written, n, memory_order_relaxed); }

static long peak_kib(long fallback)
{
    /* Linux's per-exec high water mark excludes the Python parent's RSS. */
    FILE *f = fopen("/proc/self/status", "r");
    if (!f)
        return fallback;
    char line[256];
    long value;
    while (fgets(line, sizeof line, f))
        if (sscanf(line, "VmHWM: %ld", &value) == 1) {
            fclose(f);
            return value;
        }
    fclose(f);
    return fallback;
}

static void report(void)
{
    if (!operation)
        return;
    struct timespec stop;
    struct rusage usage;
    clock_gettime(CLOCK_MONOTONIC, &stop);
    getrusage(RUSAGE_SELF, &usage);
    double ms = (stop.tv_sec - start.tv_sec)*1000.0 + (stop.tv_nsec - start.tv_nsec)/1e6;
    char line[512];
    int n = snprintf(line, sizeof line,
        "time=%jd action=%s version=%" PRIu64 " status=%s elapsed_ms=%.4f user_us=%ld sys_us=%ld"
        " peak_kib=%ld read_bytes=%" PRIuFAST64 " written_bytes=%" PRIuFAST64 "\n",
        (intmax_t)time(NULL), operation, id, success ? "ok" : "failed", ms,
        usage.ru_utime.tv_sec*1000000L + usage.ru_utime.tv_usec,
        usage.ru_stime.tv_sec*1000000L + usage.ru_stime.tv_usec, peak_kib(usage.ru_maxrss),
        atomic_load(&bytes_read), atomic_load(&bytes_written));
    /* This exit handler must not turn a committed save into a signal failure
       when the existing activity log has reached the process file limit. */
    if (signal(SIGXFSZ, SIG_IGN) == SIG_ERR)
        return;
    if (getenv("LABVAULT_METRICS"))
        fprintf(stderr, "metrics %s", line);
    /* Logging is best effort and does not affect the commit or a read-only store. */
    int root = open(store, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (root < 0)
        return;
    int versions = openat(root, "versions", O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (versions >= 0) {
        close(versions);
        mkdirat(root, "runs", 0700);
        int dir = openat(root, "runs", O_DIRECTORY | O_RDONLY | O_NOFOLLOW);
        if (dir >= 0) {
            int log = openat(dir, "activity.log", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600);
            struct stat st;
            if (log >= 0) {
                if (!fstat(log, &st) && S_ISREG(st.st_mode) && st.st_nlink == 1 &&
                    n > 0 && n < (int)sizeof line && write(log, line, n) != n)
                    warn("activity log");
                close(log);
            }
            close(dir);
        }
    }
    close(root);
}

void metrics_start(void)
{
    clock_gettime(CLOCK_MONOTONIC, &start);
    atexit(report);
}

void metrics_store(const char *root, const char *op, uint64_t version)
{
    format_path(store, "%s", root);
    operation = op;
    id = version;
}

void metrics_success(void) { success = true; }
