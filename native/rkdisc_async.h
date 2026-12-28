/* GPU-only sleeve rotation. Only a sealed RGB file and two private DMA slots
 * cross this boundary. No display handle, shell, path from client, or IPC queue.
 * The main compositor never waits for GL. Missed frames use native rec_draw. */
#include <spawn.h>
#include <signal.h>
#include <sys/wait.h>
#include <linux/dma-heap.h>
#include <linux/dma-buf.h>

enum { DG_X=704,DG_Y=340,DG_W=416,DG_H=544,DG_LEN=DG_W*DG_H*4 };
_Static_assert(DG_X+DG_W==REC_X+REC_R && DG_Y==REC_Y-REC_R && DG_H==(int)REC_H,
               "disc geometry changed");
typedef struct {int32_t side,light; double angle;} DiscJob;
_Static_assert(sizeof(DiscJob)==16,"unexpected IPC ABI");
static struct {
    pid_t child;
    int sock,fd[2],pending;
    uint32_t *map[2];
    double sent;
    DiscJob job;
#ifdef DISC_CHECK
    int hits,misses;
#endif
} disc={.sock=-1,.fd={-1,-1}};

static void disc_reap(void){
    if(disc.child>0 && disc.sock<0){
        pid_t r=waitpid(disc.child,NULL,WNOHANG);
        if(r>0 || (r<0 && errno==ECHILD))disc.child=0;
    }
}
static void disc_stop(void){
    if(disc.sock>=0){
        close(disc.sock);disc.sock=-1;
        if(disc.child>0)kill(disc.child,SIGKILL);
    }
    for(int i=0;i<2;i++){
        if(disc.map[i])munmap(disc.map[i],DG_LEN);
        if(disc.fd[i]>=0)close(disc.fd[i]);
        disc.map[i]=NULL;disc.fd[i]=-1;
    }
    disc.pending=0;
    disc_reap();
}
static int disc_spawn(int socket_fd,int rgb){
    int src[]={socket_fd,disc.fd[0],disc.fd[1],rgb};
    int tmp[4]={-1,-1,-1,-1},error=1;
    posix_spawn_file_actions_t a;
    if(posix_spawn_file_actions_init(&a))return -1;
    for(int i=0;i<4;i++){
        tmp[i]=fcntl(src[i],F_DUPFD_CLOEXEC,10);
        if(tmp[i]<0 || posix_spawn_file_actions_adddup2(&a,tmp[i],i?2+i:0))goto done;
    }
    if(posix_spawn_file_actions_adddup2(&a,tmp[0],1) ||
       posix_spawn_file_actions_addclosefrom_np(&a,6))goto done;
    char *env[]={"PATH=/usr/bin:/bin","HOME=/nonexistent","OMP_WAIT_POLICY=PASSIVE",
                 "OMP_THREAD_LIMIT=2","MESA_SHADER_CACHE_DISABLE=true",NULL};
#if defined(DISC_CHECK) && !defined(DISC_PROBE)
    if(!geteuid())goto done;  // Never load a local test binary as root.
    char *args[]={"./rkgpu_disc",NULL};
#else
    char *args[]={"/usr/bin/setpriv","--reuid=nobody","--regid=render","--clear-groups",
        "--no-new-privs","--bounding-set=-all","--pdeathsig","SIGKILL",
        "/opt/slint_os/rkgpu_disc",NULL};
#endif
    pid_t pid;
    error=posix_spawn(&pid,args[0],&a,NULL,args,env);
    if(!error)disc.child=pid;
done:
    posix_spawn_file_actions_destroy(&a);
    for(int i=0;i<4;i++)if(tmp[i]>=0)close(tmp[i]);
    return error;
}
static void disc_begin(int cover){
    disc_stop();
    if(disc.child>0)return;
#if !defined(DISC_CHECK) || defined(DISC_PROBE)
    struct stat st;
    if(geteuid()!=0 || !access("/run/slint-os/no-gpu-disc",F_OK) ||
       lstat("/opt/slint_os/rkgpu_disc",&st) || !S_ISREG(st.st_mode) ||
       st.st_uid || (st.st_mode&022) || !(st.st_mode&0001))return;
#endif
    int heap=open("/dev/dma_heap/system",O_RDWR|O_CLOEXEC);
    if(heap<0)return;
    int p[2]={-1,-1},ro=-1;
    for(int i=0;i<2;i++){
        struct dma_heap_allocation_data a={.len=DG_LEN,.fd_flags=O_RDWR|O_CLOEXEC};
        if(ioctl(heap,DMA_HEAP_IOCTL_ALLOC,&a))goto out;
        disc.fd[i]=a.fd;
        void *m=mmap(NULL,DG_LEN,PROT_READ,MAP_SHARED,a.fd,0);
        if(m==MAP_FAILED)goto out;
        disc.map[i]=m;
    }
    char name[64];snprintf(name,sizeof name,"/proc/self/fd/%d",cover);
    ro=open(name,O_RDONLY|O_CLOEXEC);
    if(ro<0 || socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,p))goto out;
    if(disc_spawn(p[1],ro))goto out;
    disc.sock=p[0];p[0]=-1;
out:
    close(heap);
    if(ro>=0)close(ro);
    for(int i=0;i<2;i++)if(p[i]>=0)close(p[i]);
    if(disc.sock<0)disc_stop();
}
static int disc_copy(Surface *dst,int i,int level){
    struct dma_buf_sync sync={.flags=DMA_BUF_SYNC_READ|DMA_BUF_SYNC_START};
    if(ioctl(disc.fd[i],DMA_BUF_IOCTL_SYNC,&sync))return 0;
    const uint32_t *src=disc.map[i];
    int valid=abs((int)(src[0]>>24)-level)<=1 &&
              (src[(REC_Y-DG_Y)*DG_W+900-DG_X]>>24)>=253;
    if(valid){
        for(int y=0;y<DG_H;y++){
            memcpy(dst->map+(size_t)(DG_Y+y)*dst->pitch+DG_X*4,src+y*DG_W,DG_W*4);
        }
    }
    sync.flags=DMA_BUF_SYNC_READ|DMA_BUF_SYNC_END;
    return !ioctl(disc.fd[i],DMA_BUF_IOCTL_SYNC,&sync) && valid;
}
static int disc_try(Surface *s,int first,double angle,int moving,int level){
    if(disc.sock<0){disc_reap();return 0;}
    if(!isfinite(angle)||shown_light<20||shown_light>100)return 0;
    int prev=disc.job.side,ready=0;
    if(disc.pending){
        uint32_t done=0;
        ssize_t n=recv(disc.sock,&done,sizeof done,MSG_DONTWAIT|MSG_TRUNC);
        if(n<0 && (errno==EAGAIN||errno==EINTR) && now()-disc.sent<.75)return 0;
        if(n!=sizeof done || done!=1){disc_stop();return 0;}
        disc.pending=0;
        ready=!first && moving && disc.job.light==shown_light &&
              fabs(remainder(angle-disc.job.angle,6.283185307179586))<.003;
    }
    if(!moving)return 0;
    // One request in flight. Start rendering into the other DMA allocation
    // before copying the completed one. Never reuse a late or dimmed frame.
    disc.job=(DiscJob){1-prev,shown_light,angle+.349065850398866/60.};
    if(send(disc.sock,&disc.job,sizeof disc.job,MSG_DONTWAIT|MSG_NOSIGNAL)!=sizeof disc.job){
        disc_stop();return 0;
    }
    disc.sent=now();disc.pending=1;
    if(ready && !disc_copy(s,prev,level)){disc_stop();return 0;}
    return ready;
}
