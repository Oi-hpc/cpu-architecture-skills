#define _GNU_SOURCE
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
#include "fe_table.h"
#ifdef FE_M5
extern void m5_switch_cpu(void), m5_work_begin(uint64_t, uint64_t), m5_work_end(uint64_t, uint64_t);
#endif

static uint32_t next(uint32_t *state) {
    uint32_t x = *state;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    return *state = x;
}

// Every full block is balanced for each bit. The two bits can also be identical.
static void inputs(uint8_t *p, unsigned n, uint32_t seed, int correlated) {
    for (unsigned bit = 0; bit < 2; bit++) {
        for (unsigned i = 0; i < n; i++) p[i] |= (i & 1) << bit;
        for (unsigned i = n - 1; i; i--) {
            unsigned j = next(&seed) % (i+1), change = (p[i] ^ p[j]) & (1u << bit);
            p[i] ^= change; p[j] ^= change;
        }
    }
    if (correlated) for (unsigned i = 0; i < n; i++) p[i] = (p[i] & 1) * 3;
}

static int counter(unsigned type, uint64_t code, int group) {
    struct perf_event_attr a = {.size=sizeof(a), .type=type, .config=code, .disabled=group<0,
        .exclude_kernel=1, .exclude_hv=1, .read_format=PERF_FORMAT_GROUP |
        PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING};
    return syscall(SYS_perf_event_open,&a,0,-1,group,0);
}
static uint64_t ns(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC_RAW,&t);
    return (uint64_t)t.tv_sec*1000000000 + t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 7) return 2;
    unsigned id = strtoul(argv[1],0,10), n = strtoul(argv[2],0,10);
    uint32_t seed = strtoul(argv[3],0,10);
    if (id >= sizeof(fe_functions)/sizeof(fe_functions[0]) || !n || n > (1u<<27)) return 2;
    uint8_t *data = calloc(n,1);
    if (!data) return 2;
    inputs(data,n,seed ? seed : 1,!strcmp(argv[4],"correlated"));
    int sim = !strcmp(argv[6],"se");
    if (sim) {
#ifdef FE_M5
        m5_switch_cpu();
        uint64_t warm = fe_functions[id](n,data);
        m5_work_begin(0,0);
        uint64_t val = fe_functions[id](n,data);
        m5_work_end(0,0);
        printf("{\"value\":%" PRIu64 ",\"warm_value\":%" PRIu64 "}\n",val,warm);
        return warm != val;
#else
        return 2;
#endif
    }
    if (strcmp(argv[6],"native")) return 2;
    uint64_t warm = fe_functions[id](n,data);
    unsigned codes[] = {PERF_COUNT_HW_CPU_CYCLES,PERF_COUNT_HW_INSTRUCTIONS,
                        PERF_COUNT_HW_BRANCH_INSTRUCTIONS,PERF_COUNT_HW_BRANCH_MISSES};
    const char *names[]={"cycles","instructions","branches","branch_misses","return_misses"};
    int fds[5]={-1,-1,-1,-1,-1}, slot[5]={-1,-1,-1,-1,-1}, count=0;
    unsigned long long group[8]={0};
    for(int i=0;i<5;i++) {
        if(i && fds[0]<0) break;
        if(i==4 && !strcmp(argv[5],"-")) break;
        fds[i]=counter(i==4?PERF_TYPE_RAW:PERF_TYPE_HARDWARE,i==4?strtoull(argv[5],0,0):codes[i],i?fds[0]:-1);
        if(fds[i]>=0) slot[i]=count++;
    }
    int before=sched_getcpu(), active=fds[0]>=0 && !ioctl(fds[0],PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP);
    uint64_t begin=ns(), value=fe_functions[id](n,data), elapsed=ns()-begin;
    int complete=active && !ioctl(fds[0],PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)
        && read(fds[0],group,sizeof(group))==(ssize_t)((3+count)*sizeof(*group))
        && group[0]==(unsigned)count && group[2] && group[1]==group[2];
    printf("{\"cpu_before\":%d,\"cpu_after\":%d,\"elapsed_ns\":%" PRIu64 ",\"value\":%" PRIu64
           ",\"pmu_enabled_ns\":%llu,\"pmu_running_ns\":%llu",before,sched_getcpu(),elapsed,value,group[1],group[2]);
    for(int i=0;i<5;i++) {
        printf(",\"%s\":",names[i]);
        if(complete && slot[i]>=0) printf("%llu",group[3+slot[i]]); else printf("null");
        if(fds[i]>=0) close(fds[i]);
    }
    puts("}"); free(data);
    return warm!=value;
}
