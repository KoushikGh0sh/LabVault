#include "labvault.h"

#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <openssl/evp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define MAGIC "LabVault/1 full"
#define OBJECT_MAGIC "LabVault/2 objects"
#define SHA_BYTES 32

Entry *append_entry(Snapshot *s, const char *path, bool directory)
{
    if (s->count == s->capacity) {
        s->capacity = s->capacity ? 2 * s->capacity : 64;
        Entry *p = reallocarray(s->entries, s->capacity, sizeof(Entry));
        if (!p)
            err(1, "allocate entries");
        s->entries = p;
    }
    Entry *e = &s->entries[s->count++];
    *e = (Entry){ .path = strdup(path), .directory = directory, .offset = s->bytes };
    if (!e->path)
        err(1, "copy path");
    return e;
}

void free_snapshot(Snapshot *s)
{
    for (size_t i = 0; i < s->count; i++) {
        free(s->entries[i].refs);
        free(s->entries[i].path);
    }
    free(s->entries);
    free(s->label);
    *s = (Snapshot){0};
}

bool number(const char *text, uint64_t *result)
{
    if (!text || !*text || (*text == '0' && text[1]) ||
        strspn(text, "0123456789") != strlen(text))
        return false;
    errno = 0;
    *result = strtoull(text, NULL, 10);
    return errno == 0;
}

static void checksum(const char *data, size_t size, unsigned char out[SHA_BYTES])
{
    if (!EVP_Digest(data, size, out, NULL, EVP_sha256(), NULL))
        errx(1, "manifest checksum failed");
}

/* NUL separates text fields. V2 follows each file with fixed-width binary IDs. */
void write_manifest(const Snapshot *s, const char *dir)
{
    char path[PATH_MAX], *body = NULL;
    size_t len = 0;
    FILE *f = open_memstream(&body, &len);
    if (!f)
        err(1, "create manifest");
    const char *magic = s->block_size == FULL_COPY ? MAGIC : OBJECT_MAGIC;
    fprintf(f, "%s%c%" PRIu64 "%c%jd%c%s%c", magic, 0, s->id, 0,
            (intmax_t)s->created, 0, s->label, 0);
    if (s->block_size != FULL_COPY)
        fprintf(f, "%d%c", s->block_size, 0);
    for (size_t i = 0; i < s->count; i++) {
        const Entry *e = &s->entries[i];
        fprintf(f, "%c%c%s%c", e->directory ? 'D' : 'F', 0, e->path, 0);
        if (!e->directory) {
            fprintf(f, "%jd%c%s%c", (intmax_t)e->size, 0, e->hash, 0);
            size_t count = ref_count(e->size, s->block_size);
            if (count && fwrite(e->refs, sizeof(BlockID), count, f) != count)
                errx(1, "serialize object references");
        }
    }
    if (ferror(f) || fclose(f))
        errx(1, "cannot serialize manifest");
    unsigned char digest[SHA_BYTES];
    checksum(body, len, digest);
    format_path(path, "%s/manifest", dir);
    int fd = create_output(path);
    write_all(fd, digest, sizeof digest, path);
    write_all(fd, body, len, path);
    finish_output(fd, path);
    free(body);
}

static char *field(char **cursor, const char *end)
{
    char *start = *cursor;
    char *nul = memchr(start, 0, end - start);
    if (!nul)
        return NULL;
    *cursor = nul + 1;
    return start;
}

static int compare_path(const void *key, const void *item)
{
    const Entry *e = item;
    return strcmp(key, e->path);
}

/* Checking the immediate parent recursively enforces safe components at every depth. */
static bool valid_path(const Snapshot *s, char *path)
{
    if (!path || !*path || *path == '/' || strlen(path) >= PATH_MAX ||
        (s->count && strcmp(s->entries[s->count - 1].path, path) >= 0))
        return false;
    char *slash = strrchr(path, '/');
    char *leaf = slash ? slash + 1 : path;
    if (!*leaf || !strcmp(leaf, ".") || !strcmp(leaf, ".."))
        return false;
    if (!slash)
        return true;
    if (!s->count)
        return false;
    *slash = 0;
    Entry *parent = bsearch(path, s->entries, s->count, sizeof(Entry), compare_path);
    *slash = '/';
    return parent && parent->directory;
}

static bool parse(Snapshot *s, uint64_t id, char *p, const char *end)
{
    char *magic = field(&p, end);
    uint64_t created;
    if (!magic || (strcmp(magic, MAGIC) && strcmp(magic, OBJECT_MAGIC)) ||
        !number(field(&p, end), &s->id) ||
        s->id != id || !number(field(&p, end), &created) || created > INT64_MAX)
        return false;
    s->created = (time_t)created;
    char *label = field(&p, end);
    if (!label || !*label)
        return false;
    s->label = strdup(label);
    if (!s->label)
        err(1, "copy label");
    s->block_size = FULL_COPY;
    if (!strcmp(magic, OBJECT_MAGIC)) {
        uint64_t size;
        if (!number(field(&p, end), &size) ||
            (size != 0 && size != 16384 && size != 65536 && size != 262144))
            return false;
        s->block_size = (int)size;
    }
    while (p < end) {
        char *type = field(&p, end);
        char *path = field(&p, end);
        if (!type || (strcmp(type, "D") && strcmp(type, "F")) || !valid_path(s, path))
            return false;
        Entry *e = append_entry(s, path, *type == 'D');
        if (e->directory)
            continue;
        uint64_t size;
        if (!number(field(&p, end), &size) || size > (uint64_t)(INT64_MAX - s->bytes))
            return false;
        e->size = (off_t)size;
        s->bytes += e->size;
        char *hash = field(&p, end);
        if (!hash || strlen(hash) != 64 || strspn(hash, "0123456789abcdef") != 64)
            return false;
        memcpy(e->hash, hash, 65);
        size_t count = ref_count(e->size, s->block_size);
        if (count) {
            if (count > (size_t)(end - p) / sizeof(BlockID))
                return false;
            size_t bytes = count * sizeof(BlockID);
            e->refs = malloc(bytes);
            if (!e->refs)
                err(1, "allocate object references");
            memcpy(e->refs, p, bytes);
            p += bytes;
            if (s->block_size == WHOLE_FILE) {
                char id_hex[65];
                hex_id(e->refs[0], id_hex);
                if (strcmp(id_hex, e->hash))
                    return false;
            }
        }
    }
    return true;
}

static int regular_file(const char *path, off_t *size)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0)
        return -1;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) {
        close(fd);
        return -1;
    }
    *size = st.st_size;
    return fd;
}

static bool read_manifest(Snapshot *s, const char *path, uint64_t id)
{
    off_t size;
    int fd = regular_file(path, &size);
    if (fd < 0)
        return false;
    FILE *f = fdopen(fd, "rb");
    if (!f)
        err(1, "read %s", path);
    bool valid = false;
    if (size > SHA_BYTES) {
        size_t len = size - SHA_BYTES;
        char *body = malloc(len);
        if (!body)
            err(1, "read %s", path);
        unsigned char expected[SHA_BYTES], actual[SHA_BYTES];
        if (fread(expected, 1, SHA_BYTES, f) == SHA_BYTES && fread(body, 1, len, f) == len) {
            count_read(size);
            checksum(body, len, actual);
            valid = !memcmp(expected, actual, SHA_BYTES) && parse(s, id, body, body + len);
        }
        free(body);
    }
    fclose(f);
    return valid;
}

/* Return the v1 payload or v2 objects directory. History can skip invalid versions. */
int load_snapshot(Snapshot *s, const char *store, uint64_t id)
{
    char path[PATH_MAX];
    struct stat st;
    format_path(path, "%s/versions", store);
    require_directory(path);
    format_path(path, "%s/versions/%" PRIu64, store, id);
    if (!lstat(path, &st) && S_ISDIR(st.st_mode)) {
        format_path(path, "%s/versions/%" PRIu64 "/manifest", store, id);
        if (read_manifest(s, path, id)) {
            if (s->block_size != FULL_COPY) {
                format_path(path, "%s/objects", store);
                int fd = open(path, O_DIRECTORY | O_RDONLY | O_NOFOLLOW);
                if (fd >= 0)
                    return fd;
            } else {
                format_path(path, "%s/versions/%" PRIu64 "/data", store, id);
                off_t size;
                int fd = regular_file(path, &size);
                if (fd >= 0) {
                    if (size == s->bytes)
                        return fd;
                    close(fd);
                }
            }
        }
    }
    free_snapshot(s);
    warnx("version %" PRIu64 " is missing, incomplete or invalid", id);
    return -1;
}
