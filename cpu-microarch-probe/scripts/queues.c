/* Linux user-mode counters. One persistent worker per working set. */
#define _GNU_SOURCE
#include <linux/perf_event.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include "cases.h"

static void fail(const char *op) { perror(op); exit(1); }
static unsigned long ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC_RAW,&t)) fail("clock");
    return t.tv_sec*1000000000ul+t.tv_nsec;
}
static unsigned *memory(size_t n) {
    unsigned *p=mmap(NULL,n,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    if (p==MAP_FAILED) fail("mmap");
    if (madvise(p,n,MADV_NOHUGEPAGE)) fail("MADV_NOHUGEPAGE");
    return p;
}
static int group(int argc,char **argv) {
    int leader=-1;
    for (int i=0;i<argc-1;i++) {
        struct perf_event_attr e = {
            .size=sizeof(e),.type=i<2 ? PERF_TYPE_HARDWARE : PERF_TYPE_RAW,
            .config=i==0 ? PERF_COUNT_HW_CPU_CYCLES : i==1 ? PERF_COUNT_HW_INSTRUCTIONS :
                         strtoul(argv[i+1],NULL,0),
            .read_format=PERF_FORMAT_GROUP|PERF_FORMAT_TOTAL_TIME_ENABLED|
                         PERF_FORMAT_TOTAL_TIME_RUNNING,
            .disabled=i==0,.exclude_kernel=1,.exclude_hv=1
        };
        int fd=syscall(SYS_perf_event_open,&e,0,-1,leader,0);
        if (fd<0) fail("perf_event_open");
        if (!i) leader=fd;
    }
    return leader;
}

int main(int argc,char **argv) {
    if (argc<3 || argc>9) return 2;
    size_t bytes=strtoul(argv[1],NULL,0)*1024ul;
    unsigned seed=strtoul(argv[2],NULL,0), n=bytes/64-2;
    if (bytes<8192 || bytes>(1ul<<30) || !seed) return 2;
    unsigned *a=memory(bytes), *b=memory(bytes), *order=memory(n*sizeof(unsigned));
    for (unsigned i=0;i<n;i++) {
        // Reserve offsets 0 and 64 (in words) for the two AsmGen heads.
        order[i]=(i+1+(i>=3))*16;
    }
    for (unsigned i=n-1;i;i--) {
        seed ^= seed<<13; seed ^= seed>>17; seed ^= seed<<5;
        unsigned j=seed%(i+1), tmp=order[i];
        order[i]=order[j]; order[j]=tmp;
    }
    for (size_t i=0;i<bytes/4;i++) b[i]=0x3f800000;
    int fd=group(argc,argv);
    unsigned idx, steps, last=0, count=0, pos=0;
    unsigned long data[12]={0}, enabled=0, running=0;
    (void)ns();
    while (scanf("%u%u",&idx,&steps)==2) {
        if (idx>=sizeof(run)/sizeof(run[0]) || !steps || steps>10000000) return 3;
        unsigned k=lanes[idx], stride=k?k:2, unroll=k?48/k:1;
        if (stride!=last) {
            count=n-n%stride;
            for (unsigned i=0;i<count;i++) a[order[i]]=order[(i+stride)%count];
            last=stride;
            pos=0;
        }
        unsigned head[24]={0};
        a[0]=order[pos]; a[64]=order[(pos+1)%count];
        for (unsigned i=0;i<stride;i++) head[i]=order[pos+i];
        fn test=run[idx];
        unsigned warm=k?8:64;
        test(warm,a,b,head);
        pos=(pos+stride*unroll*warm)%count;
        a[0]=order[pos]; a[64]=order[(pos+1)%count];
        // Precompute the expected heads as indices only. Do not fetch the endpoints.
        unsigned end=(pos+stride*unroll*steps)%count;
        puts("ready"); fflush(stdout);
        unsigned go;
        if (scanf("%u",&go)!=1 || go!=1) return 4;
        struct rusage r,s;
        if (getrusage(RUSAGE_THREAD,&r)) fail("rusage");
        int start=sched_getcpu();
        unsigned long t=ns();
        if (ioctl(fd,PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP) ||
            ioctl(fd,PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP)) fail("counter start");
        unsigned long value=test(steps,a,b,head);
        if (ioctl(fd,PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)) fail("counter stop");
        unsigned long dt=ns()-t;
        int finish=sched_getcpu();
        if (getrusage(RUSAGE_THREAD,&s)) fail("rusage");
        if (read(fd,data,sizeof(data))!=(ssize_t)((argc+2)*sizeof(*data)) ||
            data[0]!=(unsigned)(argc-1)) fail("counter read");
        if (!k) { head[0]=(unsigned)value; head[1]=(unsigned)(value>>32); end=(end+count-2)%count; }
        unsigned digest=1;
        for (unsigned i=0;i<stride;i++) {
            if (head[i]!=order[end+i]) {
                fprintf(stderr,"endpoint mismatch case %u lane %u\n",idx,i); return 5;
            }
            digest=33*digest+head[i];
        }
        pos=(end+stride)%count;
        printf("%d %d %ld %ld %lu %u",start,finish,
               s.ru_minflt+s.ru_majflt-r.ru_minflt-r.ru_majflt,
               s.ru_nvcsw+s.ru_nivcsw-r.ru_nvcsw-r.ru_nivcsw,dt,digest);
        /* RESET clears counts but leaves time_enabled and time_running cumulative. */
        printf(" %lu %lu",data[1]-enabled,data[2]-running);
        enabled=data[1]; running=data[2];
        for (int i=3;i<argc+2;i++) printf(" %lu",data[i]);
        puts(""); fflush(stdout);
    }
    return 0;
}
