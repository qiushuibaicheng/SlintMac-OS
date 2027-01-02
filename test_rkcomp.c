/* Offline ARM64 tests. No DRM device, Slint application, image files or audio. */
#define main compositor_main
#include "rkcomp.c"
#undef main
#include <assert.h>

static void check_cutout(void){
    /* Deliberately unaligned ends exercise both vector and scalar writes. */
    Box b={42,137,901,703};
    fx.kind=F_DRAG;fx.m.src=b;fx.no_vop=1;
    uint32_t *screen=(uint32_t *)fx.buf[0].map;
    for(int light=20;light<=100;light+=40){
        shown_light=light;
        flayer(0);
        for(int y=b.y-1;y<=b.y+b.h;y++){
            for(int x=b.x-1;x<=b.x+b.w;x++){
                int inside=x>=b.x && x<b.x+b.w && y>=b.y && y<b.y+b.h;
                int index=y*W+x;
                uint32_t color=inside?backdrop[index]:0;
                assert(screen[index]==fcolor(color));
                assert((screen[index]>>24)==255);
            }
        }
    }
    fx.dst=(Box){1000,300,b.w,b.h};
    fdraw(0);
    assert(screen[b.y*W+b.x]==backdrop[b.y*W+b.x]);
    assert(screen[fx.dst.y*W+fx.dst.x]==0);
    fx.kind=F_HIDE;fx.fast=1;fx.painted=1;fx.drawn[0]=0;
    fdraw(.85f);
    assert(screen[b.y*W+b.x]==backdrop[b.y*W+b.x]);
}

static void check_rgb(void){
    int fd=memfd_create("sample",MFD_ALLOW_SEALING|MFD_CLOEXEC);
    assert(fd>=0 && !ftruncate(fd,RGB_BYTES));
    uint8_t rgb[]={8,52,206};
    assert(pwrite(fd,rgb,3,0)==3 && pwrite(fd,rgb,3,RGB_BYTES-3)==3);
    backdrop_receive(fd);
    assert(!pending_rgb);
    assert(!fcntl(fd,F_ADD_SEALS,F_SEAL_SHRINK|F_SEAL_GROW|F_SEAL_WRITE|F_SEAL_SEAL));
    backdrop_receive(fd);close(fd);
    assert(pending_rgb);
    backdrop_prepare();
    assert(!pending_rgb && backdrop!=static_pixels);
    assert(backdrop[0]==0xff0834ce && backdrop[W*H-1]==0xff0834ce);
    backdrop_receive(-1);
    backdrop_prepare();
    assert(backdrop==static_pixels);
}

static void check_motion(void){
    const Box target={62,114,1924,1212};
    for(int dock=404;dock<=1644;dock+=155){
        int peak=0;
        for(int i=1;i<=LAUNCH_STEPS;i++){
            Box b=launch_box(target,dock,i);
            assert(fvalid(b) && !((b.x|b.y|b.w|b.h)&1));
            if(i==1)assert(abs(b.x+b.w/2-dock)<160 && b.h<480);
            if(i==LAUNCH_STEPS)assert(!memcmp(&b,&target,sizeof b));
            if(b.w>peak)peak=b.w;
        }
        assert(peak>target.w && peak<target.w*1.02f);
    }
    fx.m.src=target;
    fx.m.dock=560;
    fx.kind=F_HIDE;
    fx.intro=0;
    fx.fast=fx.painted=1;
    fx.side=0;
    fdraw(.5f);
    Span *rows=fx.span[0];
    assert(rows[1200].n<rows[640].n);
    assert(rows[1200].x+rows[1200].n/2<rows[640].x+rows[640].n/2);
    fdraw(1.f);
    assert(rows[FH-103].n==22 && rows[FH-103].x==fx.m.dock-11);
    fx.b=calloc(W*H,4);
    assert(fx.b);
    fx.scan=fx.b;
    assert(!launch_changed());
    memset(fx.b,0x88,FBYTES*3/4);
    assert(!launch_changed());
    memset(fx.b,0x88,FBYTES);
    assert(launch_changed());
    fx.kind=F_RESTORE;
    fdraw(1.f);
    assert(rows[target.y].n==target.w && rows[target.y].x==target.x);
    assert(rows[FH-103].n==0);
    free(fx.b);
    fx.scan=fx.b=NULL;
}

int main(void){
    fx.a=calloc(W*H,4);
    fx.buf[0]=(Surface){.map=calloc(W*H,4),.pitch=W*4};
    static_pixels=backdrop=malloc(FBYTES);
    assert(fx.a && fx.buf[0].map && backdrop);
    for(unsigned i=0;i<W*H;i++)backdrop[i]=0xff234500|(i&255);
    check_cutout();
    check_motion();
    check_rgb();
    free(backdrop);free(fx.a);free(fx.buf[0].map);
    puts("PASS opaque blacks, drag, launch, handoff, funnel, restore, sealed RGB, reset");
    return 0;
}
