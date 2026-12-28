// Linux AArch64 offscreen only. Build the helper with the same DISC_COMPACT setting.
// gcc -O3 -mcpu=cortex-a53 -fopenmp -Inative -DDISC_COMPACT benchmarks/bench_gpu_dma.c -lm -o bench_gpu_dma
// OMP_DYNAMIC=FALSE OMP_WAIT_POLICY=PASSIVE ./bench_gpu_dma [system|cma|/dev/dma_heap/NAME]
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <linux/dma-heap.h>
#include <math.h>
#include <omp.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { W=2048,H=1536,X=704,Y=340,DW=416,DH=544,FRAMES=160 };
#ifdef DISC_COMPACT
enum { PITCH=DW*4,OFFSET=0,BYTES=PITCH*DH };
#else
enum { PITCH=W*4,OFFSET=Y*PITCH+4*X,BYTES=PITCH*H };
#endif
typedef struct {uint32_t pitch;uint8_t *map;} Surface;
static int shown_light=58;
#include "rkdock.h"
#include "rkrecord.h"
static void mv_draw(Surface *s,int side,double stamp,int level){
    (void)s;(void)side;(void)stamp;(void)level;abort();
}
_Static_assert(REC_START>=X && REC_START+REC_W==X+DW &&
               REC_Y-REC_R==Y && REC_H==DH,"update the disc rectangle");
typedef struct {int32_t side,light;double angle;} Request;
_Static_assert(sizeof(Request)==16,"helper ABI");
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s (errno=%d)\n", \
    __LINE__,#x,errno);exit(2);}}while(0)
static struct {int fd;uint8_t *map;Surface copy;} slots[2];
static Surface cpu;
static int tx,rx;
static pid_t child=-1;

static double ms(clockid_t id){
    struct timespec ts;
    CHECK(!clock_gettime(id,&ts));
    return ts.tv_sec*1000.+ts.tv_nsec*1e-6;
}
static int retry_ioctl(int fd,unsigned long op,void *arg){
    int r;
    do r=ioctl(fd,op,arg);while(r<0 && (errno==EINTR||errno==EAGAIN));
    return r;
}
static void sync_slot(int side,uint64_t flags){
    struct dma_buf_sync sync={.flags=flags};
    CHECK(!retry_ioctl(slots[side].fd,DMA_BUF_IOCTL_SYNC,&sync));
}
static void allocate_slot(int heap,int side){
    struct dma_heap_allocation_data a={.len=BYTES,.fd_flags=O_RDWR|O_CLOEXEC};
    CHECK(!retry_ioctl(heap,DMA_HEAP_IOCTL_ALLOC,&a));
    slots[side].fd=(int)a.fd;
    slots[side].map=mmap(NULL,BYTES,PROT_READ|PROT_WRITE,MAP_SHARED,a.fd,0);
    CHECK(slots[side].map!=MAP_FAILED);
    slots[side].copy=(Surface){W*4,malloc(W*H*4)};
    CHECK(slots[side].copy.map);
    int guard=side?0x5a:0xa5;
    memset(slots[side].copy.map,guard,W*H*4);
    sync_slot(side,DMA_BUF_SYNC_START|DMA_BUF_SYNC_WRITE);
    memset(slots[side].map,guard,BYTES);
    sync_slot(side,DMA_BUF_SYNC_END|DMA_BUF_SYNC_WRITE);
}
static int cover_fd(void){
    size_t n=REC_ART*REC_ART*3;
    int fd=memfd_create("synthetic-rgb",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    CHECK(fd>=0 && !ftruncate(fd,n));
    uint8_t *p=mmap(NULL,n,PROT_WRITE|PROT_READ,MAP_SHARED,fd,0);
    CHECK(p!=MAP_FAILED);
    for(int y=0;y<REC_ART;y++)for(int x=0;x<REC_ART;x++){
        uint8_t *q=p+3*(y*REC_ART+x);
        q[0]=x/3;q[1]=y/3;q[2]=((x/37+y/43)&1)?215:39;
    }
    CHECK(!munmap(p,n));
    CHECK(!fcntl(fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL));
    char path[64];
    snprintf(path,sizeof path,"/proc/self/fd/%d",fd);
    int ro=open(path,O_RDONLY|O_CLOEXEC);
    CHECK(ro>=0);
    close(fd);
    return ro;
}

static void cleanup(void){
    if(child<=0)return;
    kill(child,SIGKILL);
    while(waitpid(child,NULL,0)<0 && errno==EINTR){}
}
static void launch(int cover){
    int in[2],out[2];
    CHECK(!pipe2(in,O_CLOEXEC) && !pipe2(out,O_CLOEXEC));
    CHECK(!atexit(cleanup));
    child=fork();
    CHECK(child>=0);
    if(!child){
        // Stage above fd 5 so pipe and buffer numbers cannot clobber each other.
        int src[]={in[0],out[1],slots[0].fd,slots[1].fd,cover};
        int target[]={0,1,3,4,5};
        for(int i=0;i<5;i++)if((src[i]=fcntl(src[i],F_DUPFD_CLOEXEC,6))<0)_exit(126);
        for(int i=0;i<5;i++)if(dup2(src[i],target[i])<0)_exit(126);
        execl("./rkgpu_disc","rkgpu_disc",(char *)NULL);
        perror("./rkgpu_disc");_exit(127);
    }
    close(in[0]);close(out[1]);tx=in[1];rx=out[0];
    signal(SIGPIPE,SIG_IGN);
}
static void request(int side,double angle){
    Request req={side,shown_light,angle};
    ssize_t n;
    do n=write(tx,&req,sizeof req);while(n<0 && errno==EINTR);
    CHECK(n==sizeof req);
    struct pollfd pfd={rx,POLLIN,0};
    int r;
    do r=poll(&pfd,1,5000);while(r<0 && errno==EINTR);
    CHECK(r==1 && (pfd.revents&POLLIN));
    uint32_t reply;
    do n=read(rx,&reply,sizeof reply);while(n<0 && errno==EINTR);
    CHECK(n==sizeof reply && reply==1);
}
static uint8_t *rect(Surface *s){
    return s->map+(size_t)Y*s->pitch+4*X;
}
static void copy_disc(int side){
    uint8_t *dst=rect(&slots[side].copy);
    const uint8_t *src=slots[side].map+OFFSET;
    for(int y=0;y<DH;y++)memcpy(dst+y*W*4,src+y*PITCH,DW*4);
}

// A slot's last copied rectangle and its initial guard together describe
// every byte that may now be present, including the non-selected slot.
static void check_both(void){
    for(int s=0;s<2;s++){
        sync_slot(s,DMA_BUF_SYNC_START|DMA_BUF_SYNC_READ);
        int bad=-1;
        for(int j=0;j<BYTES/PITCH;j++){
            const uint8_t *expected=slots[s].copy.map+j*W*4;
#ifdef DISC_COMPACT
            expected=rect(&slots[s].copy)+j*W*4;
#endif
            const uint8_t *actual=slots[s].map+j*PITCH;
            if(!memcmp(expected,actual,PITCH))continue;
            int i=0;
            while(i<PITCH && actual[i]==expected[i])i++;
            bad=j*PITCH+i;break;
        }
        sync_slot(s,DMA_BUF_SYNC_END|DMA_BUF_SYNC_READ);
        if(bad>=0){
            fprintf(stderr,"slot=%d unexpected write x=%d y=%d\n",s,bad%PITCH/4,bad/PITCH);
            exit(3);
        }
    }
}
static void compare(int side,double angle){
    double sum=0,sq=0;
    int alpha=0,peak=0,bad=0;
    for(int y=0;y<DH;y++){
        const uint8_t *a=rect(&cpu)+y*W*4,*b=rect(&slots[side].copy)+y*W*4;
        for(int x=0;x<DW*4;x++){
            int e=abs(a[x]-b[x]);
            if(x%4==3){if(e>alpha)alpha=e;continue;}
            if(e>peak)peak=e;
            sum+=e;sq+=e*e;bad+=e>4;
        }
    }
    double n=3.*DW*DH;
    printf("side=%d light=%d angle=%.4f rgb_mae=%.4f psnr_db=%.2f peak=%d above4_pct=%.4f alpha_max=%d\n",
           side,shown_light,angle,sum/n,sq?10.*log10(255.*255.*n/sq):INFINITY,peak,bad*100./n,alpha);
    CHECK(sum/n<2. && alpha<=2);
}
static int order(const void *a,const void *b){
    double d=*(const double *)a-*(const double *)b;
    return (d>0)-(d<0);
}
static void stats(const char *name,double *samples){
    double sum=0;
    for(int i=0;i<FRAMES;i++)sum+=samples[i];
    qsort(samples,FRAMES,sizeof(double),order);
    printf("%s n=%d mean_ms=%.3f p50=%.3f p95=%.3f p99=%.3f max=%.3f\n",
           name,FRAMES,sum/FRAMES,samples[(FRAMES*50-1)/100],samples[(FRAMES*95-1)/100],
           samples[(FRAMES*99-1)/100],samples[FRAMES-1]);
}
static void measure(int light){
    shown_light=light;
    double times[5][FRAMES];
    double start=ms(CLOCK_PROCESS_CPUTIME_ID);
    for(int i=0;i<FRAMES;i++){
        double t=ms(CLOCK_MONOTONIC);
        rec_draw(&cpu,0,i*.349065850398866/60.,0,i&1,0.);
        times[0][i]=ms(CLOCK_MONOTONIC)-t;
    }
    double cpu_cost=(ms(CLOCK_PROCESS_CPUTIME_ID)-start)/FRAMES;
    clockid_t helper;
    CHECK(!clock_getcpuclockid(child,&helper));
    start=ms(CLOCK_PROCESS_CPUTIME_ID);
    double gpu_cpu=ms(helper);
    for(int i=0;i<FRAMES;i++){
        int s=i&1;
        double a=ms(CLOCK_MONOTONIC);
        request(s,i*.349065850398866/60.);
        double b=ms(CLOCK_MONOTONIC);
        sync_slot(s,DMA_BUF_SYNC_START|DMA_BUF_SYNC_READ);
        double c=ms(CLOCK_MONOTONIC);
        copy_disc(s);
        double d=ms(CLOCK_MONOTONIC);
        sync_slot(s,DMA_BUF_SYNC_END|DMA_BUF_SYNC_READ);
        double e=ms(CLOCK_MONOTONIC);
        times[1][i]=b-a;times[2][i]=(c-b)+(e-d);times[3][i]=d-c;times[4][i]=e-a;
    }
    printf("light=%d cpu_ms/frame native=%.3f helper=%.3f parent=%.3f\n",light,cpu_cost,
           (ms(helper)-gpu_cpu)/FRAMES,(ms(CLOCK_PROCESS_CPUTIME_ID)-start)/FRAMES);
    const char *labels[]={"CPU","GPU_roundtrip","DMA_sync","row_copy","GPU_sync_copy"};
    for(int i=0;i<5;i++)stats(labels[i],times[i]);
    check_both();
    compare((FRAMES-1)&1,(FRAMES-1)*.349065850398866/60.);
}

int main(int argc,char **argv){
    CHECK(geteuid()!=0);  // Test helper is loaded from the working directory.
    setbuf(stdout,NULL);
    const char *name=argc>1?argv[1]:"system";
    if(!strncmp(name,"/dev/dma_heap/",14))name+=14;
    CHECK(argc<=2 && *name && !strchr(name,'/') && name[0]!='.');
    char path[160];
    CHECK(snprintf(path,sizeof path,"/dev/dma_heap/%s",name)<(int)sizeof path);
    int heap=open(path,O_RDWR|O_CLOEXEC|O_NOFOLLOW);
    if(heap<0 && !strcmp(name,"cma") && errno==ENOENT){
        strcpy(path,"/dev/dma_heap/linux,cma");
        heap=open(path,O_RDWR|O_CLOEXEC|O_NOFOLLOW);
    }
    CHECK(heap>=0);
    printf("heap=%s bytes=%d pitch=%d offset=%d copy=%dx%d\n",path,BYTES,PITCH,OFFSET,DW,DH);
    for(int s=0;s<2;s++)allocate_slot(heap,s);
    close(heap);
    int fd=cover_fd();
    launch(fd);
    size_t size=REC_ART*REC_ART*3;
    uint8_t *rgb=mmap(NULL,size,PROT_READ,MAP_PRIVATE,fd,0);
    CHECK(rgb!=MAP_FAILED);
    rec_prepare(rgb);
    munmap(rgb,size);close(fd);
    cpu=(Surface){W*4,malloc(W*H*4)};
    CHECK(cpu.map);
    const int lights[]={20,58,100};
    for(int i=0;i<3;i++){
        shown_light=lights[i];
        for(int k=0;k<6;k++){
            int s=k&1;
            double angle=k*1.183;
            rec_draw(&cpu,k==0,angle,0,s,0.);
            request(s,angle);
            sync_slot(s,DMA_BUF_SYNC_START|DMA_BUF_SYNC_READ);
            copy_disc(s);
            sync_slot(s,DMA_BUF_SYNC_END|DMA_BUF_SYNC_READ);
            check_both();
            compare(s,angle);
        }
        measure(lights[i]);
    }
    close(tx);
    int status=0;
    for(int i=0;child>0 && i<300;i++){
        pid_t p=waitpid(child,&status,WNOHANG);
        if(p==child){child=-1;break;}
        CHECK(!p || errno==EINTR);
        usleep(10000);
    }
    CHECK(child<0 && WIFEXITED(status) && !WEXITSTATUS(status));
    close(rx);
    for(int s=0;s<2;s++){
        munmap(slots[s].map,BYTES);close(slots[s].fd);free(slots[s].copy.map);
    }
    rec_clear();free(cpu.map);
    puts("PASS DMA disc, inactive slot, guards and CPU reference");
    return 0;
}
