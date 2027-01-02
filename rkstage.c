/* One-board KMS wallpaper layer. Keep the existing fbcon scanout and mode. */
#define _GNU_SOURCE
#include "rkpanel.h"
#include "rkdecode.h"

static uint32_t import_fb(struct RkFrame *frame){
    uint32_t gem=0,fb=0;
    if(drmPrimeFDToHandle(dev,frame->fd,&gem))return 0;
    uint32_t hs[4]={gem,gem},ps[4]={frame->pitches[0],frame->pitches[1]},
             off[4]={frame->offsets[0],frame->offsets[1]};
    int rc=drmModeAddFB2(dev,frame->width,frame->height,DRM_FORMAT_NV12,hs,ps,off,&fb,0);
    drmCloseBufferHandle(dev,gem);
    return rc?0:fb;
}
static int show(uint32_t fb,struct RkFrame *frame,int first,int brightness){
    drmModeAtomicReq *r=drmModeAtomicAlloc();
    if(!r)return -1;
    int rc=-1;
    if(first){
        /* A cold boot can leave fbcon at z=0. Put the UI above the video in
           this same tested transaction, and restore its exact rank on exit. */
        if((!prop(ui,"zpos")->orig && add(r,ui,"zpos",1))||
           add(r,ui,"colorkey",KEY)||place(r,video,fb,frame->width,frame->height,0)||
           add(r,video,"COLOR_ENCODING",1)||place(r,shade,black,shade_w,shade_h,3)||
           dim(r,brightness))goto done;
        if(drmModeAtomicCommit(dev,r,DRM_MODE_ATOMIC_TEST_ONLY,NULL)){
            if(shade_w!=W){
                drmModeAtomicFree(r);
                drmModeRmFB(dev,black);black=0;
                shade_w=W;shade_h=H;
                return black_buffer()?-1:show(fb,frame,first,brightness);
            }
            perror("KMS test");goto done;
        }
    }else{
        if(fb&&add(r,video,"FB_ID",fb))goto done;
        if(brightness>=0&&dim(r,brightness))goto done;
    }
    rc=drmModeAtomicCommit(dev,r,0,NULL);
    if(rc)perror("KMS present");
    else if(brightness>=0)shown_light=brightness;
done:
    drmModeAtomicFree(r);return rc;
}

/* One scanout and at most one successor. The decoder guarantees that the
 * previous two AVFrames stay pinned. Never advance its ring a second time
 * until a blocking KMS commit has retired the old scanout. */
static struct {
    struct RkFrame frame;
    uint32_t front,ready;
    uint64_t step,divisor,phase,last;
    int paused;
#ifdef WINDOW_FX
    int rx,tx,mix,failed,submitted;
    pthread_t decoder;
    unsigned mixed;
    double stamp;
#endif
} wall;

static uint64_t wall_hold(void){
    uint64_t n=(wall.phase+wall.step)/wall.divisor;
    return n?n:1;
}

#ifdef WINDOW_FX
// Only this worker calls rk_next in pipelined mode. The socketpair is private
// to the process. One token permits one frame, without touching DRM here.
static void *wall_decode(void *arg){
    unsigned char request;
    for(;;){
        ssize_t n=recv(wall.tx,&request,1,0);
        if(n<0 && errno==EINTR)continue;
        if(n!=1)break;
        struct RkFrame f={0};
        if(rk_next(arg,&f))break;
        do n=send(wall.tx,&f,sizeof(f),MSG_NOSIGNAL);while(n<0 && errno==EINTR);
        if(n!=sizeof(f))break;
    }
    shutdown(wall.tx,SHUT_RDWR);
    return NULL;
}
static void wall_request(void){
    unsigned char token=1;
    ssize_t n;
    do n=send(wall.rx,&token,1,MSG_NOSIGNAL|MSG_DONTWAIT);while(n<0 && errno==EINTR);
    if(n!=1)wall.failed=1;
}
static void wall_start(RkStream *s){
    int pair[2];
#ifdef SLINT_NO_FX_WALL
    return;
#endif
    if(getenv("SLINT_NO_FX_WALL")||!access("/run/slint-os/no-fx-wall",F_OK)||
       socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,pair))return;
    wall.rx=pair[0];wall.tx=pair[1];
    if(pthread_create(&wall.decoder,NULL,wall_decode,s)){
        close(wall.rx);close(wall.tx);wall.rx=-1;
        return;
    }
    wall.mix=1;
    wall_request();
}
static int wall_read(void){
    if(wall.ready)return 1;
    ssize_t n=recv(wall.rx,&wall.frame,sizeof(wall.frame),MSG_DONTWAIT);
    if(n<0 && (errno==EAGAIN||errno==EINTR))return 0;
    if(n!=sizeof(wall.frame)||!(wall.ready=import_fb(&wall.frame))){
        wall.failed=1;
        return 0;
    }
    return 1;
}
#endif

static void wall_presented(uint64_t seq){
    if(wall.last)wall.phase=(wall.phase+wall.step)%wall.divisor;
    wall.last=seq;
    if(wall.front)drmModeRmFB(dev,wall.front);
    wall.front=wall.ready;wall.ready=0;
#ifdef WINDOW_FX
    wall.stamp=now();
    if(wall.rx>=0)wall_request();
#endif
}

#ifdef WINDOW_FX
// Predict the vblank of the *existing* UI commit. A late decode never stalls
// the UI, and test-only queries neither consume a frame nor alter the cadence.
static int wall_due(void){
    uint64_t seq,ns;
    return wall.mix && !wall.paused && !wall.failed && wall.front &&
        !drmCrtcGetSequence(dev,crtc,&seq,&ns) && (!wall.last || seq+1>=wall.last+wall_hold()) &&
        wall_read();
}
static void wall_mixed(void){
    uint64_t seq=0,ns;
    if(drmCrtcGetSequence(dev,crtc,&seq,&ns))seq=0;
    wall_presented(seq);
    wall.mixed++;
}
static int motion_commit(drmModeAtomicReq *r,int test){
    if(test)return drmModeAtomicCommit(dev,r,DRM_MODE_ATOMIC_TEST_ONLY,NULL);
    wall.submitted=1;
    if(wall_due()){
        int cursor=drmModeAtomicGetCursor(r);
        if(!add(r,video,"FB_ID",wall.ready) && !drmModeAtomicCommit(dev,r,0,NULL)){
            wall_mixed();
            return 0;
        }
        // Rejected transaction changed no planes. Retry the original UI only.
        drmModeAtomicSetCursor(r,cursor);
        wall.mix=0;
        fprintf(stderr,"FX combined commit unavailable, keeping UI priority\n");
    }
    return drmModeAtomicCommit(dev,r,0,NULL);
}
static int motion_timeout(void){
    if(!wall.mix || wall.paused || !wall.last)return 20;
    // Only used while holding a stationary pane or waiting for Slint PAINT.
    // Wake near the next video deadline, leaving room for queued motion.
    double due=wall.stamp+(wall_hold()-.35)*(double)screen_den/screen_num;
    double ms=(due-now())*1000;
    return ms>20?20:ms>1?(int)ms:2;
}
static unsigned background_updates(void){return wall.mixed;}
#include "rkfx.h"
#elif defined(TV_WALL)
#include "rktvmusic.h"
#endif
#ifdef CAPTURE
extern int rkgrab(int,uint32_t,const char*);
#endif
int main(int argc,char **argv){
    if(argc<2)return 2;
    signal(SIGINT,stop);signal(SIGTERM,stop);signal(SIGPIPE,SIG_IGN);
    int brightness=argc>2?atoi(argv[2]):100;
    int limit=argc>3?atoi(argv[3]):0;
#ifdef TV_WALL
    if(brightness<20||brightness>100)return 2;
    if(!strcmp(argv[1],"--effects"))return argc==3?tv_effects(brightness):2;
#endif
    if(identify(1)||black_buffer()){fprintf(stderr,"No compatible free KMS layers\n");return 3;}
    RkStream *s=rk_open(argv[1]);
    if(!s)return 4;
#ifdef TV_WALL
    if(!limit)tv_prepare();
#endif
    unsigned frames=0,missed=0;
    int changed=0,rc=0;
    double start=0,t=0;
    uint32_t num,den;
    rk_rate(s,&num,&den);
    /* Map source times to the nearest display refresh, without rounding
       30000/1001 to 30 or restarting the cadence at the loop boundary. */
    wall.step=screen_num*den;wall.divisor=screen_den*num;
    wall.phase=wall.divisor/2;
    uint64_t first_seq=0,first_ns=0,last_ns=0;
    unsigned total_missed=0, long_holds=0;
    int uninterrupted=1;
#ifdef WINDOW_FX
    wall.rx=-1;
    const char *channel=getenv("SLINT_FX_FD");
    if(!limit && channel && atoi(channel)>2){
        fx.sock=atoi(channel);
        // Allocate once before the wallpaper cadence starts, outside the
        // first input gesture. Never pre-capture a desktop or user content.
        // A failed probe can still be retried on the first actual request.
        if(!finit_buffers()){
            #pragma omp parallel for num_threads(4) schedule(static)
            for(int y=0;y<H;y++){
                memset(fx.a+y*W,0,W*4);
                memset(fx.b+y*W,0,W*4);
            }
            wall_start(s);
            if(wall.mix)fx_layers();
        }
    }
#endif
    if(limit)fprintf(stderr,"Source %u/%u, panel %.6f Hz\n",num,den,(double)screen_num/screen_den);
    while(!stopping){
        if(!limit){
#ifdef TV_WALL
            if(tv_step(&brightness,&changed,0)){rc=11;break;}
            if(stopping)break;
            if(fx.kind||(wall.paused&&wall.front)){uninterrupted=0;continue;}
#else
            struct pollfd p={.fd=0,.events=POLLIN};
#ifdef WINDOW_FX
            if(wall.failed){rc=6;break;}
            int await_frame=wall.rx>=0 && !wall.ready && !fx.kind && (!wall.paused||!wall.front);
            struct pollfd pair[]={p,{.fd=fx.sock,.events=POLLIN},
                                  {.fd=await_frame?wall.rx:-1,.events=POLLIN}};
            int had_fx=fx.kind;
            int advancing=fx.kind && fx.kind!=F_DRAG && (fx.painted||(fx.opening&&fx.intro<INTRO_STEPS));
            int timeout=advancing?0:(fx.kind==F_RECORD && wall.paused && !fx.dirty)?200:
                fx.kind?motion_timeout():
                (await_frame || (wall.paused && !changed))?200:0;
            int n=poll(pair,3,timeout);
            wall.submitted=0;
            if(n<0&&errno==EINTR)continue;
            if(n<0)break;
            if(fx.sock>=0 && (pair[1].revents&(POLLHUP|POLLERR|POLLNVAL))){
                if(ffinish(4)){rc=11;break;}
                close(fx.sock);fx.sock=-1;
            }
            n=pair[0].revents?1:0;
#else
            int n=poll(&p,1,wall.paused?200:0);
#endif
            if(n<0&&errno!=EINTR)break;
            if(n>0){
                unsigned char buf[64];
                ssize_t got=read(0,buf,sizeof(buf));
                if(got<=0)break;
                for(int k=0;k<got;k++){
                    if(buf[k]==0)stopping=1;
                    else if(buf[k]<=2){wall.paused=buf[k]==1;wall.last=0;uninterrupted=0;}
                    else{brightness=buf[k];changed=1;}
                }
            }
            if(stopping)break;
#ifdef WINDOW_FX
            if(changed && fx.kind==F_RECORD){
                shown_light=brightness;
                fx.drawn[0]=fx.drawn[1]=0;
                fx.dirty=1;
                changed=0;
            }
            if(fx.sock>=0&&wall.front&&(pair[1].revents||fx.kind)){
                if(ftick(fx.sock)){rc=11;break;}
                if(!wall.mix)wall.last=0;
                uninterrupted=0;
            }
            // No geometry change (drag held or PAINT pending): only the video
            // can be due. Never issue a second commit for the same UI tick.
            if(fx.kind && !wall.submitted && wall_due()){
                if(show(wall.ready,&wall.frame,0,-1))wall.mix=0;
                else wall_mixed();
            }
            // Restoring the UI plane is itself a blocking commit. Recheck for
            // a queued gesture before submitting another wallpaper frame.
            if(fx.kind||had_fx)continue;
#endif
            if(wall.paused&&wall.front){
                if(changed&&show(0,NULL,0,brightness)){rc=5;break;}
                changed=0;
                continue;
            }
#endif
        }
        if(!wall.ready){
#ifdef WINDOW_FX
            if(wall.rx>=0){
                if(!wall_read())continue;
            }else
#endif
            {
                if(rk_next(s,&wall.frame)){rc=6;break;}
                wall.ready=import_fb(&wall.frame);
            }
        }
        if(!wall.ready){perror("KMS import");rc=7;break;}
        uint64_t seq=0,ns=0,holds=1;
        if(wall.last){
            holds=wall_hold();
            if(!drmCrtcGetSequence(dev,crtc,&seq,&ns)&&seq+1<wall.last+holds){
                drmVBlank v={.request={.type=DRM_VBLANK_RELATIVE,
                                        .sequence=(unsigned)(wall.last+holds-1-seq)}};
                if(drmWaitVBlank(dev,&v)&&!stopping){rc=10;break;}
            }
#ifdef WINDOW_FX
            // A gesture may have arrived during decode or the cadence hold.
            // Service it before the blocking present. Retain exactly one
            // imported frame; no further rk_next until it is consumed.
            if(fx.sock>=0){
                struct pollfd motion={.fd=fx.sock,.events=POLLIN};
                if(poll(&motion,1,0)>0 && (motion.revents&POLLIN))continue;
            }
#endif
        }
        if(show(wall.ready,&wall.frame,!wall.front,(!wall.front||changed)?brightness:-1)){
            rc=8;break;
        }
        changed=0;
        if(holds>2)long_holds++;
        if(!drmCrtcGetSequence(dev,crtc,&seq,&ns)){
            if(!first_seq){first_seq=seq;first_ns=ns;}
            if(wall.last&&seq>wall.last+holds){
                missed+=seq-wall.last-holds;
                total_missed+=seq-wall.last-holds;
            }
            last_ns=ns;
        }else seq=0;
        wall_presented(seq);
        frames++;
        if(frames==1){
            start=now();t=start;
#ifdef WINDOW_FX
            fx_ready();
#elif defined(TV_WALL)
            if(!limit)tv_ready();
            else printf("ready\n");
#else
            printf("ready\n");
#endif
            fflush(stdout);
        }
#ifdef CAPTURE
        if(frames==118)rkgrab(dev,crtc,"dim.raw");
#endif
        if(limit && frames%300==0){
            fprintf(stderr,"KMS 300 frames in %.3fs, extra vblanks %u\n",now()-t,missed);
            missed=0;t=now();
        }
        if(!limit && uninterrupted && frames==1351 && last_ns>first_ns)
            fprintf(stderr,"KMS source %u/%u, displayed %.5f fps over %.4f s, %u cadence holds, %u late vblanks\n",
                    num,den,1350e9/(last_ns-first_ns),(last_ns-first_ns)/1e9,long_holds,total_missed);
        if(limit&&frames>=(unsigned)limit)break;
    }
#ifdef WINDOW_FX
    wall.mix=0;
    if(wall.rx>=0)shutdown(wall.rx,SHUT_RDWR);
    if(ffinish(4))rc=11;
    if(!fx.live)fclear();
#elif defined(TV_WALL)
    if(ffinish(4))rc=11;
#endif
    if(wall.ready)drmModeRmFB(dev,wall.ready);
    if(wall.front){
        if(restore())rc=9;
        drmModeRmFB(dev,wall.front);
    }
    if(black)drmModeRmFB(dev,black);
#ifdef TV_WALL
    tv_free();
#endif
    if(limit && frames>1)fprintf(stderr,
        "KMS frames %u, vblanks %llu, seconds %.6f, fps %.6f, cadence holds %u, late vblanks %u\n",
        frames,(unsigned long long)(wall.last-first_seq),(last_ns-first_ns)/1e9,
        (frames-1)*1e9/(last_ns-first_ns),long_holds,total_missed);
#ifdef WINDOW_FX
    if(wall.rx>=0){
        pthread_join(wall.decoder,NULL);
        close(wall.rx);close(wall.tx);
    }
#endif
    rk_close(s);
    close(dev);
    return rc;
}
