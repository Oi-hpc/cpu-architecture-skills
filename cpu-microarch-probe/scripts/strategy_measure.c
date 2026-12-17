/* Single-thread, process-local, userspace-only Linux PMU measurement. */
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
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

typedef uint64_t (*kernel_fn)(uint64_t, const uint8_t *);
struct job {
    kernel_fn fn;
    uint64_t iterations, expected, work, sequence, targets, hints;
    const uint8_t *data;
    int mapping, line;
};
static uint32_t step(uint32_t *s) {
    *s ^= *s << 13; *s ^= *s >> 17; *s ^= *s << 5;
    return *s;
}
static uint64_t mix(uint64_t h, uint32_t x) { return (h ^ x) * UINT64_C(1099511628211); }
#include "strategy_table.h"
#ifndef TLB_RUN
static void shuffle(uint8_t *a, unsigned n, uint32_t *seed) {
    for (unsigned i=n-1; i; i--) {
        unsigned k=step(seed)%(i+1);
        uint8_t tmp=a[k]; a[k]=a[i]; a[i]=tmp;
    }
}
/* Each site has an exactly balanced period. All inputs read the same buffer length. */
static int prepare(struct job *j, unsigned id, const char *mode, unsigned sites, unsigned len,
                   unsigned choices, unsigned count, uint32_t seed) {
    static uint8_t *buf;
    static size_t cap;
    if (id>=sizeof(kernels)/sizeof(kernels[0]) || !sites || !count || count%sites) return 0;
    j->iterations=count/sites;
    j->work=count; j->fn=kernels[id];
    if (!strcmp(mode,"jump") || !strcmp(mode,"cond") || !strcmp(mode,"mix") ||
        !strcmp(mode,"linear") || !strcmp(mode,"nested") || !strcmp(mode,"flat")) {
        j->expected=j->iterations;
        return 1;
    }
    if (!len || j->iterations%len || (choices && len%choices)) return 0;
    size_t bytes=(size_t)count*(choices?2:1);
    if(bytes>cap) {
        free(buf); buf=NULL;
        if(posix_memalign((void **)&buf,4096,bytes)) return 0;
        cap=bytes;
    }
    j->data=buf;
    uint8_t *a=malloc(len), *b=malloc(len);
    if (!a || !b) return 0;
    uint32_t other=seed^0xb8e2451bu;
    int fixed=!strcmp(mode,"fixed"), cycle=!strcmp(mode,"cycle");
    /* Hold targets constant under both hint streams to estimate their own cost. */
    int clamp=!strncmp(mode,"fixed_",6);
    const char *stream=clamp?mode+6:mode;
    int linked=!strcmp(stream,"linked"), unrelated=!strcmp(stream,"unrelated");
    for(unsigned i=0; i<sites; i++) {
        for(unsigned r=0; r<len; r++) {
            if(choices) a[r]=fixed?0:r%choices;
            else if(!strcmp(mode,"zero")) a[r]=0;
            else if(!strcmp(mode,"phase")) a[r]=r&1;
            else if(!strcmp(mode,"blocks")) a[r]=r>=len/2;
            else a[r]=(r+i)&1;
            b[r]=a[r];
        }
        if(choices?(!fixed && !cycle):!strcmp(mode,"shuffle")) shuffle(a,len,&seed);
        if(unrelated) shuffle(b,len,&other);
        for(unsigned r=0; r<len; r++) {
            size_t k=(size_t)r*sites+i;
            if(choices) {
                buf[2*k]=clamp?0:a[r];
                buf[2*k+1]=linked?a[r]:(unrelated?b[r]:0);
            } else buf[k]=a[r];
        }
    }
    free(a); free(b);
    size_t unit=(size_t)len*sites*(choices?2:1);
    for(size_t pos=unit;pos<bytes;pos+=unit) memcpy(buf+pos,buf,unit);
    unsigned mask=choices>16?15:choices-1;
    for(size_t k=0;k<(size_t)len*sites;k++) {
        unsigned x=choices?buf[2*k]:buf[k], y=choices?buf[2*k+1]&mask:0;
        j->sequence=mix(j->sequence,(x<<8)|y); j->targets=mix(j->targets,x);
        j->hints=mix(j->hints,y);
        j->expected+=choices ? x+1+__builtin_popcount(y) : x;
    }
    j->expected*=j->iterations/len;
    return 1;
}
#else
#include "strategy_tlb.h"
#endif

#define MAX_EVENTS 10
static int fds[MAX_EVENTS], slots[MAX_EVENTS], errors[MAX_EVENTS], nfd, wanted;
static void counters(int argc, char **argv) {
    nfd=0;
    memset(errors,0,sizeof(errors));
    wanted=argc-1;
    if(wanted<1 || wanted>MAX_EVENTS) exit(2);
    for(int i=0;i<wanted;i++) {
        unsigned type; unsigned long long code;
        if(sscanf(argv[1+i],"%u:%llu",&type,&code)!=2) exit(2);
        struct perf_event_attr a={.size=sizeof(a),.type=type,.config=code,
            .disabled=nfd==0,.exclude_kernel=1,.exclude_hv=1,
            .read_format=PERF_FORMAT_GROUP|PERF_FORMAT_TOTAL_TIME_ENABLED|PERF_FORMAT_TOTAL_TIME_RUNNING};
        slots[i]=-1;
        if(i && !nfd) continue;
        int fd=syscall(SYS_perf_event_open,&a,0,-1,nfd?fds[0]:-1,0);
        if(fd<0) { errors[i]=errno; continue; }
        fds[nfd]=fd; slots[i]=nfd++;
    }
}
static uint64_t clock_ns(void) {
    struct timespec t;
    if(clock_gettime(CLOCK_MONOTONIC_RAW,&t)) abort();
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
int main(int argc,char **argv) {
    setvbuf(stdout,NULL,_IOLBF,0);
    unsigned id,sites,period,choices,count,warm,seed;
    char mode[40];
    while(scanf("%u %39s %u %u %u %u %u %u",&id,mode,&sites,&period,&choices,&count,&warm,&seed)==8) {
        struct job j={0};
        if(!prepare(&j,id,mode,sites,period,choices,count,seed)) return 3;
        if(!j.fn) { puts("{\"unsupported\":true}"); continue; }
        counters(argc,argv);
        for(unsigned i=0;i<warm;i++) if(j.fn(j.iterations,j.data)!=j.expected) return 4;
        uint64_t g[MAX_EVENTS+3]={0};
        struct rusage a,b;
        clock_ns(); getrusage(RUSAGE_THREAD,&b);
        int cpu=sched_getcpu();
        getrusage(RUSAGE_THREAD,&a);
        int active=nfd && !ioctl(fds[0],PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP)
            && !ioctl(fds[0],PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP);
        uint64_t start=clock_ns(), value=j.fn(j.iterations,j.data), ns=clock_ns()-start;
        if(active && ioctl(fds[0],PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)) return 5;
        getrusage(RUSAGE_THREAD,&b);
        int endcpu=sched_getcpu();
        if(value!=j.expected) return 6;
        int ok=active && read(fds[0],g,sizeof(g))==(ssize_t)((3+nfd)*sizeof(*g))
            && g[0]==(unsigned)nfd && g[2] && g[1]==g[2];
#ifdef TLB_RUN
        if(!verify_mapping(id)) return 7;
        value=1;  /* The returned pointer matched. Do not persist process addresses. */
#endif
        printf("{\"cpu\":[%d,%d],\"ns\":%"PRIu64",\"work\":%"PRIu64",\"value\":%"PRIu64
               ",\"sequence\":\"%016"PRIx64"\",\"targets\":\"%016"PRIx64"\",\"hints\":\"%016"PRIx64"\","
               "\"mapping\":%d,\"line\":%d,\"switches\":%ld,\"faults\":%ld,"
               "\"enabled\":%"PRIu64",\"running\":%"PRIu64",\"events\":[",
               cpu,endcpu,ns,j.work,value,j.sequence,j.targets,j.hints,j.mapping,j.line,
               b.ru_nvcsw-a.ru_nvcsw+b.ru_nivcsw-a.ru_nivcsw,
               b.ru_minflt-a.ru_minflt+b.ru_majflt-a.ru_majflt,g[1],g[2]);
        for(int i=0;i<wanted;i++) {
            if(i) putchar(',');
            if(ok && slots[i]>=0) printf("%"PRIu64,g[3+slots[i]]); else printf("null");
        }
        printf("],\"errno\":[");
        for(int i=0;i<wanted;i++) printf("%s%d",i?",":"",errors[i]);
        for(int i=0;i<nfd;i++) close(fds[i]);
        puts("]}");
    }
    return 0;
}
