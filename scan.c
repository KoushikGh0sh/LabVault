#include "labvault.h"

#include <err.h>
#include <ftw.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

/* nftw has no user-data argument. Only the scanner calls it. */
static ScanCallback receive;
static void *context;
static size_t prefix;
static struct stat store_stat;

static int visit(const char *path, const struct stat *st, int type, struct FTW *info)
{
    if (type == FTW_NS || type == FTW_DNR) {
        warnx("cannot scan %s", path);
        return 1;
    }
    if (st->st_dev == store_stat.st_dev && st->st_ino == store_stat.st_ino) {
        warnx("backup store encountered inside source: %s", path);
        return 1;
    }
    if (!info->level)
        return 0;
    if (type == FTW_D || (type == FTW_F && S_ISREG(st->st_mode)))
        return receive(context, path + prefix, type == FTW_D) ? 0 : 1;
    else
        warnx("skipped %s: %s", type == FTW_SL ? "symbolic link" : "special file", path);
    return 0;
}

static int compare(const void *a, const void *b)
{
    const Entry *left = a, *right = b;
    return strcmp(left->path, right->path);
}

bool scan(const char *source, const char *store, ScanCallback callback, void *ctx)
{
    if (stat(store, &store_stat)) {
        warn("%s", store);
        return false;
    }
    receive = callback;
    context = ctx;
    prefix = strlen(source) + 1;
    int status = nftw(source, visit, 16, FTW_PHYS);
    if (status < 0)
        warn("scan %s", source);
    return status == 0;
}

void sort_entries(Snapshot *s)
{
    if (s->count > 1)
        qsort(s->entries, s->count, sizeof(Entry), compare);
}
