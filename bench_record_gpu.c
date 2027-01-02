// Offscreen RK3528 only. No KMS, playback, readback or dmabuf sync in timings.
// gcc -O3 -mcpu=cortex-a53 -fopenmp bench_record_gpu.c -lgbm -lEGL -lGLESv2 -lm -o disc
// OMP_DYNAMIC=FALSE OMP_WAIT_POLICY=PASSIVE ./disc [frames=160] [brightness=58]
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <gbm.h>
#include <linux/dma-buf.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <math.h>
#include <omp.h>

enum { W=2048,H=1536 };
typedef struct {uint32_t pitch;uint8_t *map;} Surface;
static int shown_light=58;
#include "rkdock.h"
#include "rkrecord.h"
static void mv_draw(Surface *s,int side,double stamp,int level){
    (void)s;(void)side;(void)stamp;(void)level;abort();
}

#define CHECK(x) do { if(!(x)){fprintf(stderr,"line %d: %s errno=%d EGL=%x GL=%x\n",\
    __LINE__,#x,errno,eglGetError(),glGetError());exit(2);} } while(0)

static double ms(clockid_t clock){
    struct timespec t;
    clock_gettime(clock,&t);
    return t.tv_sec*1000.+t.tv_nsec*1e-6;
}
static GLuint compile_shader(GLenum type,const char *text){
    GLuint s=glCreateShader(type);
    glShaderSource(s,1,&text,NULL);
    glCompileShader(s);
    GLint ok=0;glGetShaderiv(s,GL_COMPILE_STATUS,&ok);
    if(!ok){char log[1024]={0};glGetShaderInfoLog(s,sizeof log,NULL,log);fprintf(stderr,"%s\n",log);}
    CHECK(ok);
    return s;
}

// The caller owns a current EGL context. Retain each slot until the
// consumer retires it. Only its dma-buf fd, pitch and format need export.
typedef struct {
    struct gbm_bo *bo;
    int prime,pitch;
    EGLImageKHR image;
    GLuint tex,fb;
} DiscSlot;
typedef struct {
    DiscSlot slot[2];
    GLuint inputs[3],program;
    GLint rotation,dim;
} DiscGPU;

static void sampler(GLint mode){
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,mode);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,mode);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_CLAMP_TO_EDGE);
}
static void disc_target(DiscSlot *s,struct gbm_device *gpu){
    s->bo=gbm_bo_create(gpu,REC_W,REC_H,GBM_FORMAT_ABGR8888,GBM_BO_USE_RENDERING|GBM_BO_USE_LINEAR);
    CHECK(s->bo);
    s->prime=gbm_bo_get_fd(s->bo);
    s->pitch=gbm_bo_get_stride(s->bo);
    CHECK(s->prime>=0 && s->pitch>=REC_W*4);
    EGLint keys[]={EGL_WIDTH,REC_W,EGL_HEIGHT,REC_H,EGL_LINUX_DRM_FOURCC_EXT,GBM_FORMAT_ABGR8888,
        EGL_DMA_BUF_PLANE0_FD_EXT,s->prime,EGL_DMA_BUF_PLANE0_OFFSET_EXT,0,
        EGL_DMA_BUF_PLANE0_PITCH_EXT,s->pitch,EGL_NONE};
    PFNEGLCREATEIMAGEKHRPROC create=(PFNEGLCREATEIMAGEKHRPROC)eglGetProcAddress("eglCreateImageKHR");
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC bind=(PFNGLEGLIMAGETARGETTEXTURE2DOESPROC)eglGetProcAddress("glEGLImageTargetTexture2DOES");
    CHECK(create && bind);
    s->image=create(eglGetCurrentDisplay(),EGL_NO_CONTEXT,EGL_LINUX_DMA_BUF_EXT,NULL,keys);
    CHECK(s->image!=EGL_NO_IMAGE_KHR);
    glGenTextures(1,&s->tex);
    glBindTexture(GL_TEXTURE_2D,s->tex);
    sampler(GL_NEAREST);
    bind(GL_TEXTURE_2D,s->image);
    glGenFramebuffers(1,&s->fb);
    glBindFramebuffer(GL_FRAMEBUFFER,s->fb);
    glFramebufferTexture2D(GL_FRAMEBUFFER,GL_COLOR_ATTACHMENT0,GL_TEXTURE_2D,s->tex,0);
    CHECK(glCheckFramebufferStatus(GL_FRAMEBUFFER)==GL_FRAMEBUFFER_COMPLETE);
}
static void disc_upload(DiscGPU *d){
    // rec_prepare has already converted the synthetic cover to padded BGRA.
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D,d->inputs[0]);
    glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,REC_STRIDE,REC_STRIDE,0,GL_RGBA,GL_UNSIGNED_BYTE,rec_image);
}
static void disc_setup(DiscGPU *d,struct gbm_device *gpu){
    // GEM row zero is the top logical row. Map NDC -1 to that row, matching
    // the inverse Q16.16 mapping in rec_draw at pixel centres.
    const char *vs=
        "attribute vec2 pos;uniform vec2 rot;uniform vec4 geom;"
        "varying mediump vec2 uv;varying mediump vec2 st;"
        "void main(){vec2 p=(pos+1.)*.5;uv=p;"
        "vec2 v=p*geom.xy-geom.zw;"
        "st=vec2(.5)+vec2(dot(v,rot),dot(v,vec2(-rot.y,rot.x)));"
        "gl_Position=vec4(pos,0.,1.);}";
    const char *fs=
        "precision mediump float;varying vec2 uv;varying vec2 st;"
        "uniform sampler2D sleeve;uniform sampler2D glass;uniform sampler2D gain;"
        "uniform vec2 dim;"
        "void main(){vec4 c=texture2D(glass,uv)+texture2D(sleeve,st)*texture2D(gain,uv);"
        "gl_FragColor=min(c.bgra,vec4(1.))*dim.x+vec4(0.,0.,0.,dim.y);}";
    GLuint v=compile_shader(GL_VERTEX_SHADER,vs),f=compile_shader(GL_FRAGMENT_SHADER,fs);
    GLuint p=d->program=glCreateProgram();
    glAttachShader(p,v);glAttachShader(p,f);glBindAttribLocation(p,0,"pos");glLinkProgram(p);
    GLint ok;glGetProgramiv(p,GL_LINK_STATUS,&ok);CHECK(ok);
    glDeleteShader(v);glDeleteShader(f);glUseProgram(p);
    glUniform4f(glGetUniformLocation(p,"geom"),REC_W,REC_H,REC_X-REC_START,REC_R);
    d->rotation=glGetUniformLocation(p,"rot");d->dim=glGetUniformLocation(p,"dim");
    CHECK(d->rotation>=0 && d->dim>=0);
    static const GLfloat vertices[]={-1,-1,1,-1,-1,1,1,1};
    glVertexAttribPointer(0,2,GL_FLOAT,GL_FALSE,0,vertices);
    glEnableVertexAttribArray(0);
    glDisable(GL_DITHER);glDisable(GL_BLEND);
    glViewport(0,0,REC_W,REC_H);
    for(int i=0;i<2;i++)disc_target(&d->slot[i],gpu);
    glGenTextures(3,d->inputs);
    const char *names[]={"sleeve","glass","gain"};
    for(int i=0;i<3;i++){
        glActiveTexture(GL_TEXTURE0+i);
        glBindTexture(GL_TEXTURE_2D,d->inputs[i]);
        sampler(i?GL_NEAREST:GL_LINEAR);
        glUniform1i(glGetUniformLocation(p,names[i]),i);
        if(i)glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,REC_W,REC_H,0,GL_RGBA,GL_UNSIGNED_BYTE,
                           i==1?rec_glass:rec_gain);
    }
    disc_upload(d);
    CHECK(glGetError()==GL_NO_ERROR);
}
static void disc_render(DiscGPU *d,int side,double angle,int light){
    int level=(100-light)*65535*78/10000>>8;
    double scale=32768.*REC_ART/REC_R,unit=1./(65536.*REC_STRIDE);
    glBindFramebuffer(GL_FRAMEBUFFER,d->slot[side].fb);
    glUniform2f(d->rotation,lround(cos(angle)*scale)*unit,lround(sin(angle)*scale)*unit);
    glUniform2f(d->dim,(256-level)/256.f,level/255.f);
    glClear(GL_COLOR_BUFFER_BIT);
    glDrawArrays(GL_TRIANGLE_STRIP,0,4);
    glFinish();
}
static void disc_destroy(DiscGPU *d){
    PFNEGLDESTROYIMAGEKHRPROC destroy=(PFNEGLDESTROYIMAGEKHRPROC)eglGetProcAddress("eglDestroyImageKHR");
    CHECK(destroy);
    glBindFramebuffer(GL_FRAMEBUFFER,0);
    for(int i=0;i<2;i++){
        DiscSlot *s=&d->slot[i];
        glDeleteFramebuffers(1,&s->fb);glDeleteTextures(1,&s->tex);
        destroy(eglGetCurrentDisplay(),s->image);
        close(s->prime);gbm_bo_destroy(s->bo);
    }
    glDeleteTextures(3,d->inputs);glUseProgram(0);glDeleteProgram(d->program);
}

static int compare(DiscSlot *s,Surface *cpu,double angle){
    size_t len=(size_t)REC_H*s->pitch;
    const uint8_t *ptr=mmap(NULL,len,PROT_READ,MAP_SHARED,s->prime,0);
    CHECK(ptr!=MAP_FAILED);
    struct dma_buf_sync sync={.flags=DMA_BUF_SYNC_START|DMA_BUF_SYNC_READ};
    CHECK(!ioctl(s->prime,DMA_BUF_IOCTL_SYNC,&sync));
    double sum=0,sq=0;
    int peak=0,alpha=0,bad=0;
    for(int y=0;y<REC_H;y++){
        const uint8_t *a=cpu->map+(REC_Y-REC_R+y)*cpu->pitch+REC_START*4,*b=ptr+y*s->pitch;
        for(int x=0;x<REC_W;x++){
            int e=abs(a[x*4+3]-b[x*4+3]);
            if(e>alpha)alpha=e;
            for(int k=0;k<3;k++){
                e=abs(a[x*4+2-k]-b[x*4+k]);
                if(e>peak)peak=e;
                sum+=e;sq+=e*e;bad+=e>4;
            }
        }
    }
    sync.flags=DMA_BUF_SYNC_END|DMA_BUF_SYNC_READ;
    CHECK(!ioctl(s->prime,DMA_BUF_IOCTL_SYNC,&sync));
    munmap((void*)ptr,len);
    double n=3.*REC_W*REC_H;
    printf("angle=%.5f rgb_mae=%.4f psnr_db=%.2f max=%d above4_pct=%.4f alpha_max=%d\n",
        angle,sum/n,10.*log10(255.*255.*n/sq),peak,bad*100./n,alpha);
    return sum/n<2 && alpha<=2;
}
static int order(const void *a,const void *b){
    double d=*(const double*)a-*(const double*)b;
    return (d>0)-(d<0);
}
int main(int argc,char **argv){
    setbuf(stdout,NULL);
    int n=argc>1?atoi(argv[1]):160;
    if(argc>2)shown_light=atoi(argv[2]);
    if(n<4||n>4096||shown_light<20||shown_light>100)return 1;
    int fd=open("/dev/dri/renderD129",O_RDWR|O_CLOEXEC);CHECK(fd>=0);
    struct gbm_device *gbm=gbm_create_device(fd);CHECK(gbm);
    EGLDisplay d=eglGetPlatformDisplay(EGL_PLATFORM_GBM_KHR,gbm,NULL);
    CHECK(d!=EGL_NO_DISPLAY && eglInitialize(d,NULL,NULL));
    EGLint attrs[]={EGL_SURFACE_TYPE,EGL_WINDOW_BIT,EGL_RENDERABLE_TYPE,EGL_OPENGL_ES2_BIT,EGL_NONE};
    EGLConfig config;EGLint count;
    CHECK(eglChooseConfig(d,attrs,&config,1,&count)&&count);
    EGLint ctxattrs[]={EGL_CONTEXT_CLIENT_VERSION,2,EGL_NONE};
    CHECK(eglBindAPI(EGL_OPENGL_ES_API));
    EGLContext ctx=eglCreateContext(d,config,EGL_NO_CONTEXT,ctxattrs);
    CHECK(ctx!=EGL_NO_CONTEXT && eglMakeCurrent(d,EGL_NO_SURFACE,EGL_NO_SURFACE,ctx));
    const char *r=(const char*)glGetString(GL_RENDERER);
    CHECK(r && (strcasestr(r,"mali")||strcasestr(r,"lima")));
    printf("GPU=%s %dx%d brightness=%d n=%d\n",r,REC_W,REC_H,shown_light,n);
    uint8_t *rgb=malloc(REC_ART*REC_ART*3);CHECK(rgb);
    for(int y=0;y<REC_ART;y++)for(int x=0;x<REC_ART;x++){
        uint8_t *p=rgb+3*(y*REC_ART+x);
        p[0]=x/3;p[1]=y/3;p[2]=((x/37+y/43)&1)?215:39;
    }
    rec_prepare(rgb);free(rgb);
    DiscGPU g={0};disc_setup(&g,gbm);
    printf("linear ABGR8888 pitches=%d,%d\n",g.slot[0].pitch,g.slot[1].pitch);
    Surface cpu[2];
    for(int i=0;i<2;i++){
        cpu[i]=(Surface){W*4,calloc(H,W*4)};CHECK(cpu[i].map);
        rec_draw(&cpu[i],1,0.,0,i,0.);
    }
    int ok=1;
    double time[2][4096],total[2]={0},work[2]={0};
    for(int i=-8;i<n;i++){
        int side=(i+8)&1;
        double angle=i<0?(i+8)*.7183:i*.349065850398866/60.;
        for(int j=0;j<2;j++){
            int k=j^side;
            double c=ms(CLOCK_PROCESS_CPUTIME_ID),start=ms(CLOCK_MONOTONIC);
            if(k)disc_render(&g,side,angle,shown_light);
            else rec_draw(&cpu[side],0,angle,0,side,0.);
            double t=ms(CLOCK_MONOTONIC)-start;
            if(i>=0){work[k]+=ms(CLOCK_PROCESS_CPUTIME_ID)-c;total[k]+=t;time[k][i]=t;}
        }
        CHECK(glGetError()==GL_NO_ERROR);
        if(i<0||i==n-1)ok&=compare(&g.slot[side],&cpu[side],angle);
    }
    for(int k=0;k<2;k++){
        qsort(time[k],n,sizeof(double),order);
        printf("%s mean_ms=%.3f p50=%.3f p95=%.3f p99=%.3f max=%.3f cpu_ms/frame=%.3f\n",
            k?"GPU":"CPU",total[k]/n,time[k][(50*n-1)/100],time[k][(95*n-1)/100],
            time[k][(99*n-1)/100],time[k][n-1],work[k]/n);
        free(cpu[k].map);
    }
    disc_destroy(&g);
    eglMakeCurrent(d,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);
    eglDestroyContext(d,ctx);eglTerminate(d);gbm_device_destroy(gbm);close(fd);
    return ok?0:3;
}
