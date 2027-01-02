/* Exclusive RK3528 test. See README. No real desktop pixels are saved.
 * A valid TEST_ONLY commit and a correct /dev/fb0 can still give black HDMI. */
#ifndef RKGRAB_CHECK
#error "Build with -DRKGRAB_CHECK and rkgrab.c"
#endif
#define main compositor_main
#include "rkcomp.c"
#undef main

extern int rkgrab(int,uint32_t,const char *);
static int light;
enum { GRAY=120 };

int rkgrab_check(const uint8_t *src,uint32_t w,uint32_t h,uint32_t pitch,uint32_t format){
    if((format!=DRM_FORMAT_ARGB8888 && format!=DRM_FORMAT_XRGB8888) ||
       w!=W/2 || h!=H/2 || pitch<w*4)return -ENOTSUP;
    int expected=(int)lround(GRAY*(1-(100-light)*.0078));
    int low=255,high=0;
    for(unsigned y=16;y<h-16;y+=51)for(unsigned x=16;x<w-16;x+=51){
        const uint8_t *rgb=src+y*pitch+4*x;
        for(int i=0;i<3;i++){
            if(rgb[i]<low)low=rgb[i];
            if(rgb[i]>high)high=rgb[i];
        }
    }
    printf("KMS light=%d expected=%d observed=%d..%d\n",light,expected,low,high);
    return low>=expected-3 && high<=expected+3?0:-ERANGE;
}

static int sample(void){
    usleep(35000);
    return rkgrab(dev,crtc,"memory");
}

static int exercise(void){
    // Substitute a known opaque primary. Leave the actual fbdev buffer untouched.
    for(int n=0;n<2;n++){
        Surface *s=&fx.buf[n];
        uint32_t value=n?0x53000000u:GRAY*0x010101u;
        for(size_t i=0;i<s->size/4;i++)((uint32_t *)s->map)[i]=value;
    }
    if(fswap(fx.buf[0].fb,1,0))return -1;
    int levels[]={58,20,100,58};
    for(unsigned i=0;i<sizeof(levels)/sizeof(levels[0]);i++){
        light=levels[i];
        if(ambient(light,i==0) || sample())return -1;
    }
    // Dock and music temporarily own Cluster0. Check both takeover and return.
    if(lens_commit(1,1)||lens_commit(1,0)||sample())return -1;
    fx.vop=1;
    return fswap(fx.buf[0].fb,1,0)||sample();
}
int main(int argc,char **argv){
    if(argc!=2 || strcmp(argv[1],"--exclusive"))return 2;
    setenv("RKGRAB_HALF","1",1);
    if(identify(0) || black_buffer() || finit_buffers())return 3;
    int rc=exercise();
    if(restore())return 4;
    fclear();
    drmModeRmFB(dev,black);
    close(dev);
    if(rc)return 5;
    puts("PASS static dimmer, ARGB handoff and return");
    return 0;
}
