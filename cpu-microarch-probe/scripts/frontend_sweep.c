/* User-space frontend probes. Native Linux/AArch64, private RW then RX pages. */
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
#define MAXN 65536
typedef unsigned long ul;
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

/* Every indirect target executes just RET. The 512 addresses fit in 4 KiB. */
#define STRING_INNER(x) #x
#define STRINGIFY(x) STRING_INNER(x)
#ifndef LOOP_PAGES
#define LOOP_PAGES 0
#endif
extern void visit(ul, void **, ul);
asm(".text\n.if " STRINGIFY(LOOP_PAGES) "\n.space 4096*" STRINGIFY(LOOP_PAGES) "\n.endif\n"
    ".p2align 6\nvisit:\nmov x9,x30\nmov x3,x1\n"
    "1: mov x1,x3\nmov x4,x2\n2: ldr x8,[x1],#8\nblr x8\n"
    "subs x4,x4,#1\nb.ne 2b\nsubs x0,x0,#1\nb.ne 1b\nret x9\n");

static unsigned rnd(unsigned *seed) {
    return *seed=*seed*1664525u+1013904223u;
}
static void permute(void **p,unsigned n,unsigned seed) {
    for(unsigned j=n;j>1;j--) {
        unsigned z=((ul)rnd(&seed)*j)>>32;
        void *tmp=p[z];p[z]=p[j-1];p[j-1]=tmp;
    }
}
static void branch(uint32_t *p,uint32_t *q) {
    long d=q-p;
    if(d<-(1L<<25)||d>=(1L<<25)) exit(4);
    *p=0x14000000|(d&0x3ffffff);
}
static void sync_word(void *p) {
    __builtin___clear_cache((char *)p,(char *)p+4);
}
#define NOP 0xd503201fu
#define RET 0xd65f03c0u
static void **addr;
static unsigned char bits[65536];
static ul rounds,sites,expect,answer;
static int indirect,direction;
static void *entry;
static void checksum(void) {
    if(indirect) visit(rounds,addr,sites);
    else if(direction) {
        ul result=((ul(*)(ul,unsigned char *))entry)(rounds,bits);
        if(result!=answer) {fprintf(stderr,"checksum %lu != %lu\n",result,answer);exit(5);}
    } else ((void(*)(ul))entry)(rounds);
}

/* A, optional B, fixed-size gap, C. Balanced directions for every branch.
 * Input bytes stay identical between gap lengths. The last executed slots
 * contain the fillers so that A and C never move within a layout. */
static void history(uint32_t *p,unsigned gap,unsigned mode,unsigned relation,unsigned seed) {
    if(gap>512||mode>4||relation>7) exit(6);
    rounds=16384; sites=1;
    int two=relation>=2&&relation<=5;
    int pad=relation>=6;
    for(unsigned i=0;i<rounds;i++) bits[i]=i&7;
    for(unsigned i=rounds;i>1;i--) {
        unsigned j=((ul)rnd(&seed)*i)>>32;
        unsigned t=bits[j];bits[j]=bits[i-1];bits[i-1]=t;
    }
    for(unsigned i=0;i<rounds;i++) {
        unsigned a=bits[i]&1,b=bits[i]>>1&1,c=bits[i]>>2;
        if(relation==1||relation==3||relation==7) c=a;
        if(relation==4) c=b;
        if(relation==5) c=a^b;
        bits[i]=a|(b<<1)|(c<<2);
    }
    entry=p;
    *p++=0xd2800003; /* mov x3,#0 */
    uint32_t *loop=p;
    *p++=0x38401422; /* ldrb w2,[x1],#1 */
    *p++=0x36000042; *p++=0x91000463; /* tbz w2,#0,+8 ; add x3,x3,#1 */
    if(pad) { *p++=NOP; *p++=NOP; }
    if(two) { *p++=0x36080042; *p++=0x91000463; }
    for(unsigned i=0;i<512;i++) {
        unsigned op[]={NOP,0x14000002,0x3400005f,0x3500005f,0x14000001};
        *p++=i<512-gap?NOP:op[mode]; *p++=NOP;
    }
    *p++=0x36100042; *p++=0x91000463;
    *p++=0xf1000400;
    *p=0x54000001|(((loop-p)&0x7ffff)<<5); p++;
    *p++=0xaa0303e0; *p++=RET;
    __builtin___clear_cache((char*)entry,(char*)p);
    answer=rounds*(2+two)/2;
    expect=3+rounds*(1+2+two+2*pad+1024+2-((mode==1||mode==2)?gap:0))+answer;
}

static void prepare(unsigned char *base,ul size,unsigned kind,unsigned n,unsigned pitch,
                    unsigned offset,unsigned option,unsigned seed) {
    if(!n||n>MAXN||kind>10||offset>255*4096u||offset%4||option>7) exit(6);
    unsigned char *code=base+offset;
    indirect=kind==0||kind==1;
    direction=kind==7;
    if(direction) {history((uint32_t*)code,n-1,pitch,option,seed);return;}
    int spread=kind<=2;
    sites=(kind==0||kind==2)?512:n;
    if(pitch<4||pitch%4||(spread&&(pitch<4096||n<(sites+63)/64||n>sites))) exit(6);
    ul span=(ul)n*pitch;
    if(offset+span+32>size||(!indirect&&span>=128*M)) exit(6);
    for(unsigned i=0;i<sites;i++) {
        ul pos=(ul)(i%n)*pitch;
        if(spread) pos+=64*((17*(i%n)+i/n)%64);
        if(kind==6) {
            if(pitch<4096) exit(6);
            pos+=64*((17*i)%64);
        }
        if(kind==9) {
            if(pitch<64||pitch%64) exit(6);
            pos+=64*((17*i)%(pitch>=4096?64:pitch/64));
        }
        if(kind==10) {
            /* Keep one 48 B block per four targets. Change PC low bits only. */
            static const unsigned within[][4]={
                {0,12,24,36},{0,8,24,32},{0,8,20,36},{0,16,24,40}};
            if(option>3||pitch!=12||n%4) exit(6);
            pos=(i/4)*48+within[option][i%4];
        }
        addr[i]=code+pos;
    }
    if(spread||kind==4||kind==6||kind>=8||(kind==3&&option)) permute(addr,sites,seed);
    rounds=(65536+sites-1)/sites;
    if(indirect) {
        for(unsigned i=0;i<sites;i++) {*(uint32_t*)addr[i]=RET;sync_word(addr[i]);}
        expect=rounds*(5*sites+4)+3;
        return;
    }
    uint32_t *tail=(uint32_t*)(code+(kind==2?4:span));
    entry=addr[0];
    if(kind==8||kind==9) {
        /* Loop in the final site. No extra branch or line at the next stride. */
        if(pitch<64||span>=M) exit(6);
        for(unsigned i=0;i+1<sites;i++) {
            branch(addr[i],addr[i+1]); sync_word(addr[i]);
        }
        tail=addr[sites-1];
        tail[0]=0xf1000400;
        tail[1]=0x54000001|((((uint32_t*)entry-(tail+1))&0x7ffff)<<5);
        tail[2]=RET;
        __builtin___clear_cache((char*)tail,(char*)(tail+3));
        expect=rounds*(sites+1)+1;
        return;
    }
    if(kind==5) {
        for(uint32_t *p=(uint32_t*)code;p<tail;p++) *p=NOP;
        __builtin___clear_cache((char*)code,(char*)tail);
        expect=rounds*(span/4+3)+1;
    } else {
        for(unsigned i=0;i<sites;i++) {
            branch(addr[i],i+1==sites?tail:addr[i+1]); sync_word(addr[i]);
        }
        expect=rounds*(sites+3)+1;
    }
    tail[0]=0xf1000400; tail[1]=0x54000040;
    branch(tail+2,entry); tail[3]=RET;
    __builtin___clear_cache((char*)tail,(char*)(tail+4));
}

int main(int argc,char **argv) {
    if(argc!=9||sysconf(_SC_PAGESIZE)!=4096) return 2;
    int huge=atoi(argv[1]); ul size=strtoul(argv[2],NULL,10);
    if(!size||size>1024*M||size%H) return 2;
    unsigned char *code=reserve(size,huge);
    memset(code,0,size);
    addr=aligned_alloc(4096,MAXN*sizeof(void*));
    if(!addr) die("address table");
    memset(addr,1,MAXN*sizeof(void*));
    verify(code,size,huge);
    int fd=group(argv+3);
    printf("ready %lu %lu\n",(ul)code,(ul)visit);fflush(stdout);
    unsigned kind,n,pitch,offset,option,seed,t;
    while(scanf("%u%u%u%u%u%u",&kind,&n,&pitch,&offset,&option,&seed)==6) {
        if(mprotect(code,size,PROT_READ|PROT_WRITE)) die("RW");
        prepare(code,size,kind,n,pitch,offset,option,seed);
        if(mprotect(code,size,PROT_READ|PROT_EXEC)) die("RX");
        verify(code,size,huge);
        checksum();
        puts("warm");fflush(stdout);
        if(scanf("%u",&t)!=1||t!=1) return 4;
        struct rusage a,b;ul pre[9],v[9];
        if(read(fd,pre,sizeof pre)!=sizeof pre||ioctl(fd,PERF_EVENT_IOC_RESET,PERF_IOC_FLAG_GROUP)) die("reset");
        checksum();
        getrusage(RUSAGE_THREAD,&a);
        ul start=ns();
        if(ioctl(fd,PERF_EVENT_IOC_ENABLE,PERF_IOC_FLAG_GROUP)) die("enable");
        checksum();
        if(ioctl(fd,PERF_EVENT_IOC_DISABLE,PERF_IOC_FLAG_GROUP)) die("disable");
        ul span=ns()-start;
        getrusage(RUSAGE_THREAD,&b);
        if(read(fd,v,sizeof v)!=sizeof v||v[0]!=6) return 5;
        verify(code,size,huge);
        printf("%d %lu %lu %lu %ld %ld %lu %lu",sched_getcpu(),rounds*sites,expect,span,
            b.ru_nvcsw+b.ru_nivcsw-a.ru_nvcsw-a.ru_nivcsw,
            b.ru_minflt+b.ru_majflt-a.ru_minflt-a.ru_majflt,v[1]-pre[1],v[2]-pre[2]);
        for(unsigned i=3;i<9;i++) printf(" %lu",v[i]);
        puts("");fflush(stdout);
    }
}
