// Off-screen only. Never request a primary DRM node or modeset.
// gcc -O3 bench_lima.c -lgbm -lEGL -lGLESv2 -o bench_lima
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <gbm.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <time.h>

#define REQUIRE(x) do {if(!(x)){fprintf(stderr,"failed line %d %s (egl %x,gl %x)\n",__LINE__,#x,eglGetError(),glGetError());exit(2);}}while(0)
#include <GLES2/gl2ext.h>
#include <linux/dma-buf.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
static struct gbm_device *gpu;
static struct gbm_bo *bo;
static EGLImageKHR image;
static int prime, stride;
static uint8_t *map;
static void attach(int w, int h){
    bo=gbm_bo_create(gpu,w,h,GBM_FORMAT_ABGR8888,GBM_BO_USE_LINEAR|GBM_BO_USE_RENDERING);
    REQUIRE(bo);
    prime=gbm_bo_get_fd(bo);
    stride=gbm_bo_get_stride(bo);
    REQUIRE(prime>=0&&stride>=w*4);
    EGLint keys[]={EGL_WIDTH,w,EGL_HEIGHT,h,EGL_LINUX_DRM_FOURCC_EXT,GBM_FORMAT_ABGR8888,
        EGL_DMA_BUF_PLANE0_FD_EXT,prime,EGL_DMA_BUF_PLANE0_OFFSET_EXT,0,
        EGL_DMA_BUF_PLANE0_PITCH_EXT,stride,EGL_NONE};
    PFNEGLCREATEIMAGEKHRPROC create=(PFNEGLCREATEIMAGEKHRPROC)eglGetProcAddress("eglCreateImageKHR");
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC bind=(PFNGLEGLIMAGETARGETTEXTURE2DOESPROC)eglGetProcAddress("glEGLImageTargetTexture2DOES");
    REQUIRE(create && bind);
    image=create(eglGetCurrentDisplay(),EGL_NO_CONTEXT,EGL_LINUX_DMA_BUF_EXT,NULL,keys);
    REQUIRE(image!=EGL_NO_IMAGE_KHR);
    bind(GL_TEXTURE_2D,image);
    REQUIRE(glGetError()==GL_NO_ERROR);
    map=mmap(NULL,stride*h,PROT_READ,MAP_SHARED,prime,0);
    REQUIRE(map!=MAP_FAILED);
}
static void detach(int h){
    PFNEGLDESTROYIMAGEKHRPROC destroy=(PFNEGLDESTROYIMAGEKHRPROC)eglGetProcAddress("eglDestroyImageKHR");
    REQUIRE(destroy); destroy(eglGetCurrentDisplay(),image);
    munmap(map,stride*h);close(prime);gbm_bo_destroy(bo);
}
static double ms(void){
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC,&ts);
    return ts.tv_sec*1e3+ts.tv_nsec/1e6;
}
static GLuint shader(unsigned kind,const char *text){
    GLuint s=glCreateShader(kind); GLint ok;
    glShaderSource(s,1,&text,NULL);glCompileShader(s);
    glGetShaderiv(s,GL_COMPILE_STATUS,&ok);
    REQUIRE(ok);
    return s;
}
static int order(const void *x,const void *y){
    double d=*(double*)x-*(double*)y;
    return (d>0)-(d<0);
}
static void trial(int w,int h,int readout){
    // Alternating red/blue sides catch stale contents and a black render target.
    const char *vs="attribute vec2 pos;varying vec2 uv;uniform float k;"
                   "void main(){uv=(pos*vec2(k,1.)+1.)*.5;gl_Position=vec4(pos,0.,1.);}";
    const char *fs="precision mediump float; varying vec2 uv;uniform sampler2D img;"
                   "void main(){gl_FragColor=texture2D(img,uv);}";
    GLuint v=shader(GL_VERTEX_SHADER,vs), f=shader(GL_FRAGMENT_SHADER,fs);
    GLuint p=glCreateProgram(); glAttachShader(p,v);glAttachShader(p,f);
    glBindAttribLocation(p,0,"pos"); glLinkProgram(p);
    GLint ok; glGetProgramiv(p,GL_LINK_STATUS,&ok); REQUIRE(ok);glUseProgram(p);
    GLfloat vertices[]={-1,-1,1,-1,-1,1,1,1};
    glVertexAttribPointer(0,2,GL_FLOAT,GL_FALSE,0,vertices);
    glEnableVertexAttribArray(0);
    int dir=glGetUniformLocation(p,"k");
    GLuint fb,tex[2];glGenTextures(2,tex);
    glGenFramebuffers(1,&fb);glBindFramebuffer(GL_FRAMEBUFFER,fb);
    uint8_t *data=malloc((size_t)w*h*4);REQUIRE(data);
    for(int y=0;y<h;y++)for(int x=0;x<w;x++){
        int i=(y*w+x)*4;data[i]=x<w/2?248:7; data[i+1]=y%239;
        data[i+2]=x>=w/2?248:7;data[i+3]=255;
    }
    for(int i=1;i>=0;i--){
        glBindTexture(GL_TEXTURE_2D,tex[i]);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_CLAMP_TO_EDGE);
        if(readout==2 && i)attach(w,h);else glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,w,h,0,GL_RGBA,GL_UNSIGNED_BYTE,i?NULL:data);
        if(i)glFramebufferTexture2D(GL_FRAMEBUFFER,GL_COLOR_ATTACHMENT0,GL_TEXTURE_2D,tex[i],0);
    }
    REQUIRE(glCheckFramebufferStatus(GL_FRAMEBUFFER)==GL_FRAMEBUFFER_COMPLETE);
    glViewport(0,0,w,h);double t[40];
    for(int i=-4;i<40;i++){
        double start=ms();
        glUniform1f(dir,i%2?-1.f:1.f);
        glDrawArrays(GL_TRIANGLE_STRIP,0,4);
        if(readout==1)glReadPixels(0,0,w,h,GL_RGBA,GL_UNSIGNED_BYTE,data);
        glFinish();
        if(readout==2){
            struct dma_buf_sync sync={.flags=DMA_BUF_SYNC_START|DMA_BUF_SYNC_READ};
            REQUIRE(!ioctl(prime,DMA_BUF_IOCTL_SYNC,&sync));
            for(int y=0;y<h;y++)memcpy(data+y*w*4,map+y*stride,w*4);
            sync.flags=DMA_BUF_SYNC_END|DMA_BUF_SYNC_READ;
            REQUIRE(!ioctl(prime,DMA_BUF_IOCTL_SYNC,&sync));
        }
        double dur=ms()-start;
        if(i>=0)t[i]=dur;
        uint8_t sample[4];int x=w/5;
        if(readout)memcpy(sample,data+4*((h/2)*w+x),4);
        else glReadPixels(x,h/2,1,1,GL_RGBA,GL_UNSIGNED_BYTE,sample);
        REQUIRE(glGetError()==GL_NO_ERROR);
        REQUIRE(sample[i%2?2:0]>220 && sample[3]==255 && sample[i%2?0:2]<25);
    }
    qsort(t,40,sizeof(double),order);
    printf("%dx%d readback=%d ms median=%.3f p95=%.3f max=%.3f pixels=OK\n",w,h,readout,t[20],t[37],t[39]);
    if(readout==2)detach(h);
    free(data);glDeleteTextures(2,tex);glDeleteFramebuffers(1,&fb);
    glUseProgram(0);glDeleteProgram(p);glDeleteShader(v);glDeleteShader(f);
}
int main(void){
    setbuf(stdout,NULL);
    int fd=open("/dev/dri/renderD129",O_RDWR|O_CLOEXEC); REQUIRE(fd>=0);
    struct gbm_device *gbm=gbm_create_device(fd); REQUIRE(gbm);
    EGLDisplay d=eglGetPlatformDisplay(EGL_PLATFORM_GBM_KHR,gbm,NULL);
    REQUIRE(d!=EGL_NO_DISPLAY && eglInitialize(d,NULL,NULL));
    EGLint attrs[]={EGL_SURFACE_TYPE,EGL_WINDOW_BIT,EGL_RENDERABLE_TYPE,EGL_OPENGL_ES2_BIT,EGL_NONE};
    EGLConfig config; EGLint count;
    REQUIRE(eglChooseConfig(d,attrs,&config,1,&count) && count);
    EGLint ctxattrs[]={EGL_CONTEXT_CLIENT_VERSION,2,EGL_NONE};
    REQUIRE(eglBindAPI(EGL_OPENGL_ES_API));
    EGLContext ctx=eglCreateContext(d,config,EGL_NO_CONTEXT,ctxattrs);
    REQUIRE(ctx!=EGL_NO_CONTEXT && eglMakeCurrent(d,EGL_NO_SURFACE,EGL_NO_SURFACE,ctx));
    const char *r=(const char*)glGetString(GL_RENDERER);
    printf("EGL: %s, GL: %s %s\n",eglQueryString(d,EGL_VENDOR),r,glGetString(GL_VERSION));
    REQUIRE(r && (strcasestr(r,"mali")||strcasestr(r,"lima")));
    gpu=gbm;
    trial(416,544,2);trial(1440,180,2);trial(1536,960,2);
    if(getenv("EXTENDED")){trial(1440,180,0);trial(1440,180,1);
    trial(640,640,1);trial(1536,960,0);trial(1536,960,1);}
    eglMakeCurrent(d,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);
    eglDestroyContext(d,ctx);eglTerminate(d);gbm_device_destroy(gbm);close(fd);
    return 0;
}
