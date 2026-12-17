/* Linux AArch64/x86-64. Static binaries built with GEM5_FS also run as gem5 init.
 * All tested addresses are private, anonymous mappings of this process. */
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
#include <assert.h>

typedef uint64_t U;
#define FN __attribute__((noinline,noclone))
#define REP2(X) X X
#define REP4(X) REP2(X) REP2(X)
#define REP8(X) REP4(X) REP4(X)
#define REP16(X) REP8(X) REP8(X)
#define BARRIER() __asm__ volatile("" ::: "memory")
struct spec { unsigned type, n, k, mode, laps, seed; };
struct job {
    struct spec s;
    unsigned char *data, *aux;
    size_t size;
    void *first[8];
    U hash, expected, work, ticks;
};
static unsigned rnd(unsigned *s) {
    *s ^= *s<<13; *s ^= *s>>17; *s ^= *s<<5; return *s;
}
static void permutation(unsigned *a, unsigned n, unsigned seed) {
    for(unsigned i=0;i<n;i++) a[i]=i;
    for(unsigned i=n-1;i;i--) {
        unsigned j=rnd(&seed)%(i+1), t=a[i]; a[i]=a[j]; a[j]=t;
    }
}
static void hash(struct job *j, U v) { j->hash=(j->hash^v)*1099511628211ULL; }
static unsigned char *arena(size_t n) {
    void *p=mmap(NULL,n,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(p!=MAP_FAILED && !madvise(p,n,MADV_NOHUGEPAGE));
    return p;
}
/* Same total lines and loads, 16 loads per loop. Modes 2/3 visit the
 * second line of the same page immediately or half a permutation later. */
static void ring(struct job *j) {
    unsigned n=j->s.n,k=j->s.k,m=j->s.mode, mult=(m==1?4:1), dbl=m>=2;
    assert(k && k<=8 && !(k&(k-1)) && n%16==0 && (!dbl || k==2));
    unsigned *p=malloc(sizeof(unsigned)*n); assert(p);
    permutation(p,n,j->s.seed);
    j->size=(size_t)n*mult*4096;
    j->data=arena(j->size);
    for(unsigned i=0;i<n;i++) *(volatile unsigned char *)(j->data+(size_t)i*mult*4096)=0;
    for(unsigned a=0;a<k;a++) {
        unsigned len=dbl?n:n/k;
        void **prev=&j->first[a];
        for(unsigned t=0;t<len;t++) {
            unsigned id=p[dbl?(t+(m==3?a*n/2:0))%n:t*k+a];
            unsigned line=(37*id+id/64+(dbl?a*27:0))%64;
            U off=(U)id*mult*4096+line*64;
            hash(j,off); *prev=j->data+off; prev=(void**)*prev;
        }
        *prev=j->first[a];
    }
    j->work=(U)n*(1+dbl)*j->s.laps;
    free(p);
}
#define L1 "ldr %0,[%0]\n"
#define L2 L1 "ldr %1,[%1]\n"
#define L4 L2 "ldr %2,[%2]\nldr %3,[%3]\n"
#define L8 L4 "ldr %4,[%4]\nldr %5,[%5]\nldr %6,[%6]\nldr %7,[%7]\n"
#ifdef __x86_64__
#undef L1
#undef L2
#undef L4
#undef L8
#define L1 "mov (%0),%0\n"
#define L2 L1 "mov (%1),%1\n"
#define L4 L2 "mov (%2),%2\nmov (%3),%3\n"
#define L8 L4 "mov (%4),%4\nmov (%5),%5\nmov (%6),%6\nmov (%7),%7\n"
#endif
#define O1 "+&r"(a)
#define O2 O1,"+&r"(b)
#define O4 O2,"+&r"(c),"+&r"(d)
#define O8 O4,"+&r"(e),"+&r"(f),"+&r"(g),"+&r"(h)
static FN U chase(struct job *j) {
    void **p=j->first;
    void *a=p[0], *b=p[1], *c=p[2], *d=p[3], *e=p[4], *f=p[5], *g=p[6], *h=p[7];
    U i=j->work/16;
    switch(j->s.k) {
        case 1: do { __asm__ volatile(REP16(L1):O1::"memory"); } while(--i); break;
        case 2: do { __asm__ volatile(REP8(L2):O2::"memory"); } while(--i); break;
        case 4: do { __asm__ volatile(REP4(L4):O4::"memory"); } while(--i); break;
        case 8: do { __asm__ volatile(REP2(L8):O8::"memory"); } while(--i); break;
    }
    return (a!=p[0])|(b!=p[1])|(c!=p[2])|(d!=p[3])|(e!=p[4])|(f!=p[5])|(g!=p[6])|(h!=p[7]);
}
/* Two binaries, only the branch operand changes. In both, the same 12
 * dependent adds are live, preserving the low bit. Keep inputs L1D-hot. */
#ifndef LATE
#define LATE 0
#endif
static void outcomes(struct job *j) {
    unsigned n=j->s.n;
    j->data=arena(j->size=n);
    unsigned *p=malloc(sizeof(unsigned)*n); assert(p);
    permutation(p,n,j->s.seed);
    for(unsigned i=0;i<n;i++) {
        unsigned char v=(j->s.mode?p[i]:i)&1;
        j->data[i]=v; hash(j,v);
    }
    j->work=(U)n*j->s.laps; j->expected=j->work*25;
    free(p);
}
#if defined(__aarch64__)
#define ONE_ADD "add x11,x11,#2\n"
#if LATE
#define PRED "tbz x11,#0,2f\n"
#else
#define PRED "tbz x10,#0,2f\n"
#endif
#define BITER "ldrb w10,[%[p]],#1\nmov x11,x10\n" REP8(ONE_ADD) REP4(ONE_ADD) PRED \
              "add %[v],%[v],#1\n2: add %[v],%[v],x11\n"
#elif defined(__x86_64__)
#define ONE_ADD "add $2,%%r11\n"
#if LATE
#define PRED "test $1,%%r11d\n"
#else
#define PRED "test $1,%%r10d\n"
#endif
#define BITER "movzbl (%[p]),%%r10d\ninc %[p]\nmov %%r10,%%r11\n" REP8(ONE_ADD) REP4(ONE_ADD) PRED \
              "jz 2f\ninc %[v]\n2: add %%r11,%[v]\n"
#else
#error Unsupported CPU
#endif
static FN U direction(struct job *j) {
    U v=0;
    for(unsigned r=0;r<j->s.laps;r++) {
        const unsigned char *p=j->data;
        unsigned n=j->s.n;
        do {
#if defined(__aarch64__)
            __asm__ volatile(BITER : [p]"+&r"(p),[v]"+&r"(v)::"x10","x11","cc","memory");
#else
            __asm__ volatile(BITER : [p]"+&r"(p),[v]"+&r"(v)::"r10","r11","cc","memory");
#endif
        } while(--n);
    }
    return v;
}

#ifdef EXTRA
#include "contrast_extra.h"
#endif
static void prepare(struct job *j,struct spec s) {
    assert(s.n>0 && s.n<=1u<<24 && s.laps>0 && s.laps<=65536 && s.seed>0);
    *j=(struct job){.s=s};
    switch(s.type) {
        case 0: ring(j);break;
        case 1: outcomes(j);break;
#ifdef EXTRA
        default: extra_setup(j); break;
#else
        default: abort();
#endif
    }
}
static FN U run(struct job *j) {
    if(!j->s.type) return chase(j);
    if(j->s.type==1) return direction(j);
#ifdef EXTRA
    return extra_run(j);
#else
    abort();
#endif
}
#ifdef GEM5_FS
#include "jobs.h"
extern void m5_switch_cpu(void),m5_work_begin(U,U),m5_work_end(U,U),m5_exit(U),m5_fail(U,U);
extern U m5_write_file(void *,U,U,const char *);
static void guest(void) {
    static struct job j[sizeof(panel)/sizeof(panel[0])];
    static char log[16384]; unsigned len=0;
    for(unsigned i=0;i<sizeof(panel)/sizeof(panel[0]);i++) prepare(j+i,panel[i]);
    m5_switch_cpu();
    for(unsigned i=0;i<sizeof(panel)/sizeof(panel[0]);i++) {
        if(run(j+i)!=j[i].expected) m5_fail(0,30);
        m5_work_begin(0,0);
        U got=run(j+i);
        m5_work_end(0,0);
        if(got!=j[i].expected) m5_fail(0,31);
#ifdef EXTRA
        verify(j+i);
#endif
        len+=snprintf(log+len,sizeof(log)-len,"%u %"PRIu64" %"PRIu64" %"PRIu64"\n",
                      i,j[i].work,j[i].hash,got);
        if(j[i].s.type==3) len+=snprintf(log+len,sizeof(log)-len,"ticks %"PRIu64"\n",j[i].ticks);
        assert(len<sizeof(log)-32);
    }
    len+=snprintf(log+len,sizeof(log)-len,"RING_OK\n");
    if(m5_write_file(log,len,0,"rings.log")!=len) m5_fail(0,32);
    m5_exit(0);
    for(;;) pause();
}
#endif
static int fd[8],nf;
static void event(unsigned type,U config) {
    struct perf_event_attr a={.type=type,.size=sizeof(a),.config=config,.disabled=1,
        .exclude_kernel=1,.exclude_hv=1,.read_format=PERF_FORMAT_GROUP|
          PERF_FORMAT_TOTAL_TIME_ENABLED|PERF_FORMAT_TOTAL_TIME_RUNNING};
    assert(nf<8);
    int f=syscall(SYS_perf_event_open,&a,0,-1,nf?fd[0]:-1,0);
    if(f<0){perror("perf_event_open");exit(2);} fd[nf++]=f;
}
static U now(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC_RAW,&t);
    return t.tv_sec*1000000000ULL+t.tv_nsec;
}
static void native(struct job *j) {
    struct rusage a,b;
    U ticks[11]={0};
    if(run(j)!=j->expected) abort();
    puts("ready"); fflush(stdout);
    unsigned ok; if(scanf("%u",&ok)!=1 || ok!=1) exit(3);
    int cpu=sched_getcpu();
    /* Fault in vDSO / libc bindings and both result buffers before the ROI. */
    (void)now();
    getrusage(RUSAGE_THREAD,&b);
    if(ioctl(fd[0],PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP)) abort();
    getrusage(RUSAGE_THREAD,&a);
    U t=now();
    if(ioctl(fd[0],PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP)) abort();
    U got=run(j);
    if(ioctl(fd[0],PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)) abort();
    U dt=now()-t;
    getrusage(RUSAGE_THREAD,&b);
    if(read(fd[0],ticks,sizeof(ticks))!=(ssize_t)((3+nf)*8) || ticks[0]!=(U)nf || got!=j->expected) abort();
    printf("%d %d %ld %ld %"PRIu64" %"PRIu64" %"PRIu64" %"PRIu64,cpu,sched_getcpu(),
           b.ru_minflt-a.ru_minflt+b.ru_majflt-a.ru_majflt,b.ru_nivcsw-a.ru_nivcsw+b.ru_nvcsw-a.ru_nvcsw,
           dt,j->work,j->hash,got);
    for(int i=1;i<nf+3;i++) printf(" %"PRIu64,ticks[i]);
    if(j->s.type==3 || j->s.type==5 || j->s.type==7) printf(" %"PRIu64,j->ticks);
    puts(""); fflush(stdout);
#ifdef EXTRA
    verify(j);
#endif
}
int main(int argc,char **argv) {
#ifdef GEM5_FS
    if(getpid()==1) guest();
#endif
    if(argc<7 || getpagesize()!=4096) return 1;
    struct spec s={0};
    unsigned *v[]={&s.type,&s.n,&s.k,&s.mode,&s.laps,&s.seed};
    for(int i=0;i<6;i++) *v[i]=strtoul(argv[i+1],NULL,0);
    struct job j;
    prepare(&j,s);
    event(PERF_TYPE_HARDWARE,PERF_COUNT_HW_CPU_CYCLES);
    event(PERF_TYPE_HARDWARE,PERF_COUNT_HW_INSTRUCTIONS);
    for(int i=7;i<argc;i++) {
        if(!strcmp(argv[i],"branches")) event(PERF_TYPE_HARDWARE,PERF_COUNT_HW_BRANCH_INSTRUCTIONS);
        else if(!strcmp(argv[i],"misses")) event(PERF_TYPE_HARDWARE,PERF_COUNT_HW_BRANCH_MISSES);
        else event(PERF_TYPE_RAW,strtoull(argv[i],NULL,0));
    }
    native(&j);return 0;
}
