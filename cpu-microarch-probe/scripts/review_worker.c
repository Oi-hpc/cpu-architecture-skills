/* Linux/AArch64. Two private buffers and two PMU groups, never sum CPU cycles.
 * The Python driver supplies a checked schedule on stdin. */
#define _GNU_SOURCE
#include <linux/perf_event.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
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
#include "review_cases.h"

static void fail(const char *s) { perror(s); exit(2); }
static unsigned long ns(void) {
    struct timespec tv;
    if(clock_gettime(CLOCK_MONOTONIC_RAW,&tv)) fail("clock");
    return tv.tv_sec*1000000000ul+tv.tv_nsec;
}
static int counters(int *member) {
    int lead=-1;
    for(int i=0;i<2;i++) {
        struct perf_event_attr attr={
            .type=PERF_TYPE_HARDWARE, .size=sizeof(attr),
            .config=i?PERF_COUNT_HW_INSTRUCTIONS:PERF_COUNT_HW_CPU_CYCLES,
            .read_format=PERF_FORMAT_GROUP|PERF_FORMAT_TOTAL_TIME_ENABLED|PERF_FORMAT_TOTAL_TIME_RUNNING,
            .disabled=!i,.exclude_kernel=1,.exclude_hv=1
        };
        int fd=syscall(SYS_perf_event_open,&attr,0,-1,lead,0);
        if(fd<0) fail("perf_event_open");
        if(!i) lead=fd; else *member=fd;
    }
    return lead;
}
struct worker {
    _Alignas(128) int cpu,fd,member;
    unsigned char *area;
    unsigned long counts[5],enabled,running,begin,end,units,nsw,nfault;
    unsigned index,reps,offset1,offset2,ring,duration_once,hold;
};
static _Atomic int ready,go,done,finished;
static void pin(struct worker *w) {
    cpu_set_t mask;
    CPU_ZERO(&mask);
    CPU_SET(w->cpu,&mask);
    if(sched_setaffinity(0,sizeof mask,&mask) || sched_getcpu()!=w->cpu) fail("pin");
    // The PMU time base belongs to this event group, not the worker slot.
    memset(w->counts,0,sizeof w->counts);
    w->fd=counters(&w->member);
    w->area=mmap(NULL,MAX_BYTES,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    if(w->area==MAP_FAILED || madvise(w->area,MAX_BYTES,MADV_NOHUGEPAGE)) fail("buffer");
    size_t bytes=w->reps ? footprint[w->index] : MAX_BYTES;
    for(size_t i=0;i<bytes/4;i++) ((uint32_t*)w->area)[i]=(i+37)*0x9e3779b9u;
}
static void prepare(struct worker *w) {
    if(w->ring) {
        unsigned n=w->ring/64,seed=31791;
        unsigned *order=malloc(n*sizeof *order);
        if(!order) fail("order");
        for(unsigned i=0;i<n;i++) order[i]=i*64;
        for(unsigned i=n-1;i;i--) {
            seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;
            unsigned j=seed%(i+1),t=order[j];order[j]=order[i];order[i]=t;
        }
        for(unsigned i=0;i<n;i++)
            *(unsigned*)(w->area+order[i])=order[(i+1)%n];
        free(order);
    }
    fn work=functions[w->index];
    if(work(w->reps,w->area+w->offset1,w->area+w->offset2) && w->ring) fail("bad chain warmup");
}
static void measure(struct worker *w) {
    struct rusage r,s;
    unsigned long olde=w->counts[1],oldr=w->counts[2];
    fn work=functions[w->index];
    unsigned char *a=w->area+w->offset1,*b=w->area+w->offset2;
    unsigned long v=0;
    w->units=0;
    getrusage(RUSAGE_THREAD,&r);
    if(ioctl(w->fd,PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP)) fail("reset");
    w->begin=ns();
    if(ioctl(w->fd,PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP)) fail("start");
    do {
        v|=work(w->reps,a,b);
        w->units++;
    } while(!w->duration_once && (w->hold ? !atomic_load(&finished) : ns()<w->begin+3000000ul));
    if(ioctl(w->fd,PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)) fail("stop");
    w->end=ns();
    getrusage(RUSAGE_THREAD,&s);
    if((w->ring && v) || sched_getcpu()!=w->cpu) fail("chain or cpu");
    if(read(w->fd,w->counts,sizeof w->counts)!=sizeof w->counts || w->counts[0]!=2) fail("PMU");
    w->enabled=w->counts[1]-olde;w->running=w->counts[2]-oldr;
    w->nsw=s.ru_nvcsw+s.ru_nivcsw-r.ru_nvcsw-r.ru_nivcsw;
    w->nfault=s.ru_majflt+s.ru_minflt-r.ru_majflt-r.ru_minflt;
}
static void *second(void *arg) {
    struct worker *w=arg;
    pin(w);
    prepare(w);
    atomic_store(&ready,1);
    while(!atomic_load(&go)) __asm__ volatile("yield");
    measure(w);
    atomic_store(&done,1);
    return NULL;
}
static void show(const struct worker *w) {
    printf(" %d %lu %lu %lu %lu %lu %lu %lu %lu %lu",w->cpu,w->begin,w->end,w->units,
           w->counts[3],w->counts[4],w->enabled,w->running,w->nsw,w->nfault);
}
int main(int argc,char **argv) {
    if(argc!=3) return 1;
    struct worker a={.cpu=atoi(argv[1])},b={.cpu=atoi(argv[2])};
    if(a.cpu<0 || b.cpu<0 || a.cpu>=CPU_SETSIZE || b.cpu>=CPU_SETSIZE || a.cpu==b.cpu) return 1;
    pin(&a);
    puts("ready");fflush(stdout);
    unsigned peer;
    while(scanf("%u%u%u%u%u%u%u%u%u",&a.index,&a.reps,&a.ring,&a.offset1,&a.offset2,
                &a.duration_once,&peer,&b.index,&b.reps)==9) {
        if(a.index>=NCASES || b.index>=NCASES || !a.reps || a.offset1>63 || a.offset2>63 ||
           a.ring>MAX_BYTES || (a.ring && (a.offset1 || a.ring%64)) || (peer && !b.reps)) return 3;
        prepare(&a);
        pthread_t tid;
        if(peer) {
            atomic_store(&finished,0);
            b.hold=peer==1;
            atomic_store(&ready,0);atomic_store(&go,0);atomic_store(&done,0);
            b.ring=peer==2?a.ring:0;
            if(pthread_create(&tid,NULL,second,&b)) fail("pthread");
            while(!atomic_load(&ready)) __asm__ volatile("yield");
        }
        puts("warm");fflush(stdout);
        unsigned start;
        if(scanf("%u",&start)!=1 || start!=1) return 4;
        if(peer) atomic_store(&go,1);
        measure(&a);
        if(peer) {
            atomic_store(&finished,1);
            while(!atomic_load(&done)) __asm__ volatile("yield");
            if(pthread_join(tid,NULL)) fail("join");
            close(b.member);close(b.fd);
            munmap(b.area,MAX_BYTES);
        }
        show(&a);if(peer) show(&b);
        puts("");fflush(stdout);
    }
    return 0;
}
