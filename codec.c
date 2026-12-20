#include "labvault.h"

#include <stdlib.h>
#include <zlib.h>

static uint64_t thread_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

/* A NULL encoded result means the caller should keep the original bytes. */
bool encode_block(const unsigned char *block, size_t size, const Options *options,
                  StorageStats *stats, unsigned char **encoded, size_t *length)
{
    *encoded = NULL;
    *length = size;
    if (options->policy == RAW)
        return true;
    if (options->policy == SELECTIVE && size >= 16384) {
        unsigned char sample[8192];
        uLongf n = sizeof sample;
        uint64_t start = thread_ns();
        int status = compress2(sample, &n, block, 4096, Z_BEST_SPEED);
        stats->sample_ns += thread_ns() - start;
        stats->sampled++;
        if (status != Z_OK)
            return false;
        if (100 * n > (100 - options->threshold) * 4096) {
            stats->skipped++;
            return true;
        }
    }
    uLongf n = compressBound(size);
    unsigned char *output = malloc(n);
    if (!output || compress2(output, &n, block, size, Z_BEST_SPEED) != Z_OK) {
        free(output);
        return false;
    }
    if (options->policy == SELECTIVE &&
        100 * (n + HEADER_SIZE) > (100 - options->threshold) * (size + HEADER_SIZE)) {
        free(output);
        return true;
    }
    *encoded = output;
    *length = n;
    stats->compressed++;
    return true;
}

bool decode_block(const unsigned char *encoded, size_t length, unsigned char *raw, size_t size)
{
    uLongf produced = size;
    uLong consumed = length;
    return uncompress2(raw, &produced, encoded, &consumed) == Z_OK &&
           produced == size && consumed == length;
}
