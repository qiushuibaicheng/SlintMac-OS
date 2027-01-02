/* ARM64 CPU rendering only. Build both variants with check_fx_offscreen.sh.
 * No production main, KMS commits, framebuffer access, files or sockets.
 * Render each sequence once with full-frame comparisons, then time distinct
 * passes without the comparison, checksum or reference draw in the loop. */
#define WINDOW_FX 1
#define main unused_compositor_entry
#ifdef FX_VIDEO
#include "rkstage.c"
#else
#include "rkcomp.c"
#endif
#undef main
#include <inttypes.h>

enum { COLD, SWEEP, JUMP, MAX_STEPS=64, MAX_RUNS=20 };
typedef struct {
    const char *name;
    int kind,steps,pattern;
    Box box;
} Case;
static const Case cases[]={
    {"dock_first",F_DOCK,8,COLD,{0}},
    {"dock_sweep",F_DOCK,64,SWEEP,{0}},
    {"dock_jump",F_DOCK,16,JUMP,{0}},
    {"minimize",F_HIDE,20,1,{62,114,1924,1212}},
    {"minimize_overlap",F_HIDE,18,0,{197,321,1057,553}},
    {"restore",F_RESTORE,18,0,{62,114,1924,1212}},
    {"drag_cpu",F_DRAG,16,0,{311,177,1129,701}},
    {"switch_cpu",F_SWITCH,8,0,{62,114,1924,1212}},
};

static int setup(void){
    // fx.no_vop bypasses the real plane path even for drag and switch.
    fx.no_vop=1;
    fx.a=malloc(FBYTES);
    fx.b=malloc(FBYTES);
    if(!fx.a||!fx.b)return -1;
#ifdef FX_BACKDROP
    backdrop=malloc(FBYTES);
    if(!backdrop)return -1;
#endif
    for(unsigned i=0;i<W*H;i++){
        uint32_t c=i*2654435761u;
        fx.a[i]=c|0xff000000u;
        fx.b[i]=(c^0x0098af31u)|0xff000000u;
#ifdef FX_BACKDROP
        backdrop[i]=~c|0xff000000u;
#endif
    }
    for(unsigned i=0;i<DK_PIXELS;i++){
        uint32_t a=(i*117u)&255u;
        dock_icons[i]=(a<<24)|((a/2)<<16)|((a/3)<<8)|a;
    }
    for(int i=0;i<3;i++){
        fx.buf[i]=(Surface){.pitch=W*4,.map=malloc(FBYTES)};
        if(!fx.buf[i].map)return -1;
    }
    return 0;
}

static void begin_case(const Case *c){
    fx.kind=c->kind;
    fx.m.src=c->box;
    fx.m.dock=c->pattern?404:1644;
    fx.fast=c->kind==F_HIDE && c->pattern;
    fx.intro=c->kind==F_HIDE && !fx.fast?4:0;
    fx.painted=1;
    fx.drawn[0]=fx.drawn[1]=0;
    shown_light=58;
}

static void draw(const Case *c,int frame,int full){
    int side=frame&1;
    if(c->kind==F_DOCK){
        int i=frame<32?frame:63-frame;
        int focal=327+1394*i/31,theme=0;
        if(c->pattern!=SWEEP){
            static const int x[]={327,1721,1721,327,1024,1025,1023,1024};
            focal=x[frame%8];
            shown_light=frame<6?58:frame<10?100:20;
            theme=(frame/4)&1;
        }
        dock_draw(&fx.buf[full?2:side],full||frame<2||c->pattern==COLD,focal,theme);
        return;
    }
    fx.side=side;
    fx.dst=c->box;
    if(c->kind==F_DRAG){
        fx.dst.x=(frame*227)%(W-c->box.w+1);
        fx.dst.y=(frame*91)%(H-c->box.h+1);
    }
    float t=(frame+1.f)/(c->steps+1.f);
    if(!full){fdraw(t);return;}
    // Force a complete render without disturbing either side's span history.
    Span spans[H];
    memcpy(spans,fx.span[side],sizeof spans);
    Surface saved=fx.buf[side];
    fx.buf[side]=fx.buf[2];
    fx.drawn[side]=0;
    fdraw(t);
    fx.buf[side]=saved;
    memcpy(fx.span[side],spans,sizeof spans);
}

static int compare_times(const void *a,const void *b){
    double x=*(const double *)a,y=*(const double *)b;
    return (x>y)-(x<y);
}

static int measure(const Case *c,int runs){
    uint64_t hash=UINT64_C(14695981039346656037);
    for(int i=0;i<3;i++)memset(fx.buf[i].map,i==2?0x55:0xaa,FBYTES);
    begin_case(c);
    for(int f=0;f<c->steps;f++){
        draw(c,f,0);
        draw(c,f,1);
        const uint32_t *p=(const uint32_t *)fx.buf[f&1].map;
        const uint32_t *ref=(const uint32_t *)fx.buf[2].map;
        for(unsigned j=0;j<W*H;j++){
            if(p[j]!=ref[j]){
                fprintf(stderr,"%s frame=%d x=%u y=%u dirty=%08x full=%08x\n",
                        c->name,f,j%W,j/W,p[j],ref[j]);
                return -1;
            }
            hash=(hash^p[j])*UINT64_C(1099511628211);
        }
    }
    double ms[MAX_STEPS*MAX_RUNS];
    int n=0;
    for(int run=0;run<runs;run++){
        begin_case(c);
        for(int f=0;f<c->steps;f++){
            double start=now();
            draw(c,f,0);
            ms[n++]=(now()-start)*1000.;
        }
    }
    qsort(ms,n,sizeof *ms,compare_times);
    printf("%s hash=%016" PRIx64 " frames=%d p50_ms=%.3f p95_ms=%.3f max_ms=%.3f\n",
           c->name,hash,n,ms[(n-1)/2],ms[(95*n-1)/100],ms[n-1]);
    return 0;
}

int main(int argc,char **argv){
    char *end=NULL;
    long runs=argc==2?strtol(argv[1],&end,10):3;
    if(argc>2 || (end && *end) || runs<1 || runs>MAX_RUNS){
        fprintf(stderr,"usage: %s [1..%d]\n",argv[0],MAX_RUNS);
        return 2;
    }
    if(setup())return 3;
    int result=0;
    for(unsigned i=0;i<sizeof cases/sizeof *cases;i++){
        if(measure(cases+i,(int)runs)){result=4;break;}
    }
    for(int i=0;i<3;i++)free(fx.buf[i].map);
    free(fx.a);free(fx.b);
#ifdef FX_BACKDROP
    free(backdrop);
#endif
    return result;
}
