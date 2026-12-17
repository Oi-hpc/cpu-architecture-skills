/* Private anonymous buffers only. No global VM settings or physical frame access. */
#define BASE_PAGE 4096u
#define HUGE_PAGE (2u<<20)
#define LINE 64u
struct area { uint8_t *ptr; int state; size_t bytes; };
static struct area areas[3];

/* The 2 MiB-aligned active region is fenced by inaccessible pages. */
static long huge_bytes(uint8_t *p, size_t bytes) {
    FILE *f=fopen("/proc/self/smaps","r");
    if(!f) return -1;
    char buf[512]; unsigned long lo,hi,kb;
    long res=-1; int inside=0;
    while(fgets(buf,sizeof(buf),f)) {
        if(sscanf(buf,"%lx-%lx",&lo,&hi)==2)
            inside=(lo==(uintptr_t)p && hi==lo+bytes);
        if(inside && sscanf(buf,"AnonHugePages: %lu kB",&kb)==1) {
            res=1024*kb; break;
        }
    }
    fclose(f);
    return res;
}

static int init_area(struct area *a, unsigned kind) {
    a->state=-1;
    a->bytes=(((size_t)MAX_PAGES*4*BASE_PAGE+HUGE_PAGE-1)/HUGE_PAGE)*HUGE_PAGE;
    uint8_t *p=mmap(NULL,a->bytes+2*HUGE_PAGE,PROT_NONE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    if(p==MAP_FAILED) return 0;
    a->ptr=p+HUGE_PAGE-((uintptr_t)p%HUGE_PAGE);
    p=a->ptr;
    if(mprotect(p,a->bytes,PROT_WRITE|PROT_READ)) return 0;
    if(madvise(p,a->bytes,kind?MADV_HUGEPAGE:MADV_NOHUGEPAGE)) return 0;
    memset(p,1,a->bytes);
    long before=huge_bytes(p,a->bytes);
    if(before!=(kind?(long)a->bytes:0)) return 0;
    if(kind==2) {
        /* Force PMD splitting with a temporary, narrower permission on one page
           per block. Never assume that a request actually changed page size. */
        if(madvise(p,a->bytes,MADV_NOHUGEPAGE)) return 0;
        for(size_t off=0;off<a->bytes;off+=HUGE_PAGE) {
            if(mprotect(p+off,BASE_PAGE,PROT_READ) ||
               mprotect(p+off,BASE_PAGE,PROT_WRITE|PROT_READ)) return 0;
        }
        if(huge_bytes(p,a->bytes)!=0) return 0;
    }
    a->state=1;
    return 1;
}

static __attribute__((noinline)) uint64_t chase(uint64_t count,const uint8_t *p) {
    do {
#if defined(__aarch64__)
        __asm__ volatile(".rept 16\n\tldr %0,[%0]\n\t.endr":"+r"(p)::"memory");
#elif defined(__x86_64__)
        __asm__ volatile(".rept 16\n\tmov (%0),%0\n\t.endr":"+r"(p)::"memory");
#endif
    } while(--count);
    return (uintptr_t)p;
}

/* Equal sets of low virtual-page bits in each 16-node group. */
static uint8_t *address(uint8_t *base,unsigned i,unsigned layout) {
    if(!layout) return base+(size_t)i*LINE;
    unsigned block=i/4, phase=block%4, x=i%4, page=i;
    if(layout==2) page=block*16+4*x+phase;
    if(layout==3) page=block*16+4*phase+x;
    if(layout==4) page=i*4;
    return base+(size_t)page*BASE_PAGE+((i*37)%64)*LINE;
}

static int prepare(struct job *j, unsigned id, const char *mode, unsigned n, unsigned length,
                   unsigned choices, unsigned count, uint32_t seed) {
    (void)mode; (void)length; (void)choices;
    unsigned kind=id>=30?2:id/10, layout=id>=30?1:id%10;
    if(!n || n>MAX_PAGES || count%16 || count%n || kind>2 || layout>4 ||
       sysconf(_SC_PAGESIZE)!=BASE_PAGE) return 0;
    struct area *a=&areas[kind];
    if(!a->state && !init_area(a,kind)) return 1;
    if(a->state<0) return 1;
    unsigned *order=malloc(n*sizeof(unsigned));
    if(!order) return 0;
    for(unsigned i=0;i<n;i++) order[i]=i;
    for(unsigned i=n-1;i;i--) {
        unsigned k=step(&seed)%(i+1), tmp=order[k];
        order[k]=order[i]; order[i]=tmp;
    }
    for(unsigned i=0;i<n;i++) {
        uint8_t *p=address(a->ptr,order[i],layout);
        uint8_t *next=address(a->ptr,order[(i+1)%n],layout);
        memcpy(p,&next,sizeof(next));
        j->targets=mix(j->targets,order[i]);
        j->sequence=mix(j->sequence,(uint32_t)(p-a->ptr));
    }
    j->data=address(a->ptr,order[0],layout);
    free(order);
    j->mapping=kind==1?2048:4; j->line=LINE;
    j->iterations=count/16; j->work=count;
    j->expected=(uintptr_t)j->data; j->fn=chase;
    /* Alternating read-only and writable runs. The whole timed chain is read-only.
       The same split arena is reused, with no page remapping between conditions. */
    if(id>30) {
        int run=(id>=101?(id==104?8:4):(int)id-30);
        int offset=(id>=101?(id==104?2:(int)id-100):0);
        for(int i=-offset;i<(int)n;i+=2*run) {
            int start=i<0?0:i;
            int end=(i+run>(int)n)?(int)n:i+run;
            if(mprotect(a->ptr+(size_t)start*BASE_PAGE,(size_t)(end-start)*BASE_PAGE,PROT_READ)) return 0;
        }
    }
    return 1;
}

static int verify_mapping(unsigned id) {
    struct area *a=&areas[id>=30?2:id/10];
    if(id>=30 && mprotect(a->ptr,a->bytes,PROT_READ|PROT_WRITE)) return 0;
    return huge_bytes(a->ptr,a->bytes)==(id/10==1?(long)a->bytes:0);
}
