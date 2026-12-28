// Offscreen, render node only. Link with -lgbm -lEGL -lGLESv2 -lm,
// build with -O3 -mcpu=cortex-a53 -fopenmp alongside rkdock.h and rkrecord.h.
// fd 3/4 are two caller-owned linear ARGB8888 surfaces. DISC_COMPACT
// uses dedicated 416x544 buffers, otherwise they are 2048x1536 subviews.
// fd 5 is an immutable RGB sleeve. stdin/out are binary, diagnostics stderr.
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <gbm.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stddef.h>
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

static GLuint compile_shader(GLenum type,const char *text){
    GLuint s=glCreateShader(type);
    glShaderSource(s,1,&text,NULL);
    glCompileShader(s);
    GLint ok=0;glGetShaderiv(s,GL_COMPILE_STATUS,&ok);
    if(!ok){char log[1024]={0};glGetShaderInfoLog(s,sizeof log,NULL,log);fprintf(stderr,"%s\n",log);}
    CHECK(ok);
    return s;
}

enum { DISC_X=704, DISC_Y=340, DISC_W=416, DISC_H=544, PAD=REC_START-DISC_X };
_Static_assert(REC_W+PAD==DISC_W && PAD==4 && REC_Y-REC_R==DISC_Y && REC_H==DISC_H,
               "unexpected record layout");
#if defined(DISC_COMPACT) && defined(DISC_FULL_FB)
#error "Choose either compact slots or a full-frame scissor"
#elif defined(DISC_COMPACT)
enum { PITCH=DISC_W*4, BUFFER_H=DISC_H, TARGET_W=DISC_W,TARGET_H=DISC_H,
       OFFSET=0,VIEW_X=0,VIEW_Y=0 };
#elif defined(DISC_FULL_FB)
// For drivers ignoring nonzero plane offsets, bind the whole image instead.
// No clear or invalidate is allowed on this path.
enum { PITCH=W*4, BUFFER_H=H, TARGET_W=W,TARGET_H=H,OFFSET=0,VIEW_X=DISC_X,VIEW_Y=DISC_Y };
#else
enum { PITCH=W*4, BUFFER_H=H, TARGET_W=DISC_W,TARGET_H=DISC_H,
       OFFSET=DISC_Y*PITCH+DISC_X*4,VIEW_X=0,VIEW_Y=0 };
#endif
#ifdef DISC_RAW_ABGR
// Treat a little-endian BGRA buffer as raw RGBA and write B to GL red.
#define DISC_FORMAT GBM_FORMAT_ABGR8888
#define CHANNELS "c"
#else
#define DISC_FORMAT GBM_FORMAT_ARGB8888
#define CHANNELS "c.bgra"
#endif

typedef struct {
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
static void disc_target(DiscSlot *s,int fd){
    struct stat st;
    CHECK(!fstat(fd,&st) && st.st_size>=(off_t)BUFFER_H*PITCH);
    EGLint keys[]={EGL_WIDTH,TARGET_W,EGL_HEIGHT,TARGET_H,EGL_LINUX_DRM_FOURCC_EXT,DISC_FORMAT,
        EGL_DMA_BUF_PLANE0_FD_EXT,fd,EGL_DMA_BUF_PLANE0_OFFSET_EXT,OFFSET,
        EGL_DMA_BUF_PLANE0_PITCH_EXT,PITCH,EGL_NONE};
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
    // rec_prepare has already converted the cover to padded BGRA.
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D,d->inputs[0]);
    glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,REC_STRIDE,REC_STRIDE,0,GL_RGBA,GL_UNSIGNED_BYTE,rec_image);
}
static void disc_setup(DiscGPU *d){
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
        "gl_FragColor=min(" CHANNELS ",vec4(1.))*dim.x+vec4(0.,0.,0.,dim.y);}";
    GLuint v=compile_shader(GL_VERTEX_SHADER,vs),f=compile_shader(GL_FRAGMENT_SHADER,fs);
    GLuint p=d->program=glCreateProgram();
    glAttachShader(p,v);glAttachShader(p,f);glBindAttribLocation(p,0,"pos");glLinkProgram(p);
    GLint ok;glGetProgramiv(p,GL_LINK_STATUS,&ok);CHECK(ok);
    glDeleteShader(v);glDeleteShader(f);glUseProgram(p);
    glUniform4f(glGetUniformLocation(p,"geom"),DISC_W,DISC_H,REC_X-DISC_X,REC_R);
    d->rotation=glGetUniformLocation(p,"rot");d->dim=glGetUniformLocation(p,"dim");
    CHECK(d->rotation>=0 && d->dim>=0);
    static const GLfloat vertices[]={-1,-1,1,-1,-1,1,1,1};
    glVertexAttribPointer(0,2,GL_FLOAT,GL_FALSE,0,vertices);
    glEnableVertexAttribArray(0);
    glDisable(GL_DITHER);glDisable(GL_BLEND);
    glViewport(VIEW_X,VIEW_Y,DISC_W,DISC_H);
    glEnable(GL_SCISSOR_TEST);
    glScissor(VIEW_X,VIEW_Y,DISC_W,DISC_H);
    for(int i=0;i<2;i++)disc_target(&d->slot[i],3+i);
    // The extra four columns must be dim-only, including the antialias mask.
    uint32_t *padded=calloc(DISC_H*DISC_W,sizeof(*padded));
    CHECK(padded);
    glGenTextures(3,d->inputs);
    const char *names[]={"sleeve","glass","gain"};
    for(int i=0;i<3;i++){
        glActiveTexture(GL_TEXTURE0+i);
        glBindTexture(GL_TEXTURE_2D,d->inputs[i]);
        sampler(i?GL_NEAREST:GL_LINEAR);
        glUniform1i(glGetUniformLocation(p,names[i]),i);
        if(i){
            for(int y=0;y<DISC_H;y++)
                memcpy(padded+y*DISC_W+PAD,i==1?rec_glass[y]:rec_gain[y],REC_W*4);
            glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,DISC_W,DISC_H,0,GL_RGBA,GL_UNSIGNED_BYTE,padded);
        }
    }
    free(padded);
    disc_upload(d);
    CHECK(glGetError()==GL_NO_ERROR);
}
static void disc_render(DiscGPU *d,int side,double angle,int light){
    int level=(100-light)*65535*78/10000>>8;
    double scale=32768.*REC_ART/REC_R,unit=1./(65536.*REC_STRIDE);
    glBindFramebuffer(GL_FRAMEBUFFER,d->slot[side].fb);
    glUniform2f(d->rotation,lround(cos(angle)*scale)*unit,lround(sin(angle)*scale)*unit);
    glUniform2f(d->dim,(256-level)/256.f,level/255.f);
#ifndef DISC_FULL_FB
    glClear(GL_COLOR_BUFFER_BIT);
#endif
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
    }
    glDeleteTextures(3,d->inputs);glUseProgram(0);glDeleteProgram(d->program);
}

typedef struct { int32_t side,light; double angle; } Request;
_Static_assert(sizeof(Request)==16 && offsetof(Request,angle)==8,"little-endian arm64 ABI");

static int next_frame(Request *r){
    size_t have=0;
    while(have<sizeof(*r)){
        ssize_t n=read(STDIN_FILENO,(unsigned char*)r+have,sizeof(*r)-have);
        if(n<0 && errno==EINTR)continue;
        if(!n && !have)return 0;
        CHECK(n>0);
        have+=(size_t)n;
    }
    CHECK((r->side==0 || r->side==1) && r->light>=20 && r->light<=100 && isfinite(r->angle));
    return 1;
}

int main(void){
    // Reserve the protocol descriptors before loading EGL or opening a node.
    CHECK(fcntl(3,F_GETFD)>=0 && fcntl(4,F_GETFD)>=0);
    struct stat st;
    const size_t bytes=REC_ART*REC_ART*3;
    CHECK(!fstat(5,&st) && S_ISREG(st.st_mode) && st.st_size==(off_t)bytes);
    void *rgb=mmap(NULL,bytes,PROT_READ,MAP_PRIVATE,5,0);
    CHECK(rgb!=MAP_FAILED);
    rec_prepare(rgb);
    CHECK(!munmap(rgb,bytes));
    close(5);
    CHECK(!setenv("MESA_SHADER_CACHE_DISABLE","true",1));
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
    DiscGPU g={0};
    disc_setup(&g);
    close(3);close(4);
    rec_clear();
    Request request;
    while(next_frame(&request)){
        disc_render(&g,request.side,request.angle,request.light);
        CHECK(glGetError()==GL_NO_ERROR);
        const uint32_t done=1;
        ssize_t n;
        do { n=write(STDOUT_FILENO,&done,sizeof done); } while(n<0 && errno==EINTR);
        CHECK(n==(ssize_t)sizeof done);
    }
    disc_destroy(&g);
    eglMakeCurrent(d,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);
    eglDestroyContext(d,ctx);eglTerminate(d);gbm_device_destroy(gbm);close(fd);
    return 0;
}
