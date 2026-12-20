#include "labvault.h"

#include <err.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum { BUCKETS = 4096 };
enum State { RUNNING, FULL, EMPTY, HASH_WAIT, PAUSED, DONE };
enum Pause { NONE, SCANNER, WORKERS };

/* Indexes and separately allocated path strings survive manifest reallocations. */
typedef struct {
    size_t index;
    char *path;  /* NULL marks one worker's stop task. */
} Task;

typedef struct Record {
    BlockID id;
    sem_t ready;
    unsigned waiters;
    bool done, ok;
    struct Record *next;
} Record;

typedef struct {
    const Options *opt;
    const char *src, *root;
    Snapshot *snapshot;
    int objects;
    Task *ring;
    unsigned head, tail, depth, high_water;
    sem_t empty_slots, ready_tasks;
    pthread_mutex_t queue_lock, entries_lock, index_lock, gate;
    pthread_cond_t resumed;
    enum Pause pause;
    atomic_int state[MAX_WORKERS + 1];  /* scanner = 0 */
    atomic_bool failed;
    atomic_uint finished;
    atomic_uint_fast64_t completed, producer_ns, worker_ns;
    Record *index[BUCKETS];
    StorageStats stats;
    uint64_t waits;
#ifdef LABVAULT_TESTING
    const char *race;
    pthread_cond_t registered;
#endif
} Pipeline;

typedef struct {
    Pipeline *p;
    unsigned id;
} Worker;

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void wait_sem(sem_t *sem)
{
    while (sem_wait(sem))
        if (errno != EINTR)
            err(1, "semaphore wait");
}

static void set_pause(Pipeline *p, enum Pause mode)
{
    pthread_mutex_lock(&p->gate);
    p->pause = mode;
    pthread_cond_broadcast(&p->resumed);
    pthread_mutex_unlock(&p->gate);
}

static void fail(Pipeline *p)
{
    p->failed = true;
    set_pause(p, NONE);
}

static void checkpoint(Pipeline *p, unsigned id)
{
    if (!p->opt->demo)
        return;
    pthread_mutex_lock(&p->gate);
    while (!p->failed && p->pause == (id ? WORKERS : SCANNER)) {
        p->state[id] = PAUSED;
        pthread_cond_wait(&p->resumed, &p->gate);
    }
    p->state[id] = RUNNING;
    pthread_mutex_unlock(&p->gate);
}

/* No mutex spans a semaphore wait, a filesystem operation or compression. */
static void enqueue(Pipeline *p, Task task)
{
    checkpoint(p, 0);
    p->state[0] = FULL;
    uint64_t start = now_ns();
    wait_sem(&p->empty_slots);
    p->producer_ns += now_ns() - start;
    p->state[0] = RUNNING;
    checkpoint(p, 0);
    pthread_mutex_lock(&p->queue_lock);
    p->ring[p->tail] = task;
    p->tail = (p->tail + 1) % p->opt->capacity;
    if (++p->depth > p->high_water)
        p->high_water = p->depth;
    pthread_mutex_unlock(&p->queue_lock);
    sem_post(&p->ready_tasks);
}

static Task dequeue(Pipeline *p, unsigned id)
{
    checkpoint(p, id);
    p->state[id] = EMPTY;
    uint64_t start = now_ns();
    wait_sem(&p->ready_tasks);
    p->worker_ns += now_ns() - start;
    p->state[id] = RUNNING;
    checkpoint(p, id);
    pthread_mutex_lock(&p->queue_lock);
    Task task = p->ring[p->head];
    p->head = (p->head + 1) % p->opt->capacity;
    p->depth--;
    pthread_mutex_unlock(&p->queue_lock);
    sem_post(&p->empty_slots);
    return task;
}

static bool submit(void *ctx, const char *path, bool directory)
{
    Pipeline *p = ctx;
    if (p->failed)
        return false;
    pthread_mutex_lock(&p->entries_lock);
    Entry *e = append_entry(p->snapshot, path, directory);
    Task task = { p->snapshot->count - 1, e->path };
    pthread_mutex_unlock(&p->entries_lock);
    if (!directory)
        enqueue(p, task);
    return true;
}

static void *producer(void *arg)
{
    Pipeline *p = arg;
    if (!scan(p->src, p->root, submit, p))
        fail(p);
    for (unsigned i = 0; i < p->opt->workers; i++)
        enqueue(p, (Task){0});
    p->state[0] = DONE;
    return NULL;
}

static void merge_stats(StorageStats *total, const StorageStats *one)
{
    total->added += one->added;
    total->reused += one->reused;
    total->payload += one->payload;
    total->reused_bytes += one->reused_bytes;
    total->compressed += one->compressed;
    total->sampled += one->sampled;
    total->skipped += one->skipped;
    total->sample_ns += one->sample_ns;
}

/* The first claimant checks disk and, if necessary, creates the object. Each
   waiter registers under the same lock that publishes the final result. */
static bool share_block(Worker *worker, const BlockID id, const unsigned char *data,
                        size_t length, StorageStats *attempt)
{
    Pipeline *p = worker->p;
    unsigned bucket = ((unsigned)id[0] * 256 + id[1]) % BUCKETS;
    pthread_mutex_lock(&p->index_lock);
    Record *r = p->index[bucket];
    while (r && memcmp(id, r->id, sizeof(BlockID)))
        r = r->next;
    if (r) {
        if (!r->done) {
            r->waiters++;
            p->waits++;
#ifdef LABVAULT_TESTING
            pthread_cond_signal(&p->registered);
#endif
            pthread_mutex_unlock(&p->index_lock);
            p->state[worker->id] = HASH_WAIT;
            wait_sem(&r->ready);
            p->state[worker->id] = RUNNING;
            pthread_mutex_lock(&p->index_lock);
        }
        bool ok = r->ok;
        if (ok) {
            p->stats.reused++;
            p->stats.reused_bytes += length;
            attempt->reused++;
            attempt->reused_bytes += length;
        }
        pthread_mutex_unlock(&p->index_lock);
        if (!ok)
            errno = EIO;
        return ok;
    }

    r = calloc(1, sizeof *r);
    if (!r || sem_init(&r->ready, 0, 0)) {
        free(r);
        pthread_mutex_unlock(&p->index_lock);
        return false;
    }
    memcpy(r->id, id, sizeof(BlockID));
    r->next = p->index[bucket];
    p->index[bucket] = r;
    bool inject = false;
#ifdef LABVAULT_TESTING
    /* Force a real waiter before allowing the first owner to proceed. */
    if (p->race) {
        struct timespec deadline;
        clock_gettime(CLOCK_REALTIME, &deadline);
        deadline.tv_sec += 5;
        while (!r->waiters && !pthread_cond_timedwait(&p->registered, &p->index_lock, &deadline))
            ;
        inject = !r->waiters || !strcmp(p->race, "fail");
        p->race = NULL;
    }
#endif
    pthread_mutex_unlock(&p->index_lock);

    StorageStats one = {0};
    bool ok = !inject && store_block(p->objects, id, data, length, p->opt, &one);
    int error = inject ? EIO : errno;
    pthread_mutex_lock(&p->index_lock);
    r->done = true;
    r->ok = ok;
    unsigned waiters = r->waiters;
    if (ok) {
        merge_stats(&p->stats, &one);
        attempt->reused += one.reused;
        attempt->reused_bytes += one.reused_bytes;
    }
    pthread_mutex_unlock(&p->index_lock);
    for (unsigned i = 0; i < waiters; i++)
        sem_post(&r->ready);
    if (!ok)
        errno = error;
    return ok;
}

static bool process_file(Worker *worker, Entry *e, unsigned char *buffer)
{
    Pipeline *p = worker->p;
    char path[PATH_MAX];
    if (snprintf(path, sizeof path, "%s/%s", p->src, e->path) >= (int)sizeof path) {
        errno = ENAMETOOLONG;
        return false;
    }
    int block_size = p->opt->block_size;
    for (int attempt = 0; attempt < 2; attempt++) {
        int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        if (fd < 0)
            return false;
        struct stat before, after, named;
        if (fstat(fd, &before) || !S_ISREG(before.st_mode) || before.st_size < 0) {
            close(fd);
            return false;
        }
        e->size = before.st_size;
        size_t count = ref_count(e->size, block_size);
        e->refs = count ? calloc(count, sizeof(BlockID)) : NULL;
        StorageStats used = {0};
        EVP_MD_CTX *hash = EVP_MD_CTX_new();
        bool ok = (!count || e->refs) && hash && EVP_DigestInit_ex(hash, EVP_sha256(), NULL);
        off_t remaining = e->size;
        for (size_t i = 0; ok && i < count; i++) {
            if (p->failed) {
                errno = ECANCELED;
                ok = false;
                break;
            }
            size_t length = remaining < block_size ? remaining : block_size;
            size_t got = 0;
            while (got < length) {
                ssize_t n = read(fd, buffer + got, length - got);
                count_read(n);
                if (n < 0 && errno == EINTR)
                    continue;
                if (n <= 0) {
                    ok = n == 0; /* A shortened source gets one retry. */
                    break;
                }
                got += n;
            }
            if (got != length)
                break;
            ok = EVP_DigestUpdate(hash, buffer, length) &&
                 EVP_Digest(buffer, length, e->refs[i], NULL, EVP_sha256(), NULL) &&
                 share_block(worker, e->refs[i], buffer, length, &used);
            remaining -= length;
        }
        BlockID digest;
        ok = ok && EVP_DigestFinal_ex(hash, digest, NULL) && !fstat(fd, &after);
        EVP_MD_CTX_free(hash);
        if (close(fd) || !ok)
            return false;
        if (!remaining && !lstat(path, &named) && same_file(&before, &after) &&
            same_file(&after, &named)) {
            hex_id(digest, e->hash);
            return true;
        }
        free(e->refs);
        e->refs = NULL;
        pthread_mutex_lock(&p->index_lock);
        p->stats.reused -= used.reused;
        p->stats.reused_bytes -= used.reused_bytes;
        pthread_mutex_unlock(&p->index_lock);
    }
    errno = ESTALE;
    return false;
}

static void *consume(void *arg)
{
    Worker *worker = arg;
    Pipeline *p = worker->p;
    unsigned char *buffer = malloc(p->opt->block_size);
    if (!buffer)
        fail(p);
    while (true) {
        Task task = dequeue(p, worker->id);
        if (!task.path)
            break;
        if (p->failed)
            continue;
        Entry result = { .path = task.path };
        if (!process_file(worker, &result, buffer)) {
            if (errno != ECANCELED)
                warn("worker %u: %s", worker->id, result.path);
            free(result.refs);
            fail(p);
            continue;
        }
        pthread_mutex_lock(&p->entries_lock);
        p->snapshot->entries[task.index] = result;
        pthread_mutex_unlock(&p->entries_lock);
        p->completed++;
    }
    free(buffer);
    p->state[worker->id] = DONE;
    p->finished++;
    return NULL;
}

static void progress(Pipeline *p)
{
    static const char *names[] = {"running", "waiting-full", "waiting-empty",
                                  "waiting-hash", "paused", "done"};
    pthread_mutex_lock(&p->queue_lock);
    unsigned depth = p->depth;
    pthread_mutex_unlock(&p->queue_lock);
    pthread_mutex_lock(&p->index_lock);
    StorageStats s = p->stats;
    pthread_mutex_unlock(&p->index_lock);
    int scanner_state = atomic_load(&p->state[0]);
    flockfile(stderr);
    fprintf(stderr, "queue=%u/%u scanner=%s", depth, p->opt->capacity, names[scanner_state]);
    for (unsigned i = 1; i <= p->opt->workers; i++)
        fprintf(stderr, " w%u=%s", i, names[atomic_load(&p->state[i])]);
    fprintf(stderr, " files=%" PRIuFAST64 " new=%" PRIu64 " reused=%" PRIu64
            " payload=%" PRIu64 " compressed=%" PRIu64 " skipped=%" PRIu64 "\n",
            atomic_load(&p->completed), s.added, s.reused, s.payload, s.compressed, s.skipped);
    funlockfile(stderr);
}

static void monitor(Pipeline *p)
{
    struct pollfd input = { .fd = p->opt->demo ? STDIN_FILENO : -1, .events = POLLIN };
    if (p->opt->demo)
        fprintf(stderr, "Demo: w pauses workers, s pauses scanning, r resumes all. Press Enter.\n");
    while (p->finished != p->opt->workers) {
        progress(p);
        int status = poll(&input, 1, 100);
        if (status < 0 && errno == EINTR)
            continue;
        if (!status)
            continue;
        char c;
        if (status < 0 || read(input.fd, &c, 1) != 1) {
            input.fd = -1;
            set_pause(p, NONE);
        } else if (c == 'w' || c == 's' || c == 'r') {
            set_pause(p, c == 'w' ? WORKERS : c == 's' ? SCANNER : NONE);
        }
    }
    progress(p);
}

bool parallel_save(Snapshot *s, const char *src, const char *root, int objects,
                   const Options *options, StorageStats *stats)
{
    Pipeline p = {
        .src = src, .root = root, .snapshot = s, .objects = objects, .opt = options,
        .queue_lock = PTHREAD_MUTEX_INITIALIZER, .entries_lock = PTHREAD_MUTEX_INITIALIZER,
        .index_lock = PTHREAD_MUTEX_INITIALIZER, .gate = PTHREAD_MUTEX_INITIALIZER,
        .resumed = PTHREAD_COND_INITIALIZER, .pause = options->demo ? WORKERS : NONE,
#ifdef LABVAULT_TESTING
        .registered = PTHREAD_COND_INITIALIZER, .race = getenv("LABVAULT_TEST_RACE"),
#endif
    };
    p.ring = calloc(options->capacity, sizeof(Task));
    if (!p.ring || sem_init(&p.empty_slots, 0, options->capacity) || sem_init(&p.ready_tasks, 0, 0))
        err(1, "initialize queue");
    pthread_t scanner, threads[MAX_WORKERS];
    Worker workers[MAX_WORKERS];
    unsigned started = 0;
    int error = 0;
    for (; started < options->workers; started++) {
        workers[started] = (Worker){ &p, started + 1 };
        error = pthread_create(&threads[started], NULL, consume, &workers[started]);
        if (error)
            break;
    }
    if (!error)
        error = pthread_create(&scanner, NULL, producer, &p);
    if (error) {
        warnx("create thread: %s", strerror(error));
        fail(&p);
        for (unsigned i = 0; i < started; i++)
            enqueue(&p, (Task){0});
    } else {
        if (options->live)
            monitor(&p);
        if (pthread_join(scanner, NULL))
            errx(1, "join scanner");
    }
    for (unsigned i = 0; i < started; i++)
        if (pthread_join(threads[i], NULL))
            errx(1, "join worker");
    /* All record pointers and semaphores remain valid through the final join. */
    for (size_t i = 0; i < BUCKETS; i++) {
        Record *r = p.index[i];
        while (r) {
            Record *next = r->next;
            sem_destroy(&r->ready);
            free(r);
            r = next;
        }
    }
    sem_destroy(&p.empty_slots);
    sem_destroy(&p.ready_tasks);
    pthread_cond_destroy(&p.resumed);
#ifdef LABVAULT_TESTING
    pthread_cond_destroy(&p.registered);
#endif
    pthread_mutex_destroy(&p.gate);
    pthread_mutex_destroy(&p.entries_lock);
    pthread_mutex_destroy(&p.index_lock);
    pthread_mutex_destroy(&p.queue_lock);
    free(p.ring);
    fprintf(p.failed ? stderr : stdout,
            "workers_joined=%u files=%" PRIuFAST64 " queue_peak=%u hash_waits=%" PRIu64
            " scanner_wait_ns=%" PRIuFAST64 " worker_wait_ns=%" PRIuFAST64 "\n",
            started, atomic_load(&p.completed), p.high_water, p.waits,
            atomic_load(&p.producer_ns), atomic_load(&p.worker_ns));
    if (p.failed)
        return false;
    *stats = p.stats;
    sort_entries(s);
    for (size_t i = 0; i < s->count; i++) {
        if (s->entries[i].size > INT64_MAX - s->bytes)
            errx(1, "snapshot too large");
        s->bytes += s->entries[i].size;
    }
    return true;
}
