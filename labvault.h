#ifndef LABVAULT_H
#define LABVAULT_H

#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <limits.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <time.h>
#include <openssl/evp.h>

void metrics_start(void);
void metrics_store(const char *root, const char *op, uint64_t version);
void metrics_success(void);
void count_read(ssize_t n);
void count_write(ssize_t n);

enum { FULL_COPY = -1, WHOLE_FILE = 0, DEFAULT_BLOCK = 64 * 1024,
       MAX_BLOCK = 256 * 1024, HEADER_SIZE = 24, MAX_WORKERS = 64 };
typedef unsigned char BlockID[32];

typedef enum { RAW, ALWAYS, SELECTIVE } Policy;
typedef struct {
    int block_size;
    unsigned workers, capacity, threshold;
    Policy policy;
    bool live, demo;
} Options;

typedef struct {
    uint64_t added, reused, payload, reused_bytes;
    uint64_t compressed, skipped, sampled, sample_ns;
} StorageStats;

typedef struct {
    char *path;
    bool directory;
    off_t size;
    off_t offset;  /* Inferred from preceding files in the full-copy payload. */
    char hash[65];
    BlockID *refs;
} Entry;

typedef struct {
    uint64_t id;
    time_t created;
    char *label;
    Entry *entries;
    size_t count, capacity;
    off_t bytes;
    int block_size;  /* FULL_COPY, WHOLE_FILE or a fixed size in bytes */
} Snapshot;

void format_path(char out[PATH_MAX], const char *fmt, ...)
    __attribute__((format(printf, 2, 3)));
void resolve_target(const char *path, char out[PATH_MAX]);
bool within(const char *path, const char *parent);
bool inside_directory(const char *path, const char *parent);
void require_directory(const char *path);
const char *start_stage(const char *parent);
void publish(const char *target);
int open_input(const char *path);
int create_output(const char *path);
void finish_output(int fd, const char *path);
bool try_write_all(int fd, const void *data, size_t size);
void write_all(int fd, const void *data, size_t size, const char *path);
off_t copy_bytes(int input, int output, off_t size, char hash[65], const char *path);
EVP_MD_CTX *begin_hash(void);
void update_hash(EVP_MD_CTX *ctx, const void *bytes, size_t n);
void end_hash(EVP_MD_CTX *ctx, char hash[65]);
void hex_id(const BlockID id, char hash[65]);
size_t ref_count(off_t size, int block_size);
int prepare_objects(const char *root);
off_t store_whole(int input, int objects, off_t size, Entry *e, StorageStats *stats);
bool store_block(int objects, const BlockID id, const unsigned char *block,
                 size_t size, const Options *options, StorageStats *stats);
bool encode_block(const unsigned char *block, size_t size, const Options *options,
                  StorageStats *stats, unsigned char **encoded, size_t *length);
bool decode_block(const unsigned char *encoded, size_t length, unsigned char *raw, size_t size);
bool same_file(const struct stat *a, const struct stat *b);
bool parallel_save(Snapshot *s, const char *src, const char *root, int objects,
                   const Options *options, StorageStats *stats);
bool check_objects(const Snapshot *s, int objects);
void restore_objects(const Snapshot *s, const Entry *e, int objects, int out);
#define STAGE_MARKER ".labvault-incomplete"
void clean_stages(int versions);
void print_field(const char *text);

Entry *append_entry(Snapshot *s, const char *path, bool directory);
void free_snapshot(Snapshot *s);
typedef bool (*ScanCallback)(void *, const char *, bool);
bool scan(const char *source, const char *store, ScanCallback callback, void *ctx);
void sort_entries(Snapshot *s);
bool number(const char *text, uint64_t *result);
void write_manifest(const Snapshot *s, const char *dir);
int load_snapshot(Snapshot *s, const char *store, uint64_t id);
void save(const char *source, const char *store, const char *label, Options options);
void history(const char *store);
void browse(const char *store, uint64_t id);
void diff(const char *store, uint64_t from, uint64_t to);
void restore(const char *store, uint64_t id, const char *dest, const char *selected);

#endif
