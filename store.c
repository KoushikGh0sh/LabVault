#include "labvault.h"

#include <dirent.h>
#include <endian.h>
#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

#define TEMP_PREFIX ".lv-object-"
#include <zlib.h>

size_t ref_count(off_t size, int block_size)
{
    if (!size || block_size == FULL_COPY)
        return 0;
    return block_size == WHOLE_FILE ? 1 : 1 + (size - 1) / block_size;
}

static off_t next_length(off_t remaining, int block_size)
{
    return block_size == WHOLE_FILE || remaining < block_size ? remaining : block_size;
}

static bool temporary_object(int dir, const char *name)
{
    int fd = openat(dir, name, O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
    if (fd < 0)
        return false;
    struct stat st;
    unsigned char header[HEADER_SIZE];
    bool valid = !fstat(fd, &st) && S_ISREG(st.st_mode) &&
                 read(fd, header, sizeof header) == sizeof header &&
                 !memcmp(header, "LVOB\001", 5) && header[5] <= 1 && !header[6] && !header[7];
    close(fd);
    return valid;
}

/* Only the writer, while holding the lock, may reclaim abandoned staging names.
   Do not follow links, recurse into unknown contents or touch published objects. */
static void clean_temps(int dir, bool stages)
{
    int fd = openat(dir, ".", O_DIRECTORY | O_RDONLY);
    DIR *d = fd < 0 ? NULL : fdopendir(fd);
    if (!d)
        err(1, "scan temporary files");
    struct dirent *item;
    while ((item = readdir(d))) {
        const char *name = item->d_name;
        if (!stages) {
            size_t n = sizeof(TEMP_PREFIX) - 1;
            if (!strncmp(name, TEMP_PREFIX, n) && strlen(name + n) == 16 &&
                strspn(name + n, "0123456789abcdef") == 16 &&
                temporary_object(dir, name) && unlinkat(dir, name, 0))
                warn("remove temporary object %s", name);
            continue;
        }
        if (strncmp(name, ".labvault-", 10) || strlen(name) != 16 ||
            strspn(name + 10, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") != 6)
            continue;
        int stage = openat(dir, name, O_DIRECTORY | O_NOFOLLOW | O_RDONLY);
        if (stage < 0)
            continue;
        struct stat marker;
        if (fstatat(stage, STAGE_MARKER, &marker, AT_SYMLINK_NOFOLLOW) ||
            !S_ISREG(marker.st_mode) || marker.st_size || marker.st_nlink != 1) {
            close(stage);
            continue;
        }
        unlinkat(stage, "manifest", 0);
        unlinkat(stage, "data", 0);
        unlinkat(stage, STAGE_MARKER, 0);
        close(stage);
        if (unlinkat(dir, name, AT_REMOVEDIR))
            warn("remove temporary version %s", name);
    }
    closedir(d);
}

void clean_stages(int versions)
{
    clean_temps(versions, true);
}

int prepare_objects(const char *root)
{
    char path[PATH_MAX];
    format_path(path, "%s/objects", root);
    if (mkdir(path, 0700) && errno != EEXIST)
        err(1, "create %s", path);
    int fd = open(path, O_DIRECTORY | O_RDONLY | O_NOFOLLOW);
    if (fd < 0)
        err(1, "open %s", path);
    clean_temps(fd, false);
    return fd;
}

static void object_header(unsigned char header[HEADER_SIZE], off_t raw, off_t encoded, bool zlib)
{
    memcpy(header, "LVOB\001\000\000\000", 8);
    header[5] = zlib ? 1 : 0;
    uint64_t a = htobe64((uint64_t)raw), b = htobe64((uint64_t)encoded);
    memcpy(header + 8, &a, 8);
    memcpy(header + 16, &b, 8);
}

static bool read_exact(int fd, unsigned char *buffer, size_t length)
{
    while (length) {
        ssize_t n = read(fd, buffer, length);
        count_read(n);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return false;
        buffer += n;
        length -= n;
    }
    return true;
}

/* A missing name is distinct from an existing but malformed object. */
static int open_object(int dir, const char *name, off_t size, size_t *compressed)
{
    int fd = openat(dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0)
        return -1;
    struct stat st;
    unsigned char expected[HEADER_SIZE], header[HEADER_SIZE];
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size <= HEADER_SIZE ||
        !read_exact(fd, header, sizeof header))
        goto invalid;
    off_t length = st.st_size - HEADER_SIZE;
    bool zlib = header[5] == 1;
    if (zlib ? (size > MAX_BLOCK || (uint64_t)length > compressBound(size)) : length != size)
        goto invalid;
    object_header(expected, size, length, zlib);
    if (memcmp(header, expected, HEADER_SIZE))
        goto invalid;
    *compressed = zlib ? (size_t)length : 0;
    return fd;
invalid:
    close(fd);
    errno = EIO;
    return -1;
}

/* Bound memory even when the comparison mode uses a multi-gigabyte file as one object. */
static bool stream_hash(int fd, int out, off_t size, EVP_MD_CTX *file,
                        BlockID digest, const char *path)
{
    unsigned char buffer[65536];
    EVP_MD_CTX *ctx = begin_hash();
    while (size) {
        size_t n = size < (off_t)sizeof buffer ? (size_t)size : sizeof buffer;
        if (!read_exact(fd, buffer, n)) {
            EVP_MD_CTX_free(ctx);
            return false;
        }
        update_hash(ctx, buffer, n);
        if (file)
            update_hash(file, buffer, n);
        if (out >= 0)
            write_all(out, buffer, n, path);
        size -= n;
    }
    if (!EVP_DigestFinal_ex(ctx, digest, NULL))
        errx(1, "object SHA-256 failed");
    EVP_MD_CTX_free(ctx);
    return true;
}

static bool verify_object(int fd, size_t compressed, off_t size, const BlockID id,
                          int out, EVP_MD_CTX *file, const char *path)
{
    BlockID actual;
    if (!compressed)
        return stream_hash(fd, out, size, file, actual, path) &&
               !memcmp(actual, id, sizeof actual);
    unsigned char *raw = malloc(size), *encoded = malloc(compressed);
    bool ok = raw && encoded && read_exact(fd, encoded, compressed) &&
              decode_block(encoded, compressed, raw, size) &&
              EVP_Digest(raw, size, actual, NULL, EVP_sha256(), NULL) &&
              !memcmp(actual, id, sizeof actual);
    if (ok && out >= 0) {
        update_hash(file, raw, size);
        write_all(out, raw, size, path);
    }
    free(raw);
    free(encoded);
    return ok;
}

static bool publish_object(int dir, const char *temp, const char *name)
{
    if (!renameat2(dir, temp, dir, name, RENAME_NOREPLACE))
        return true;
    /* On WSL mounts without the rename flag, a hard link also refuses collisions. */
    if (errno != EINVAL && errno != ENOSYS && errno != EOPNOTSUPP)
        return false;
    return !linkat(dir, temp, dir, name, 0) && !unlinkat(dir, temp, 0);
}

/* Return errors to the owner so it can wake all other users of this hash. */
static bool put_object(int dir, const BlockID id, const unsigned char *block,
                       int input, off_t size, const Options *options, StorageStats *stats)
{
    char name[65];
    hex_id(id, name);
    size_t compressed;
    int existing = open_object(dir, name, size, &compressed);
    if (existing >= 0) {
        bool ok = verify_object(existing, compressed, size, id, -1, NULL, name);
        close(existing);
        if (!ok) {
            warnx("damaged object %s", name);
            errno = EIO;
            return false;
        }
        stats->reused++;
        stats->reused_bytes += size;
        return true;
    }
    if (errno != ENOENT) {
        warn("invalid or unreadable object %s", name);
        return false;
    }

    char temp[48];
    uint64_t nonce;
    if (getrandom(&nonce, sizeof nonce, 0) != sizeof nonce)
        return false;
    snprintf(temp, sizeof temp, TEMP_PREFIX "%016" PRIx64, nonce);
    int fd = openat(dir, temp, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd < 0)
        return false;

    unsigned char header[HEADER_SIZE], *encoded = NULL;
    size_t length = size;
    bool ok = !block || encode_block(block, size, options, stats, &encoded, &length);
    if (!ok)
        errno = EIO;
    object_header(header, size, length, encoded != NULL);
    ok = ok && try_write_all(fd, header, sizeof header);
    if (ok && block) {
        ok = try_write_all(fd, encoded ? encoded : block, length);
    } else if (ok) {
        /* Re-read only new whole files. Never publish changed bytes under an old ID. */
        BlockID actual;
        ok = lseek(input, 0, SEEK_SET) >= 0 &&
             stream_hash(input, fd, size, NULL, actual, name) &&
             !memcmp(actual, id, sizeof actual);
    }
    free(encoded);
    ok = ok && !fsync(fd);
    if (close(fd))
        ok = false;
    if (!ok || !publish_object(dir, temp, name)) {
        int error = errno;
        unlinkat(dir, temp, 0);
        errno = error;
        return false;
    }
    stats->added++;
    stats->payload += length;
    return true;
}

bool store_block(int objects, const BlockID id, const unsigned char *block,
                 size_t size, const Options *options, StorageStats *stats)
{
    return put_object(objects, id, block, -1, size, options, stats);
}

off_t store_whole(int input, int objects, off_t size, Entry *e, StorageStats *stats)
{
    if (!size) {
        end_hash(begin_hash(), e->hash);
        return 0;
    }
    e->refs = malloc(sizeof(BlockID));
    if (!e->refs)
        err(1, "allocate reference for %s", e->path);
    if (!stream_hash(input, -1, size, NULL, e->refs[0], e->path) ||
        !put_object(objects, e->refs[0], NULL, input, size, NULL, stats))
        return -1;
    hex_id(e->refs[0], e->hash);
    return size;
}

bool check_objects(const Snapshot *s, int objects)
{
    for (size_t i = 0; i < s->count; i++) {
        const Entry *e = &s->entries[i];
        off_t remaining = e->size;
        for (size_t j = 0; remaining; j++) {
            off_t length = next_length(remaining, s->block_size);
            char name[65];
            hex_id(e->refs[j], name);
            size_t compressed;
            int fd = open_object(objects, name, length, &compressed);
            if (fd < 0) {
                warn("version %" PRIu64 ", file %s, object %s", s->id, e->path, name);
                return false;
            }
            close(fd);
            remaining -= length;
        }
    }
    return true;
}

void restore_objects(const Snapshot *s, const Entry *e, int objects, int out)
{
    EVP_MD_CTX *file = begin_hash();
    off_t remaining = e->size;
    for (size_t i = 0; remaining; i++) {
        off_t length = next_length(remaining, s->block_size);
        char name[65];
        hex_id(e->refs[i], name);
        size_t compressed;
        int fd = open_object(objects, name, length, &compressed);
        if (fd < 0 || !verify_object(fd, compressed, length, e->refs[i], out, file, e->path))
            errx(1, "missing or damaged object %s in version %" PRIu64 ", file %s",
                 name, s->id, e->path);
        close(fd);
        remaining -= length;
    }
    char hash[65];
    end_hash(file, hash);
    struct stat st;
    if (fstat(out, &st) || st.st_size != e->size || strcmp(hash, e->hash))
        errx(1, "verification failed for version %" PRIu64 ", file %s", s->id, e->path);
}
