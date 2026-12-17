/* Counter companion. The uninstrumented upstream executable is run separately. */
#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <linux/perf_event.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

typedef uint64_t (*loop)(uint64_t, void *, uint32_t);
#include "loops.h"

enum { N = 4 };
static int fd[N];
/* A snapshot while training may be hundreds of ms away from the short
 * timed loop. Bracket only the final four warmup laps + the measurement
 * when the controller requests a second, tighter sibling guard. */
static uint64_t peer_time(int peer) {
    if (peer<0) return 0;
    FILE *f=fopen("/proc/schedstat","r");
    if (!f) {perror("schedstat");exit(9);}
    char line[2048];
    unsigned cpu;
    uint64_t ns;
    while (fgets(line,sizeof(line),f)) {
        if (sscanf(line,"cpu%u %*u %*u %*u %*u %*u %*u %" SCNu64,&cpu,&ns)==2
            && cpu==(unsigned)peer) {
            fclose(f);
            return ns;
        }
    }
    exit(9);
}
static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &t)) abort();
    return t.tv_sec * UINT64_C(1000000000) + t.tv_nsec;
}
static uint64_t hash(uint64_t h, unsigned b) {
    return (h ^ b) * UINT64_C(1099511628211);
}
static void count(int start) {
    if (ioctl(fd[0], start ? PERF_EVENT_IOC_ENABLE : PERF_EVENT_IOC_DISABLE,
              PERF_IOC_FLAG_GROUP)) { perror("ioctl"); exit(3); }
}

int main(int argc, char **argv) {
    if (argc != N+1) return 2;
    const char *setting=getenv("BRANCHHIST_PEER");
    int peer=setting ? atoi(setting) : -1;
    for (int i=0;i<N;++i) {
        unsigned type, code;
        if (sscanf(argv[1+i],"%u:%u",&type,&code)!=2) return 2;
        struct perf_event_attr attr = {.size=sizeof(attr),.type=type,.config=code,
            .disabled=i==0,.exclude_kernel=1,.exclude_hv=1,
            .read_format=PERF_FORMAT_GROUP|PERF_FORMAT_TOTAL_TIME_ENABLED|PERF_FORMAT_TOTAL_TIME_RUNNING};
        fd[i]=syscall(SYS_perf_event_open,&attr,0,-1,i ? fd[0] : -1,0);
        if (fd[i]<0) {perror("perf_event_open");return 3;}
    }
    setvbuf(stdout,NULL,_IOLBF,0);
    uint64_t prev[3+N]={0};
    unsigned id,p,seed,warm,laps,mode;
    while (scanf("%u%u%u%u%u%u",&id,&p,&seed,&warm,&laps,&mode)==6) {
        if (id>=sizeof(loops)/sizeof(loops[0]) || !p || !laps || mode>4) return 4;
        unsigned n=sites[id];
        uint32_t **a=calloc(n,sizeof(*a));
        uint64_t zeros=0,h=0;
        srand(seed);
        for (unsigned j=0;j<n;j++) {
            a[j]=malloc(sizeof(uint32_t)*p);
            if (!a[j]) return 4;
            for (unsigned k=0;k<p;k++) {
                a[j][k]=(mode==0 || mode==4) ? rand()%2 : (mode==1) ? 0 : k>=p/2;
            }
            if (mode==2) {
                for (unsigned k=p-1;k>0;k--) {
                    unsigned r=rand()%(k+1);
                    uint32_t t=a[j][k]; a[j][k]=a[j][r]; a[j][r]=t;
                }
            }
            for (unsigned k=0;k<p;k++) {
                zeros+=!a[j][k];
                h=hash(h,a[j][k]);
            }
        }
        /* Change which outcome stream goes to which PC, preserving load addresses. */
        if (mode==4) {
            for (unsigned j=0;j<n/2;j++) for (unsigned k=0;k<p;k++) {
                uint32_t t=a[j][k];
                a[j][k]=a[n-1-j][k];
                a[n-1-j][k]=t;
            }
        }
        uint64_t actual=0;
        for (unsigned j=0;j<n;j++)
            for (unsigned k=0;k<p;k++) actual=hash(actual,a[j][k]);
        /* The compact CBZ kernel skips the add on zero. Complement to match CBNZ outcomes. */
        uint8_t *b=NULL;
        if (compact[id]) {
            size_t size=(size_t)n*p;
            b=malloc(size*(warm>laps?warm:laps));
            if (!b) return 4;
            for (unsigned k=0;k<p;k++)
                for (unsigned j=0;j<n;j++) b[(size_t)k*n+j]=!a[j][k];
            for (unsigned i=1;i<(warm>laps?warm:laps);i++) memcpy(b+size*i,b,size);
        }
        void *input=b ? (void *)b : (void *)a;
        loop f=loops[id];
        struct rusage begin,end;
        getrusage(RUSAGE_THREAD,&begin); now();
        int cpu=sched_getcpu();
        if (ioctl(fd[0],PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP)) return 5;
        unsigned early=peer>=0 && warm>4 ? warm-4 : 0;
        if (early && f((uint64_t)early*p,input,p)!=zeros*early) return 6;
        uint64_t peer_start=peer_time(peer);
        /* For the linear compact input repeat from offset zero, as every lap is identical. */
        if (warm && f((uint64_t)(warm-early)*p,input,p)!=zeros*(warm-early)) return 6;
        getrusage(RUSAGE_THREAD,&begin);
        count(1);
        uint64_t start=now(),check=f((uint64_t)laps*p,input,p),elapsed=now()-start;
        count(0);
        getrusage(RUSAGE_THREAD,&end);
        int cpu2=sched_getcpu();
        uint64_t peer_end=peer_time(peer);
        if (check!=zeros*laps) return 7;
        uint64_t val[3+N];
        if (read(fd[0],val,sizeof(val))!=sizeof(val) || val[0]!=N) return 8;
        printf("%d %d %lu %lu %lu %lu %ld %ld %lu %lu",cpu,cpu2,elapsed,zeros,h,check,
               end.ru_nvcsw+end.ru_nivcsw-begin.ru_nvcsw-begin.ru_nivcsw,
               end.ru_minflt+end.ru_majflt-begin.ru_minflt-begin.ru_majflt,
               val[1]-prev[1],val[2]-prev[2]);
        for (int i=0;i<N;i++) printf(" %lu",val[3+i]);
        if (peer>=0) printf(" %lu",peer_end-peer_start);
        printf(" %lu",actual);
        puts("");
        memcpy(prev,val,sizeof(val));
        free(b);
        for (unsigned j=0;j<n;j++) free(a[j]);
        free(a);
    }
    return 0;
}
