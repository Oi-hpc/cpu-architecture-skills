#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <linux/perf_event.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

struct layout {
    uint64_t (*fn)(uint64_t);
    const unsigned char *first, *end;
    unsigned count, stride, direct;
};
#include "btb_table.h"
#ifdef BTB_M5
extern void m5_switch_cpu(void), m5_work_begin(uint64_t, uint64_t), m5_work_end(uint64_t, uint64_t);
#endif

/* Validate the linked code and its actual direct targets before warming. */
static int valid(const struct layout *k) {
    if ((uintptr_t)k->end - (uintptr_t)k->first != (size_t)k->count * k->stride)
        return 0;
    for (unsigned i = 0; i < k->count; ++i) {
        const unsigned char *p = k->first + (size_t)i * k->stride;
#if defined(__aarch64__)
        const uint32_t nop = 0xd503201f, branch = 0x14000000 | (k->stride / 4);
        if (k->direct) {
            if (memcmp(p, &branch, 4)) return 0;
        } else {
            for (unsigned j = 0; j < k->stride; j += 4)
                if (memcmp(p+j, &nop, 4)) return 0;
        }
#elif defined(__x86_64__)
        const unsigned char nop[] = {0x0f,0x1f,0x84,0,0,0,0,0};
        const int32_t disp = (int32_t)k->stride - 5;
        if (k->direct) {
            if (p[0] != 0xe9 || memcmp(p+1, &disp, 4)) return 0;
        } else {
            for (unsigned j = 0; j < k->stride; j += sizeof(nop))
                if (memcmp(p+j, nop, sizeof(nop))) return 0;
        }
#else
#error only AArch64 and x86-64 are implemented
#endif
    }
    return 1;
}

struct event {
    const char *name;
    uint32_t type;
    uint64_t config;
    int fd, error;
};

static int open_group(struct event *events, unsigned count) {
    int leader = -1;
    for (unsigned i = 0; i < count; ++i) {
        struct perf_event_attr attr = {0};
        attr.size = sizeof(attr);
        attr.type = events[i].type;
        attr.config = events[i].config;
        attr.disabled = 1;
        attr.exclude_kernel = 1;
        attr.exclude_hv = 1;
        attr.read_format = PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING;
        int fd = (int)syscall(__NR_perf_event_open, &attr, 0, -1, leader, 0);
        events[i].fd = fd;
        events[i].error = fd < 0 ? errno : 0;
        if (fd >= 0 && leader < 0) leader = fd;
    }
    return leader;
}

static void close_group(struct event *events, unsigned count) {
    for (unsigned i = 0; i < count; ++i) {
        struct event *ev = &events[i];
        uint64_t value[3] = {0};
        if (ev->fd >= 0) {
            if (read(ev->fd, value, sizeof(value)) != (ssize_t)sizeof(value))
                ev->error = errno ? errno : EIO;
            close(ev->fd);
        }
        printf(",\"%s\":", ev->name);
        if (ev->error == 0 && value[1] && value[1] == value[2]) printf("%" PRIu64, value[0]);
        else printf("null");
        printf(",\"%s_enabled_ns\":%" PRIu64 ",\"%s_running_ns\":%" PRIu64
               ",\"%s_errno\":%d", ev->name, value[1], ev->name, value[2], ev->name, ev->error);
    }
}

static uint64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts) != 0) exit(2);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static int run(const struct layout *k, uint64_t laps, unsigned warmup,
               struct event *events, unsigned count, int primary) {
    int leader = open_group(events, count);
    if (k->fn(warmup) != warmup) return 0;
    int group_error = 0;
    if (leader >= 0 && ioctl(leader, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) < 0) group_error = errno;
    uint64_t start = now_ns();
    uint64_t checksum = k->fn(laps);
    uint64_t elapsed = now_ns() - start;
    if (leader >= 0 && ioctl(leader, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP) < 0) group_error = errno;
    for (unsigned i = 0; i < count; ++i)
        if (group_error && events[i].fd >= 0) events[i].error = group_error;
    if (primary) printf(",\"elapsed_ns\":%" PRIu64, elapsed);
    close_group(events, count);
    return checksum == laps && elapsed > 0;
}

int main(int argc, char **argv) {
    if (argc != 7) return 2;
    unsigned id = (unsigned)strtoul(argv[1], NULL, 10);
    int cpu = atoi(argv[2]);
    uint64_t laps = strtoull(argv[3], NULL, 10);
    unsigned warmup = (unsigned)strtoul(argv[4], NULL, 10);
    if (id >= sizeof(layouts)/sizeof(layouts[0]) || !laps || !warmup) return 2;
    const struct layout *k = &layouts[id];
    if (!valid(k)) { fputs("linked layout verification failed\n", stderr); return 2; }
    if (!strcmp(argv[5], "se")) {
#ifdef BTB_M5
        m5_switch_cpu();
        uint64_t warm = k->fn(warmup);
        m5_work_begin(0,0);
        uint64_t result = k->fn(laps);
        m5_work_end(0,0);
        printf("{\"value\":%" PRIu64 ",\"warm_value\":%" PRIu64
               ",\"first_pc\":%" PRIuPTR ",\"end_pc\":%" PRIuPTR "}\n",
               result, warm, (uintptr_t)k->first, (uintptr_t)k->end);
        return result != laps || warm != warmup;
#else
        return 2;
#endif
    }
    if (sched_getcpu() != cpu) return 2;
    struct event primary[] = {
        {"cycles", PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES, -1, 0},
        {"instructions", PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS, -1, 0}
    };
    struct event extra[] = {
        {"l1i_misses", PERF_TYPE_HW_CACHE, PERF_COUNT_HW_CACHE_L1I | (PERF_COUNT_HW_CACHE_RESULT_MISS << 16), -1, 0},
        {"itlb_misses", PERF_TYPE_HW_CACHE, PERF_COUNT_HW_CACHE_ITLB | (PERF_COUNT_HW_CACHE_RESULT_MISS << 16), -1, 0},
        {"branch_misses", PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_MISSES, -1, 0}
    };
    for (int i = 0; i < 2; ++i) {
        if (strcmp(argv[5+i], "generic")) {
            extra[i].type = PERF_TYPE_RAW;
            extra[i].config = strtoull(argv[5+i], NULL, 0);
        }
    }
    printf("{\"first_pc\":%" PRIuPTR ",\"end_pc\":%" PRIuPTR, (uintptr_t)k->first, (uintptr_t)k->end);
    if (!run(k, laps, warmup, primary, 2, 1) || !run(k, laps, warmup, extra, 3, 0)) return 2;
    printf(",\"cpu_after\":%d}\n", sched_getcpu());
    return sched_getcpu() == cpu ? 0 : 2;
}
