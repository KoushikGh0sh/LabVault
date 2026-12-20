#include "labvault.h"

#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <openssl/evp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

void format_path(char out[PATH_MAX], const char *fmt, ...)
{
    va_list args;
    va_start(args, fmt);
    int n = vsnprintf(out, PATH_MAX, fmt, args);
    va_end(args);
    if (n < 0 || n >= PATH_MAX)
        errx(1, "path too long");
}

/* Resolve the existing parent without creating anything inside the source. */
void resolve_target(const char *path, char out[PATH_MAX])
{
    char tmp[PATH_MAX], parent[PATH_MAX];
    format_path(tmp, "%s", path);
    size_t n = strlen(tmp);
    while (n && tmp[n - 1] == '/')
        tmp[--n] = '\0';
    char *leaf = strrchr(tmp, '/');
    if (leaf)
        *leaf++ = '\0';
    else
        leaf = tmp;
    if (!*leaf || !strcmp(leaf, ".") || !strcmp(leaf, ".."))
        errx(1, "expected a new directory name: %s", path);
    const char *base = leaf == tmp ? "." : (*tmp ? tmp : "/");
    if (!realpath(base, parent))
        err(1, "%s", base);
    require_directory(parent);
    format_path(out, "%s%s%s", parent, strcmp(parent, "/") ? "/" : "", leaf);
}

bool within(const char *path, const char *parent)
{
    size_t n = strlen(parent);
    return !strcmp(parent, "/") ||
           (!strncmp(path, parent, n) && (!path[n] || path[n] == '/'));
}

/* Compare actual directory identities too. On DrvFS, realpath can preserve
   different spellings for the same directory. Only the leaf may be new. */
bool inside_directory(const char *path, const char *parent)
{
    if (within(path, parent))
        return true;
    struct stat base, current;
    if (stat(parent, &base))
        err(1, "%s", parent);
    char ancestor[PATH_MAX];
    format_path(ancestor, "%s", path);
    for (;;) {
        if (!stat(ancestor, &current)) {
            if (current.st_dev == base.st_dev && current.st_ino == base.st_ino)
                return true;
        } else if (errno != ENOENT || strcmp(ancestor, path)) {
            err(1, "%s", ancestor);
        }
        if (!strcmp(ancestor, "/"))
            return false;
        char *slash = strrchr(ancestor, '/');
        if (!slash)
            errx(1, "expected absolute path: %s", path);
        slash[slash == ancestor ? 1 : 0] = '\0';
    }
}

void require_directory(const char *path)
{
    struct stat st;
    if (lstat(path, &st))
        err(1, "%s", path);
    if (!S_ISDIR(st.st_mode))
        errx(1, "expected directory: %s", path);
}

/* The sequential CLI owns at most one private staging directory per process. */
static char stage[PATH_MAX];

static int remove_entry(const char *path, const struct stat *st, int type, struct FTW *info)
{
    (void)st;
    (void)type;
    (void)info;
    return remove(path);
}

static void discard_stage(void)
{
    if (*stage && nftw(stage, remove_entry, 16, FTW_DEPTH | FTW_PHYS))
        warn("could not fully remove %s", stage);
}

const char *start_stage(const char *parent)
{
    format_path(stage, "%s/.labvault-XXXXXX", parent);
    if (!mkdtemp(stage))
        err(1, "create staging directory in %s", parent);
    if (atexit(discard_stage))
        errx(1, "could not register cleanup");
    return stage;
}

void publish(const char *target)
{
    if (renameat2(AT_FDCWD, stage, AT_FDCWD, target, RENAME_NOREPLACE)) {
        /* Some WSL Windows mounts only implement plain directory rename.
           Saves hold the store lock. Restores need a quiet parent on these mounts. */
        if (errno != EINVAL && errno != EOPNOTSUPP && errno != ENOSYS)
            err(1, "publish %s", target);
        struct stat st;
        if (!lstat(target, &st))
            errx(1, "destination already exists: %s", target);
        if (errno != ENOENT || rename(stage, target))
            err(1, "publish %s", target);
    }
    *stage = '\0';
}

int open_input(const char *path)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    struct stat st;
    if (fd < 0 || fstat(fd, &st))
        err(1, "%s", path);
    if (!S_ISREG(st.st_mode))
        errx(1, "expected regular file: %s", path);
    return fd;
}

int create_output(const char *path)
{
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd < 0)
        err(1, "%s", path);
    return fd;
}

void finish_output(int fd, const char *path)
{
    if (fsync(fd) || close(fd))
        err(1, "finish %s", path);
}

bool try_write_all(int fd, const void *data, size_t size)
{
    const unsigned char *p = data;
    while (size) {
        ssize_t n = write(fd, p, size);
        count_write(n);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            if (!n)
                errno = EIO;
            return false;
        }
        p += n;
        size -= n;
    }
    return true;
}

void write_all(int fd, const void *data, size_t size, const char *path)
{
    if (!try_write_all(fd, data, size))
        err(1, "write %s", path);
}

EVP_MD_CTX *begin_hash(void)
{
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    if (!ctx || !EVP_DigestInit_ex(ctx, EVP_sha256(), NULL))
        errx(1, "cannot initialize SHA-256");
    return ctx;
}

void update_hash(EVP_MD_CTX *ctx, const void *bytes, size_t n)
{
    if (!EVP_DigestUpdate(ctx, bytes, n))
        errx(1, "SHA-256 update failed");
}

void hex_id(const BlockID id, char hash[65])
{
    static const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < sizeof(BlockID); i++) {
        hash[2*i] = digits[id[i] >> 4];
        hash[2*i+1] = digits[id[i] & 15];
    }
    hash[64] = '\0';
}

void end_hash(EVP_MD_CTX *ctx, char hash[65])
{
    BlockID digest;
    if (!EVP_DigestFinal_ex(ctx, digest, NULL))
        errx(1, "SHA-256 failed");
    EVP_MD_CTX_free(ctx);
    hex_id(digest, hash);
}

off_t copy_bytes(int input, int output, off_t size, char hash[65], const char *path)
{
    unsigned char buffer[65536];
    EVP_MD_CTX *ctx = begin_hash();
    off_t total = 0;
    while (total < size) {
        off_t left = size - total;
        size_t want = left < (off_t)sizeof buffer ? (size_t)left : sizeof buffer;
        ssize_t n = read(input, buffer, want);
        count_read(n);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            err(1, "read %s", path);
        if (!n)
            break;
        update_hash(ctx, buffer, n);
        if (output >= 0)
            write_all(output, buffer, n, path);
        total += n;
    }
    end_hash(ctx, hash);
    return total;
}

void print_field(const char *text)
{
    for (const unsigned char *p = (const unsigned char *)text; *p; p++) {
        if (*p < 32 || *p == 127 || *p == '\\')
            printf("\\x%02x", *p);
        else
            putchar(*p);
    }
    putchar('\n');
}
