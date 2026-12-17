/* Latency under bounded application traffic; one private buffer per worker.
 * Run via contrast_load.py with explicit, disjoint physical CPUs. */
#define _GNU_SOURCE
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

#define MAX 8
#define BYTES (32UL<<20)
#define LINES (BYTES/64)
#define STEPS (LINES/4)
typedef uint64_t vec __attribute__((vector_size(16)));
struct task {int cpu,id,mode,cs,faults; uint64_t duration,bytes;};
static pthread_barrier_t synced;
static _Atomic int stop;
static uint64_t ns(void){
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC_RAW,&t);
    return t.tv_sec*1000000000UL+t.tv_nsec;
}
static void *work(void *arg) {
    struct task *a=arg;
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(a->cpu,&set);
    assert(!sched_setaffinity(0,sizeof(set),&set));
    char *data=mmap(NULL,BYTES,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(data!=MAP_FAILED && !madvise(data,BYTES,MADV_NOHUGEPAGE));
    void **p=NULL, **end=NULL;
    if(!a->id) {
        unsigned *order=malloc(sizeof(unsigned)*LINES),s=8186;
        assert(order);
        for(unsigned i=0;i<LINES;i++) order[i]=i;
        for(unsigned i=LINES-1;i;i--) {
            s^=s<<13;s^=s>>17;s^=s<<5;
            unsigned k=s%(i+1),t=order[k];order[k]=order[i];order[i]=t;
        }
        for(unsigned i=0;i<LINES;i++)
            *(void**)(data+64*order[i])=data+64*order[(i+1)%LINES];
        p=(void**)(data+64*order[0]);end=(void**)(data+64*order[STEPS]);
        for(unsigned i=0;i<LINES;i++) p=(void**)*p;
        assert(p==(void**)(data+64*order[0]));
        free(order);
    } else {
        for(unsigned i=0;i<BYTES/8;i++) ((uint64_t*)data)[i]=(i+1)*0x9e3779b97f4a7c15ULL;
    }
    struct rusage b,c;
    getrusage(RUSAGE_THREAD,&c); (void)ns();
    pthread_barrier_wait(&synced);
    getrusage(RUSAGE_THREAD,&b);
    uint64_t before=ns();
    if(!a->id) {
        for(unsigned i=0;i<STEPS;i++) p=(void**)*p;
        __asm__ volatile(""::"r"(p):"memory");
        atomic_store(&stop,1);
        assert(p==end);
    } else {
        volatile vec *q=(volatile vec*)data;
        vec value={0x100adfe1,0x1dd14fc9};
        size_t off=0;
        while(!atomic_load(&stop)) {
            if(a->mode==0) {
                for(unsigned i=0;i<256;i+=4) {
                    (void)q[off+i]; (void)q[off+i+1]; (void)q[off+i+2]; (void)q[off+i+3];
                }
            } else {
                for(unsigned i=0;i<256;i+=4) {
                    q[off+i]=value; q[off+i+1]=value; q[off+i+2]=value; q[off+i+3]=value;
                }
                value+= (vec){1,3};
            }
            off=(off+256)%(BYTES/16);
            a->bytes+=4096;
        }
    }
    a->duration=ns()-before;
    getrusage(RUSAGE_THREAD,&c);
    a->cs=c.ru_nvcsw+c.ru_nivcsw-b.ru_nvcsw-b.ru_nivcsw;
    a->faults=c.ru_minflt+c.ru_majflt-b.ru_minflt-b.ru_majflt;
    assert(a->cpu==sched_getcpu());
    return NULL;
}

int main(int argc,char **argv){
    unsigned n=argc-2;
    if(n<1||n>MAX) return 1;
    struct task a[MAX]={0};
    pthread_t thread[MAX];
    assert(!pthread_barrier_init(&synced,NULL,n));
    for(unsigned i=0;i<n;i++) {
        int c=atoi(argv[2+i]);
        assert(c>=0&&c<CPU_SETSIZE);
        a[i]=(struct task){.cpu=c,.id=(int)i,.mode=atoi(argv[1])};
        assert(!pthread_create(&thread[i],NULL,work,a+i));
    }
    for(unsigned i=0;i<n;i++) {
        assert(!pthread_join(thread[i],NULL));
        printf("%d %lu %lu %d %d\n",a[i].cpu,a[i].duration,a[i].bytes,a[i].cs,a[i].faults);
    }
}
