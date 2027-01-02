/* Temporary uinput contact + sparse read-only fb0 probe. No frame capture. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/uinput.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

enum { W=2048, H=1536, COLS=56, ROWS=24, MAX_POINTS=128 };
typedef int64_t tick;
typedef struct { int x,y,ms; } Point;
static Point path[MAX_POINTS];
static int points, duration, sx, sy, sw=W, sh=H, step=8, period=7, tail=500;
static int ui=-1, created, touching;
static volatile sig_atomic_t interrupted;
static volatile const uint32_t *sample[COLS*ROWS];
static uint32_t prior[COLS*ROWS];
static unsigned char seen[COLS*ROWS], changed[COLS*ROWS];
static int count, polls, batches, releases, moves, noisy;
static tick down, up, first, last, post, post_last, shortest, longest, cost, worst;

static tick now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (tick)ts.tv_sec*1000000 + ts.tv_nsec/1000;
}
static tick earlier(tick a,tick b) { return a<b?a:b; }
#ifdef PROBE_VBLANK
/* For an unobscured fb0 ROI only. This counts changed samples at refresh
 * boundaries, not whole presentations. Window overlay planes are invisible.
 * Build with -DPROBE_VBLANK -I/usr/include/libdrm -pthread and link -ldrm.
 * Set PROBE_MOVE_MS to exclude any stationary or cancel tail. */
#include <pthread.h>
#include <xf86drm.h>
static pthread_t sampler;
static struct { tick when; uint32_t seq; int changed; } refresh[8192];
static int nr, card;
static void *watch(void *unused) {
    (void)unused;
    uint32_t prev[COLS*ROWS]={0};
    while (nr<(int)(sizeof refresh/sizeof *refresh)) {
        drmVBlank v={.request.type=DRM_VBLANK_RELATIVE,.request.sequence=1};
        if (drmWaitVBlank(card,&v)) break;
        refresh[nr].when=now();
        refresh[nr].seq=v.reply.sequence;
        for (int j=0;j<count;j++) {
            uint32_t p=*sample[j];
            if (prev[j]!=p) refresh[nr].changed++;
            prev[j]=p;
        }
        nr++;
        pthread_testcancel();
    }
    return NULL;
}
static void report(void) {
    pthread_cancel(sampler);
    pthread_join(sampler,NULL);
    close(card);
    tick end=up;
    if (getenv("PROBE_MOVE_MS")) end=earlier(end,down+1000LL*atoi(getenv("PROBE_MOVE_MS")));
    int total=0,changes=0,missed=0,gap=0,held=0;
    for (int i=1;i<nr;i++) {
        if (refresh[i].when<down || refresh[i].when>end) continue;
        total++;
        missed+=refresh[i].seq-refresh[i-1].seq-1;
        if (refresh[i].changed) { changes++; held=0; }
        else if (++held>gap) gap=held;
    }
    printf("vblanks=%d roi_changes=%d probe_missed=%d max_unchanged=%d duration_ms=%.1f\n",
           total,changes,missed,gap,(end-down)/1000.);
}
#endif
static void stop(int sig) { interrupted=sig; }
static void wait_until(tick t) {
    if (interrupted || now()>=t) return;
    struct timespec ts={.tv_sec=t/1000000,.tv_nsec=(t%1000000)*1000};
    int e=clock_nanosleep(CLOCK_MONOTONIC,TIMER_ABSTIME,&ts,NULL);
    if (e && e!=EINTR) interrupted=SIGTERM;
}

static void usage(void) {
    fputs("bench_gestures [--roi X Y W H] [--sample-ms N] [--step-ms N] [--tail-ms N]\n"
          "  tap X Y [hold_ms]\n"
          "  drag X Y end_X end_Y move_ms [hold_before_ms [hold_after_ms]]\n"
          "  path X Y next_X next_Y move_ms [next_X next_Y move_ms ...]\n",stderr);
    exit(2);
}
static int number(const char *s,int low,int high) {
    char *end;
    errno=0;
    long n=strtol(s,&end,10);
    if (errno || s==end || *end || n<low || n>high) usage();
    return (int)n;
}
static void point(int x,int y,int ms) {
    if (points==MAX_POINTS || duration+ms>60000) usage();
    path[points++]=(Point){x,y,ms};
    duration+=ms;
}
static void parse(int n,char **a) {
    int i=1;
    while (i<n && !strncmp(a[i],"--",2)) {
        const char *key=a[i++];
        if (i>=n) usage();
        if (!strcmp(key,"--roi") && n-i>=4) {
            sx=number(a[i++],0,W-1); sy=number(a[i++],0,H-1);
            sw=number(a[i++],1,W-sx); sh=number(a[i++],1,H-sy);
        } else if (!strcmp(key,"--step-ms")) step=number(a[i++],4,100);
        else if (!strcmp(key,"--sample-ms")) period=number(a[i++],4,100);
        else if (!strcmp(key,"--tail-ms")) tail=number(a[i++],0,5000);
        else usage();
    }
    if (n-i<3) usage();
    const char *op=a[i++];
    int x=number(a[i++],0,W-1), y=number(a[i++],0,H-1);
    point(x,y,0);
    if (!strcmp(op,"tap") && n-i<=1) {
        point(x,y,n>i?number(a[i],1,60000):120);
    } else if (!strcmp(op,"drag") && n-i>=3 && n-i<=5) {
        int ex=number(a[i],0,W-1), ey=number(a[i+1],0,H-1);
        point(x,y,n-i>=4?number(a[i+3],0,60000):80);
        point(ex,ey,number(a[i+2],1,60000));
        point(ex,ey,n-i>=5?number(a[i+4],0,60000):80);
    } else if (!strcmp(op,"path") && n>i && (n-i)%3==0) {
        for (;i<n;i+=3) point(number(a[i],0,W-1),number(a[i+1],0,H-1),number(a[i+2],1,60000));
    } else usage();
}

/* One write and one SYN_REPORT per touch update. BTN_TOUCH leads each edge. */
static int contact(int edge,int x,int y) {
    struct input_event ev[10]={0};
    unsigned n=0;
#define EMIT(t,c,v) do { ev[n].type=(t); ev[n].code=(c); ev[n++].value=(v); } while(0)
    if (edge) EMIT(EV_KEY,BTN_TOUCH,edge>0);
    EMIT(EV_ABS,ABS_MT_SLOT,0);
    if (edge) EMIT(EV_ABS,ABS_MT_TRACKING_ID,edge>0?1:-1);
    if (edge>=0) {
        EMIT(EV_ABS,ABS_MT_POSITION_X,x); EMIT(EV_ABS,ABS_MT_POSITION_Y,y);
        EMIT(EV_ABS,ABS_X,x); EMIT(EV_ABS,ABS_Y,y);
    }
    EMIT(EV_SYN,SYN_REPORT,0);
#undef EMIT
    ssize_t bytes, need=(ssize_t)(n*sizeof(ev[0]));
    do bytes=write(ui,ev,(size_t)need); while (bytes<0 && errno==EINTR);
    if (bytes==need) return 0;
    if (bytes>=0) errno=EIO;
    return -1;
}
static void cleanup(void) {
    if (ui<0) return;
    if (touching) {
        contact(-1,0,0);
        struct timespec settle={.tv_nsec=30000000};
        nanosleep(&settle,NULL);
    }
    if (created) while (ioctl(ui,UI_DEV_DESTROY)<0 && errno==EINTR) {}
    close(ui);
    ui=-1;
}
static int setup(void) {
    ui=open("/dev/uinput",O_WRONLY|O_NONBLOCK|O_CLOEXEC);
    if (ui<0 || ioctl(ui,UI_SET_PROPBIT,INPUT_PROP_DIRECT)<0 ||
        ioctl(ui,UI_SET_EVBIT,EV_KEY)<0 || ioctl(ui,UI_SET_KEYBIT,BTN_TOUCH)<0 ||
        ioctl(ui,UI_SET_EVBIT,EV_ABS)<0) return -1;
    const int codes[]={ABS_X,ABS_Y,ABS_MT_POSITION_X,ABS_MT_POSITION_Y,ABS_MT_SLOT,ABS_MT_TRACKING_ID};
    const int maxima[]={W-1,H-1,W-1,H-1,9,65535};
    for (int i=0;i<6;i++) {
        struct uinput_abs_setup a={.code=codes[i],.absinfo={.maximum=maxima[i],.resolution=i<4?8:0}};
        if (ioctl(ui,UI_SET_ABSBIT,codes[i])<0 || ioctl(ui,UI_ABS_SETUP,&a)<0) return -1;
    }
    struct uinput_setup d={.id={.bustype=BUS_VIRTUAL,.vendor=1,.product=2,.version=1},
                           .name="SlintMac gesture probe"};
    if (ioctl(ui,UI_DEV_SETUP,&d)<0 || ioctl(ui,UI_DEV_CREATE)<0) return -1;
    created=1;
    return 0;
}
static int framebuffer(void) {
    int fd=open("/dev/fb0",O_RDONLY|O_CLOEXEC);
    struct fb_fix_screeninfo f;
    struct fb_var_screeninfo v;
    if (fd<0 || ioctl(fd,FBIOGET_FSCREENINFO,&f)<0 || ioctl(fd,FBIOGET_VSCREENINFO,&v)<0) return -1;
    if (v.xres!=W || v.yres!=H || v.bits_per_pixel!=32 || f.line_length%4 ||
        ((uint64_t)v.xoffset+W)*4>f.line_length ||
        ((uint64_t)v.yoffset+H)*f.line_length>f.smem_len) { errno=EINVAL; return -1; }
    const uint32_t *map=mmap(NULL,f.smem_len,PROT_READ,MAP_SHARED,fd,0);
    close(fd);
    if (map==MAP_FAILED) return -1;
    int nx=sw<COLS?sw:COLS, ny=sh<ROWS?sh:ROWS;
    for (int j=0;j<ny;j++) for (int i=0;i<nx;i++) {
        unsigned x=sx+(2*i+1)*sw/(2*nx), y=sy+(2*j+1)*sh/(2*ny);
        sample[count++]=map+(size_t)(v.yoffset+y)*(f.line_length/4)+v.xoffset+x;
    }
    return 0;
}

/* Conservative evidence: disjoint dirty rectangles can never create another
 * batch on their own. A previously changed point must change again, across
 * a debounce interval. This is not a vblank, present, or compositor counter. */
static tick probe(int phase) {
    tick begin=now();
    int any=0, repeat=0;
    for (int i=0;i<count;i++) {
        uint32_t value=*sample[i];
        changed[i]=(value!=prior[i]);
        if (changed[i]) { any=1; repeat|=seen[i]; }
        prior[i]=value;
    }
    tick t=now(), elapsed=t-begin;
    polls++; cost+=elapsed;
    if (elapsed>worst) worst=elapsed;
    if (any && phase==1) noisy=1;
    if (any && phase==2) {
        if (!batches || (repeat && t-last>=13000)) {
            if (last) {
                tick delta=t-last;
                if (!shortest || delta<shortest) shortest=delta;
                if (delta>longest) longest=delta;
            } else first=t;
            batches++; last=t;
            memset(seen,0,sizeof seen);
        }
        for (int i=0;i<count;i++) seen[i]|=changed[i];
    }
    if (phase==3 && any) {
        if (!post) post=t;
        if (!releases || (repeat && t-post_last>=13000)) {
            releases++; post_last=t;
            memset(seen,0,sizeof seen);
        }
        for (int i=0;i<count;i++) seen[i]|=changed[i];
    }
    tick next=begin+(tick)period*1000;
    return next>t+5*elapsed?next:t+5*elapsed;
}

static int run(void) {
    tick ready=now()+1400000;
    wait_until(ready-200000);
    tick next=probe(0);
    while (!interrupted && next<ready) { wait_until(next); next=probe(1); }
    wait_until(ready);
    if (interrupted) return -1;
    next=probe(1);
    Point prev=path[0];
    touching=1;
    if (contact(1,prev.x,prev.y)) return -1;
    down=now();
    tick start=down;
    for (int i=1;i<points && !interrupted;i++) {
        Point a=path[i-1], b=path[i];
        tick len=b.ms*1000LL, end=start+len;
        tick move=(a.x==b.x && a.y==b.y)?end:earlier(start+step*1000,end);
        while (len && !interrupted) {
            wait_until(earlier(move,next));
            if (interrupted) return -1;
            tick t=now();
            if (t>=move) {
                tick dt=earlier(t,end)-start;
                int x=a.x+(int)((b.x-a.x)*dt/len), y=a.y+(int)((b.y-a.y)*dt/len);
                if (x!=prev.x || y!=prev.y) {
                    if (contact(0,x,y)) return -1;
                    prev=(Point){x,y,0};
                    moves++;
                }
                move=earlier(t+step*1000,end);
            }
            if (t>=end) break;
            if (t>=next) next=probe(2);
        }
        start=end;
    }
    if (interrupted) return -1;
    next=probe(2);
    if (contact(-1,0,0)) return -1;
    touching=0;
    up=now();
    memset(seen,0,sizeof seen);
    tick until=up+tail*1000LL;
    while (!interrupted && now()<until) {
        wait_until(earlier(until,next));
        if (!interrupted) next=probe(3);
    }
    return interrupted?-1:0;
}
int main(int argc,char **argv) {
    parse(argc,argv);
    struct rlimit no_core={0,0};
    if (setrlimit(RLIMIT_CORE,&no_core)<0) { perror("RLIMIT_CORE"); return 1; }
    struct sigaction sa={.sa_handler=stop};
    sigemptyset(&sa.sa_mask);
    int signals[]={SIGINT,SIGTERM,SIGHUP,SIGQUIT,SIGTSTP,SIGPIPE};
    for (unsigned i=0;i<sizeof signals/sizeof signals[0];i++) sigaction(signals[i],&sa,NULL);
    atexit(cleanup);
    if (framebuffer()<0) { perror("fb0 (requires 2048x1536x32)"); return 1; }
    if (setup()<0) { perror("uinput"); return 1; }
#ifdef PROBE_VBLANK
    card=open("/dev/dri/card0",O_RDONLY|O_CLOEXEC);
    if (card<0 || pthread_create(&sampler,NULL,watch,NULL)) return 1;
#endif
    if (run()<0) {
        if (!interrupted) perror("touch");
        return interrupted?128+interrupted:1;
    }
    if (!tail) wait_until(up+30000);
#ifdef PROBE_VBLANK
    report();
#endif
    cleanup();
    printf("baseline_changed=%d hold_ms=%.2f move_events=%d down_first_ms=",noisy,(up-down)/1000.,moves);
    if (first) printf("%.2f",(first-down)/1000.); else printf("NA");
    printf(" up_first_ms=");
    if (post) printf("%.2f",(post-up)/1000.); else printf("NA");
    printf(" gesture_changes=%d interval_ms_mean_min_max=",batches);
    if (batches>1) printf("%.2f/%.2f/%.2f",(last-first)/1000./(batches-1),shortest/1000.,longest/1000.);
    else printf("NA");
    printf(" release_changes=%d release_last_ms=",releases);
    if (post_last) printf("%.2f",(post_last-up)/1000.); else printf("NA");
    printf(" samples=%d sample_us_mean_max=%.1f/%lld\n",polls,(double)cost/polls,(long long)worst);
    return 0;
}
