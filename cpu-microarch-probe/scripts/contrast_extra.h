/* Whole-line vs deferred second halves. The two pointers walk the same
 * 2*K lines, using exactly two 32-byte operations per line. */
typedef U vec __attribute__((vector_size(16),may_alias));
typedef struct { vec lo,hi; } halfline;
static void stream_setup(struct job *j) {
    struct spec s=j->s;
    assert(s.k && s.k<=4096 && s.n%(2*s.k)==0 && s.mode<6);
    j->size=64UL*s.n;
    j->data=arena(j->size);
    j->aux=arena(j->size);
    unsigned seed=s.seed;
    U *a=(U *)j->data,*b=(U *)j->aux;
    for(unsigned i=0;i<s.n;i++) {
        U x=rnd(&seed);
        for(unsigned t=0;t<8;t++) a[8*i+t]=x+t;
        b[8*i]=~x;
        hash(j,x);
    }
    j->work=(U)s.n*s.laps;
}
#define PUT(P) do { *(volatile halfline*)(dst+(P))=value; } while(0)
#define COPY(P) do { halfline v=*(volatile halfline*)(src+(P)); \
                    *(volatile halfline*)(dst+(P))=v; } while(0)
#define READ(P) do { (void)*(volatile vec*)(src+(P)); (void)*(volatile vec*)(src+(P)+16); } while(0)
#define STREAM(OP) do { \
    for(unsigned lap=0;lap<s.laps;lap++) { \
        for(size_t pos=0;pos<j->size;pos+=2*jump) { \
            for(unsigned t=0;t<2;t++) { \
                size_t base=pos+t*second; \
                for(size_t i=base;i<base+jump;i+=64) { OP(i); OP(i+first); } \
            } \
        } BARRIER(); \
    } \
} while(0)
static FN U stream_run(struct job *j) {
    struct spec s=j->s;
    unsigned char *src=j->data,*dst=j->aux;
    size_t jump=s.k*64,first=(s.mode&1)?jump:32,second=(s.mode&1)?32:jump;
    halfline value={{11,13},{17,19}};
    if(s.mode<2) STREAM(PUT);
    else if(s.mode<4) STREAM(COPY);
    else STREAM(READ);
    return 0;
}
static void verify(struct job *j) {
    if(j->s.type!=2) return;
    if(j->s.mode<2) {
        const U pat[]={11,13,17,19};
        const U *p=(const U*)j->aux;
        for(unsigned i=0;i<j->size/8;i++) assert(p[i]==pat[i%4]);
    } else if(j->s.mode<4) assert(!memcmp(j->aux,j->data,j->size));
}

/* Private buffers only. Re-train for a single probe in each randomly
 * visited pair of pages. No cache state is assumed or flushed. */
#if defined(__aarch64__)
static inline U stamp(void) {
    U t;
    __asm__ volatile("dsb ld\nisb\nmrs %0,cntvct_el0\nisb":"=r"(t)::"memory");
    return t;
}
#else
static inline U stamp(void) {
    unsigned lo,hi;
    __asm__ volatile("lfence\nrdtsc\nlfence":"=a"(lo),"=d"(hi)::"memory");
    return ((U)hi<<32)|lo;
}
#endif
static void probe_setup(struct job *j) {
    unsigned n=j->s.n,mode=j->s.mode;
    assert(n<=16384 && mode<12 && j->s.k<=512);
    j->data=arena(j->size=(size_t)n*8192);
    j->aux=arena(4096+n*sizeof(unsigned));
    unsigned *order=(unsigned*)j->aux;
    permutation(order,n,j->s.seed);
    static const unsigned perm[8]={3,6,1,5,0,4,2,7};
    unsigned start=(mode/6)?48:16;
    unsigned target=start+16+24*((mode/3)%2);
    if(j->s.type==5) target=start+14+j->s.k;
    if(j->s.type==7) {
        target=(mode/6)?64:48;
        assert(j->s.k>=1 && j->s.k<=26);
        start=target-14-j->s.k;
    }
    assert(target<128);
    for(unsigned i=0;i<n;i++) {
        unsigned char *base=j->data+8192UL*i;
        /* Identical page touch order and initialized values in every variant. */
        for(unsigned x=0;x<8;x++) {
            base[(16+2*x)*64]=1;
            base[(48+2*x)*64]=1;
        }
        base[32*64]=base[56*64]=base[64*64]=base[88*64]=1;
        if(j->s.type==7)
            for(unsigned x=0;x<89;x++) base[x*64]=1;
        base[target*64]=1;
        hash(j,order[i]);
    }
    for(unsigned i=0;i<8;i++)
        order[n+i]=64*(start+2*(mode%3==1?perm[i]:i));
    order[n+8]=64*target;
    j->work=(U)n*j->s.laps;
    j->expected=j->work*(mode%3==2?(j->s.type==5 || (j->s.type==7 && mode%6==2)?2:1):9);
}
static FN U probe_run(struct job *j) {
    U sum=0,ticks=0;
    unsigned n=j->s.n, depth=j->s.mode%3==2?0:8;
    unsigned *order=(unsigned *)j->aux;
    const volatile unsigned *seq=order+n;
    if((j->s.type==5 || (j->s.type==7 && j->s.mode%6==2)) && !depth) { seq+=7; depth=1; }
    unsigned target=order[n+8];
    for(unsigned lap=0;lap<j->s.laps;lap++) for(unsigned i=0;i<n;i++) {
        volatile unsigned char *p=j->data+8192UL*order[i];
        for(unsigned x=0;x<depth;x++) sum+=p[seq[x]];
        if(j->s.type==3)
            for(unsigned t=0;t<j->s.k;t++) __asm__ volatile("nop":::"memory");
        U a=stamp();
        sum+=p[target];
        U b=stamp();
        ticks+=b-a;
    }
    j->ticks=ticks;
    return sum;
}
/* Private 2 MiB extent, 256 sets x 64 B. The physical mapping is
 * independently checked. Positive and negative controls still mandatory. */
static void set_setup(struct job *j) {
    unsigned n=j->s.n;
    assert(n<=256 && j->s.mode<6 && j->s.k<512);
    size_t huge=2*1024*1024;
    void *buf=mmap(NULL,huge*2,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    assert(buf!=MAP_FAILED);
    j->data=(unsigned char*)(((uintptr_t)buf+huge-1)&~(huge-1));
    assert(!madvise(j->data,huge,MADV_HUGEPAGE));
    memset(j->data,0,huge);
    FILE *fp=fopen("/proc/self/smaps","r"); assert(fp);
    int match=0,ok=0;
    char line[512];
    while(fgets(line,sizeof(line),fp)) {
        unsigned long low,high,kib;
        if(sscanf(line,"%lx-%lx",&low,&high)==2)
            match=((uintptr_t)j->data==low && high-low==huge);
        if(match && sscanf(line,"AnonHugePages: %lu kB",&kib)==1 && kib==2048) ok=1;
    }
    fclose(fp);
    if(!ok) {fprintf(stderr,"no verified 2 MiB THP\n"); exit(77);}
    j->aux=arena(4096);
    unsigned *p=(unsigned*)j->aux, block[128], idx[20], x=0;
    permutation(p,256,j->s.seed);
    permutation(block,128,j->s.seed^0x1da6584b);
    for(unsigned i=6;i<14;i++) idx[x++]=i;
    for(unsigned i=0;i<4;i++) idx[x++]=i;
    for(unsigned mask=64;mask;mask/=8) {
        unsigned q=(j->s.k/mask)%8;
        if(q) { assert(q<=4); idx[x++]=q-1; }
    }
    idx[x++]=4; idx[x++]=j->s.mode;
    j->size=x;
    for(unsigned i=0;i<x;i++) {
        p[256+i]=block[idx[i]]*16384;
        hash(j,p[256+i]);
    }
    j->work=(U)n*j->s.laps;
}
static FN U set_run(struct job *j) {
    volatile unsigned *sets=(unsigned*)j->aux;
    U carry=0;
    for(unsigned l=0;l<j->s.laps;l++) for(unsigned i=0;i<j->s.n;i++) {
        unsigned char *base=j->data+64*sets[i];
        for(unsigned k=0;k<j->size;k++)
            carry=*(volatile unsigned char*)(base+sets[256+k]+carry);
    }
    return carry;
}
/* Pure and mixed independent writes. WAW renaming is intentional.
 * Compare throughput envelopes, never assign physical port numbers here. */
#if defined(__aarch64__)
#define ADDX "add x9,x10,x11\n"
#define MULX "mul x9,x10,x11\n"
#define MADX "madd x9,x10,x11,x12\n"
#define ADDF "fadd v16.4s,v0.4s,v1.4s\n"
#define MULF "fmul v16.4s,v0.4s,v1.4s\n"
#define MIXSEQ(S) __asm__ volatile( \
    "mov x10,#13\nmov x11,#15\nmov x12,#17\nfmov v0.4s,#1.5\nfmov v1.4s,#2.5\n" \
    "1:\n" REP16(S) "subs %0,%0,#1\nb.ne 1b\n" : "+r"(loops):: \
    "x9","x10","x11","x12","v0","v1","v16","cc","memory")
#define MIXPAIR(A,B) switch(j->s.k) { \
    case 0:MIXSEQ(A A A A);break; case 1:MIXSEQ(A A A B);break; \
    case 2:MIXSEQ(A B A B);break; case 3:MIXSEQ(A B B B);break; \
    case 4:MIXSEQ(B B B B);break; default:abort(); }
static FN U mix_run(struct job *j) {
    U loops=j->s.n;
    switch(j->s.mode) {
        case 0:MIXPAIR(ADDX,MULX);break;
        case 1:MIXPAIR(MULX,MADX);break;
        case 2:MIXPAIR(ADDX,MULF);break;
        case 3:MIXPAIR(ADDF,MULF);break;
        case 4:MIXPAIR(MULX,MULF);break;
        default:abort();
    }
    return loops;
}
#endif
static void extra_setup(struct job *j) {
#if defined(__aarch64__)
    if(j->s.type==6) {j->work=64UL*j->s.n; return;}
#endif
    if(j->s.type==2) stream_setup(j);
    else if(j->s.type==3 || j->s.type==5 || j->s.type==7) probe_setup(j);
    else if(j->s.type==4) set_setup(j);
    else abort();
}
static U extra_run(struct job *j) {
#if defined(__aarch64__)
    if(j->s.type==6) return mix_run(j);
#endif
    if(j->s.type==2) return stream_run(j);
    if(j->s.type==3 || j->s.type==5 || j->s.type==7) return probe_run(j);
    if(j->s.type==4) return set_run(j);
    abort();
}
