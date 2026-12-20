#include "labvault.h"

#include <err.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

static void usage(FILE *out)
{
    fputs("Usage:\n"
          "  labvault save SOURCE STORE LABEL [--mode full|whole|block] [--block-size 16|64|256]\n"
          "    Block options: [--workers N] [--queue N] [--codec raw|always|selective]\n"
          "                   [--threshold PERCENT] [--live] [--demo]\n"
          "    Defaults: 64 KiB, 4 workers, 8 slots, selective at 10%.\n"
          "  labvault list STORE [VERSION]\n"
          "  labvault diff STORE OLD_VERSION NEW_VERSION\n"
          "  labvault restore STORE VERSION NEW_DIRECTORY [RELATIVE_FILE]\n", out);
}

static unsigned numeric(const char *name, const char *arg, unsigned min, unsigned max)
{
    uint64_t n;
    if (!number(arg, &n) || n < min || n > max)
        errx(2, "%s requires an integer from %u to %u", name, min, max);
    return (unsigned)n;
}

static Options save_options(int argc, char **argv)
{
    Options o = { .block_size = DEFAULT_BLOCK, .workers = 4, .capacity = 8,
                  .policy = SELECTIVE, .threshold = 10 };
    const char *mode = "block";
    bool threshold = false, block_option = false;
    for (int i = 5; i < argc; i++) {
        const char *key = argv[i];
        for (int j = 5; j < i; j++)
            if (!strcmp(key, argv[j]))
                errx(2, "repeated option: %s", key);
        if (strcmp(key, "--mode"))
            block_option = true;
        if (!strcmp(key, "--live") || !strcmp(key, "--demo")) {
            o.live = true;
            if (!strcmp(key, "--demo"))
                o.demo = true;
            continue;
        }
        if (++i >= argc)
            errx(2, "missing value for %s", key);
        const char *value = argv[i];
        if (!strcmp(key, "--mode")) {
            mode = value;
        } else if (!strcmp(key, "--block-size")) {
            unsigned kib = numeric(key, value, 16, 256);
            if (kib != 16 && kib != 64 && kib != 256)
                errx(2, "block size must be 16, 64 or 256 KiB");
            o.block_size = kib * 1024;
        } else if (!strcmp(key, "--workers")) {
            o.workers = numeric(key, value, 1, MAX_WORKERS);
        } else if (!strcmp(key, "--queue")) {
            o.capacity = numeric(key, value, 1, 65536);
        } else if (!strcmp(key, "--threshold")) {
            o.threshold = numeric(key, value, 0, 100);
            threshold = true;
        } else if (!strcmp(key, "--codec")) {
            if (!strcmp(value, "raw"))
                o.policy = RAW;
            else if (!strcmp(value, "always"))
                o.policy = ALWAYS;
            else if (!strcmp(value, "selective"))
                o.policy = SELECTIVE;
            else
                errx(2, "unknown codec: %s", value);
        } else {
            errx(2, "unknown option: %s", key);
        }
    }
    if (threshold && o.policy != SELECTIVE)
        errx(2, "--threshold requires selective compression");
    if (!strcmp(mode, "block"))
        return o;
    if (block_option)
        errx(2, "worker, queue, compression and block options require block mode");
    if (!strcmp(mode, "whole"))
        o.block_size = WHOLE_FILE;
    else if (!strcmp(mode, "full"))
        o.block_size = FULL_COPY;
    else
        errx(2, "unknown mode: %s", mode);
    return o;
}

static uint64_t version(const char *arg)
{
    uint64_t id;
    if (!number(arg, &id) || !id)
        errx(2, "invalid version: %s", arg);
    return id;
}

int main(int argc, char **argv)
{
    umask(0077);
    metrics_start();
    if (argc == 2 && !strcmp(argv[1], "--help"))
        usage(stdout);
    else if (argc >= 5 && !strcmp(argv[1], "save"))
        save(argv[2], argv[3], argv[4], save_options(argc, argv));
    else if (argc == 3 && !strcmp(argv[1], "list"))
        history(argv[2]);
    else if (argc == 4 && !strcmp(argv[1], "list"))
        browse(argv[2], version(argv[3]));
    else if (argc == 5 && !strcmp(argv[1], "diff"))
        diff(argv[2], version(argv[3]), version(argv[4]));
    else if ((argc == 5 || argc == 6) && !strcmp(argv[1], "restore"))
        restore(argv[2], version(argv[3]), argv[4], argv[5]);
    else {
        usage(stderr);
        return 2;
    }
    metrics_success();
    return 0;
}
