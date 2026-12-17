/* Linux AArch64. Same load + indirect call count in compact and spread code. */
#define _GNU_SOURCE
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
#define M (1024ul*1024)
#define H (2*M)
#define MAXN 16384
typedef unsigned long ul;
typedef void (*stub)(void);
struct link { struct link *next; stub f; };
static void die(const char *s){ perror(s); exit(2); }
static unsigned char *reserve(ul bytes,int huge) {
    unsigned char *base=mmap(NULL,bytes+2*H,PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    if(base==MAP_FAILED) die("mmap");
    unsigned char *a=(void*)(((ul)base+H)&~(H-1));
    if(mprotect(a,bytes,PROT_READ|PROT_WRITE) ||
       madvise(a,bytes,huge?MADV_HUGEPAGE:MADV_NOHUGEPAGE)) die("mapping");
    return a;
}
static void verify(unsigned char *a,ul size,int huge) {
    FILE *f=fopen("/proc/self/smaps","r");
    if(!f) die("smaps");
    char line[512]; ul x,y,n; int match=0,ok=0;
    while(fgets(line,sizeof line,f)) {
        if(sscanf(line,"%lx-%lx",&x,&y)==2) match=(x==(ul)a && y-x==size);
        if(match && sscanf(line,"AnonHugePages: %lu kB",&n)==1)
            ok=(n*1024==(huge?size:0));
    }
    fclose(f);
    if(!ok){fprintf(stderr,"Unexpected huge-page coverage\n");exit(3);}
}
static ul ns(void) {
    struct timespec t;
    if(clock_gettime(CLOCK_MONOTONIC_RAW,&t)) die("timer");
    return t.tv_sec*1000000000ul+t.tv_nsec;
}
static int group(char **args) {
    int fd=-1;
    for(int i=0;i<6;i++){
        struct perf_event_attr a={.size=sizeof a,.type=i==0?PERF_TYPE_HARDWARE:(unsigned)atoi(args[0]),
            .config=i==0?(ul)i:strtoul(args[i],NULL,0),.disabled=!i,.exclude_kernel=1,.exclude_hv=1,
            .read_format=PERF_FORMAT_GROUP|PERF_FORMAT_TOTAL_TIME_ENABLED|PERF_FORMAT_TOTAL_TIME_RUNNING};
        int d=syscall(SYS_perf_event_open,&a,0,-1,fd,0);
        if(d<0) die("PMU");
        if(!i) fd=d;
    }
    return fd;
}
static __attribute__((noinline)) struct link *walk(struct link *a,unsigned k,int mode){
    if(mode) do { a->f(); a=a->next; } while(--k);
    else do { a=a->next; } while(--k);
    return a;
}
int main(int argc,char **argv){
    if(argc!=8 || sysconf(_SC_PAGESIZE)!=4096) return 2;
    int huge=atoi(argv[1]);
    ul pg=huge?H:4096, size=256*M;
    unsigned char *data=reserve(size,huge),*code=reserve(MAXN*4096ul,0);
    memset(data,1,size);
    for(unsigned i=0;i<MAXN;i++)
        *(uint32_t*)(code+4096ul*i+64*(i%64))=0xd65f03c0; /* ret */
    __builtin___clear_cache((char*)code,(char*)code+MAXN*4096ul);
    if(mprotect(code,MAXN*4096ul,PROT_READ|PROT_EXEC)) die("RX");
    verify(code,MAXN*4096ul,0);
    verify(data,size,huge);
    int fd=group(argv+2);
    puts("ready"); fflush(stdout);
    unsigned n,stride,mode,seed,t;
    struct link *p[MAXN];
    while(scanf("%u%u%u%u",&n,&stride,&mode,&seed)==4){
        if(!n||!stride||n>MAXN||mode>2||(n-1ul)*stride>=size/pg) return 3;
        for(unsigned j=0;j<n;j++){
            p[j]=(struct link*)(data+pg*j*stride+64*(j%64));
            p[j]->f=(stub)(mode==2?code+j*4096ul+64*(j%64):code);
        }
        for(unsigned j=n;j>1;j--){
            seed=seed*1664525u+1013904223u;
            unsigned z=((uint64_t)seed*j)>>32;
            struct link *tmp=p[z];p[z]=p[j-1];p[j-1]=tmp;
        }
        for(unsigned j=0;j<n;j++) p[j]->next=p[(j+1)%n];
        unsigned target=mode?16384:65536;
        unsigned steps=n*((target+n-1)/n);
        if(walk(p[0],steps,mode)!=p[0]) return 4;
        puts("warm");fflush(stdout);
        if(scanf("%u",&t)!=1 || t!=1) return 4;
        struct rusage a,b;ul pre[9],v[9];
        if(read(fd,pre,sizeof pre)!=sizeof pre||ioctl(fd,PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP)) die("reset");
        getrusage(RUSAGE_THREAD,&a);
        ul start=ns();
        if(ioctl(fd,PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP)) die("enable");
        struct link *end=walk(p[0],steps,mode);
        if(ioctl(fd,PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)) die("disable");
        ul span=ns()-start;
        getrusage(RUSAGE_THREAD,&b);
        if(end!=p[0]||read(fd,v,sizeof v)!=sizeof v||v[0]!=6) return 5;
        verify(data,size,huge);
        printf("%d %u %lu %ld %ld %lu %lu",sched_getcpu(),steps,span,
            b.ru_nvcsw+b.ru_nivcsw-a.ru_nvcsw-a.ru_nivcsw,
            b.ru_minflt+b.ru_majflt-a.ru_minflt-a.ru_majflt,v[1]-pre[1],v[2]-pre[2]);
        for(unsigned i=3;i<9;i++) printf(" %lu",v[i]);
        puts("");fflush(stdout);
    }
}
