// Linux AArch64, offscreen only. See load_assets for the two fixture profiles.
// gcc -O3 -mcpu=cortex-a53 -DWINDOW_FX -fopenmp -pthread -ffunction-sections -fdata-sections
//     -Inative -I/usr/include/libdrm benchmarks/bench_mv.c -Wl,--gc-sections -l:libzstd.so.1 -lm -o clip
// OMP_WAIT_POLICY=PASSIVE OMP_DYNAMIC=FALSE ./clip --no-pet --bench 132 <motion.dat
// Repeat with --raw | sha256sum for byte equivalence of every BGRA lyric pane.
// --bench-mv with OMP_THREAD_LIMIT=1 isolates the single MV worker.
#define main rkstage_main
#include "rkstage.c"
#undef main

static int load_assets(int no_pet){
    if(no_pet){
        struct stat st;
        if(!lstat("lyric-pet.zst",&st) || errno!=ENOENT){
            fputs("--no-pet requires a directory without lyric-pet.zst\n",stderr);
            return 2;
        }
        mv_load_for_owner(geteuid());
    }else{
        pet_load();
        if(!pet_ready){
            fputs("missing, unsafe or invalid lyric-pet.zst\n",stderr);
            return 2;
        }
        mv_load();
    }
    if(!movie.ready){
        fputs("missing, unsafe or invalid lyric-scenes.zst\n",stderr);
        return 2;
    }
    // The production renderer falls back to a blank plate on decode errors.
    // Reject every blank plate here, even when the input uses only one layout.
    for(int j=0;j<9;j++){
        int i=0;
        while(i<MV_PX && !movie.scenes[j][i])i++;
        if(i==MV_PX){
            fprintf(stderr,"empty or invalid scene %d\n",j);
            return 5;
        }
    }
    return 0;
}

// A synthetic sleeve, no file, decoder, audio or display. Match rec_draw's
// normal four-worker team, with the MV in a single worker beside the disc.
static int prepare_cover(void){
    unsigned char *rgb=malloc(REC_ART*REC_ART*3);
    if(!rgb)return 2;
    for(int y=0;y<REC_ART;y++)for(int x=0;x<REC_ART;x++){
        unsigned char *p=rgb+3*(y*REC_ART+x);
        p[0]=x;p[1]=y;p[2]=x^y;
    }
    rec_prepare(rgb);
#if defined(DISC_CHECK) && defined(SLINT_GPU_DISC)
    if(getenv("MV_GPU")){
        int fd=memfd_create("test-disc",MFD_CLOEXEC|MFD_ALLOW_SEALING);
        size_t len=REC_ART*REC_ART*3;
        if(fd<0 || write(fd,rgb,len)!=(ssize_t)len ||
           fcntl(fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_SHRINK|F_SEAL_GROW|F_SEAL_SEAL))return 2;
        disc_begin(fd);
        close(fd);
    }
#endif
    free(rgb);
    return 0;
}

static int by_cost(const void *a,const void *b){
    double x=*(const double *)a,y=*(const double *)b;
    return (x>y)-(x<y);
}
static double cpu_ms(void){
    struct timespec t;
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID,&t);
    return t.tv_sec*1000.+t.tv_nsec*1e-6;
}
static void report(double *cost,int n,double cpu,int full){
    double sum=0,first=cost[0];
    int over=0;
    for(int i=0;i<n;i++){
        sum+=cost[i];
        over+=cost[i]>1000./60;
    }
    qsort(cost,n,sizeof(*cost),by_cost);
    // Nearest-rank percentiles include the two first-use buffer clears.
    fprintf(stderr,"offscreen=%s frames=%d first_ms=%.3f mean_ms=%.3f "
            "p50_ms=%.3f p95_ms=%.3f p99_ms=%.3f max_ms=%.3f "
            "over_16.67ms=%d cpu_ms_per_frame=%.3f\n",
            full?"disc+mv+meter":"mv",n,first,sum/n,cost[(50*n-1)/100],
            cost[(95*n-1)/100],cost[(99*n-1)/100],cost[n-1],over,cpu/n);
}

int main(int argc,char **argv){
    int no_pet=0,frames=0,bench=0,raw=0;
    for(int i=1;i<argc;i++){
        if(!no_pet && !strcmp(argv[i],"--no-pet")){no_pet=1;continue;}
        if(!bench && !strcmp(argv[i],"--bench")){bench=1;continue;}
        if(!bench && !strcmp(argv[i],"--bench-mv")){bench=2;continue;}
        if(!raw && !strcmp(argv[i],"--raw")){raw=1;continue;}
        char *end;
        long n=strtol(argv[i],&end,10);
        if(frames || *end || n<1 || n>480){
            fputs("usage: clip [--no-pet] [--bench|--bench-mv [--raw]] [1..480]\n",stderr);
            return 9;
        }
        frames=(int)n;
    }
    if(raw && !bench)return 9;
    if(!frames)frames=bench?132:1;
    int failure=load_assets(no_pet);
    if(failure)return failure;
    Surface buf={.pitch=W*4,.map=calloc(H,W*4)};
    uint8_t *sides[2]={buf.map,calloc(H,W*4)};
    if(!sides[1])return 2;
    unsigned char *data=malloc(5*WORD_SIZE+sizeof(solo.cue));
    playing.accent=0x7ad6ff;playing.words=1;
    if(!data||!buf.map)return 2;
    int count=0,check_only=getenv("CHECK_ONLY")!=NULL;
    enum { MAX_SAMPLES=131072 };
    double *cost=bench && !raw?malloc(MAX_SAMPLES*sizeof(*cost)):NULL;
    double cpu=0.;
    if(bench && !raw && !cost)return 2;
    if(bench==1 && prepare_cover())return 2;
    shown_light=bench?58:100;
    int level=(100-shown_light)*65535*78/10000>>8;
    int paced=bench && getenv("MV_PACE")!=NULL;
    double origin=now();
    for(int id;(id=getchar())!=EOF;){
        if(bench && count>=MAX_SAMPLES/frames)return 12;
        if(fread(data,5*WORD_SIZE+sizeof(solo.cue),1,stdin)!=1)return 3;
        memcpy(playing.masks+WORD_SIZE,data,5*WORD_SIZE);
        lyrics_cues(data+5*WORD_SIZE);
        mv_plan(id);
        if(!movie.on)return 4;
        int n=solo.count;
        for(int j=0;j<n;j++){
            MVBox b=movie.glyph[j];
            if(b.x-b.w*.5f<0||b.x+b.w*.5f>MV_W||b.y-b.h*.5f<0||b.y+b.h*.5f>MV_H)return 6;
        }
        for(int f=0;f<frames;f++){
            solo.at=frames==1?solo.cue[n-1].end*.36:1000.*f/60.;
            if(frames==1 && !bench){
                // Compare the opening pet with a pet-free frame. Without a pet,
                // compare visible glyphs against the exact same animated sky.
                unsigned char *mask=playing.masks+3*WORD_SIZE;
                if(no_pet)memset(mask,0,WORD_SIZE);
                else {solo.at=55;pet_ready=0;}
                mv_draw(&buf,0,4.,0);
                if(no_pet)memcpy(mask,data+2*WORD_SIZE,WORD_SIZE);
                else pet_ready=1;
                uint32_t *comparison=malloc(MV_PX*4);
                if(!comparison)return 10;
                for(int j=0;j<MV_H;j++)memcpy(comparison+j*MV_W,mv_line(&buf,j),MV_W*4);
                mv_draw(&buf,1,4.,0);
                int changed=0;
                for(int j=0;j<MV_H;j++){
                    uint32_t *row=mv_line(&buf,j);
                    for(int x=0;x<MV_W;x++)changed+=(comparison[j*MV_W+x]!=row[x]);
                }
                free(comparison);
                if(changed<80){
                    fprintf(stderr,"%s, id=%d\n",no_pet?"no visible lyrics":"no pet on opening",id);
                    return 11;
                }
                solo.at=solo.cue[n-1].end*.36;
            }
            int sample=count*frames+f;
            int side=(bench?sample:f)&1;
            buf.map=sides[side];
            // Derive animation time from the frame index, never benchmark
            // speed. Input reads, shaping, validation and output are untimed.
            double stamp=sample/60.;
            if(paced){
                double due=origin+stamp;
                struct timespec t={.tv_sec=(time_t)due,.tv_nsec=(long)((due-floor(due))*1e9)};
                while(clock_nanosleep(CLOCK_MONOTONIC,TIMER_ABSTIME,&t,NULL)==EINTR){}
            }
            int moving=1;
#if defined(DISC_CHECK) && defined(SLINT_GPU_DISC)
            if(getenv("MV_FAILURE") && sample==80 && disc.child>0)
                kill(disc.child,SIGKILL);
            if(getenv("MV_VARIATION")){
                moving=sample%120>=10;
                int light=(sample/80%3==0)?20:(sample/80%3==1)?100:58;
                if(shown_light!=light){
                    shown_light=light;
                    level=(100-shown_light)*65535*78/10000>>8;
                    fx.drawn[0]=fx.drawn[1]=0;
                }
            }
#else
            (void)moving;
#endif
            playing.peak=(sample*11)&255;
            double begin_cpu=cost?cpu_ms():0.,begin=cost?now():0.;
            if(bench==1){
                double angle=fmod(stamp*.349065850398866,6.283185307179586);
#if defined(DISC_CHECK) && defined(SLINT_GPU_DISC)
                record_frame(&buf,!fx.drawn[side],angle,1,side,stamp,moving,level);
#else
                rec_draw(&buf,!fx.drawn[side],angle,1,side,stamp);
#endif
                beat_draw(&buf,side,stamp,level);
            }else mv_draw(&buf,side,stamp,level);
            if(cost){
                cost[sample]=(now()-begin)*1000.;
                cpu+=cpu_ms()-begin_cpu;
            }
#if defined(DISC_CHECK) && defined(SLINT_GPU_DISC)
            if(bench==1){
                uint32_t *p=(uint32_t *)(buf.map+REC_Y*buf.pitch);
                if((p[900]>>24)<253 || abs((int)(p[1121]>>24)-level)>1)return 13;
            }
#endif
            fx.drawn[side]=1;
            for(int y=0;y<MV_H;y++){
                uint32_t *p=mv_line(&buf,y);
                uint32_t guard=bench==1?(uint32_t)level<<24:0;
                if(p[-1]!=guard||p[MV_W]!=guard)return 7;
                if(raw){
                    if(fwrite(p,sizeof(*p),MV_W,stdout)!=MV_W)return 8;
                }else if(!bench && !check_only){
                    unsigned char line[MV_W*3];
                    for(int x=0;x<MV_W;x++){
                        unsigned q=p[x],a=255-(q>>24);
                        line[x*3]=((q>>16)&255)+(11+y/110)*a/255;
                        line[x*3+1]=((q>>8)&255)+(24+x/53)*a/255;
                        line[x*3+2]=(q&255)+(49+x/42)*a/255;
                    }
                    if(fwrite(line,1,sizeof line,stdout)!=sizeof line)return 8;
                }
            }
        }
        count++;
    }
    if(ferror(stdin) || fflush(stdout))return 8;
    if(count && cost)report(cost,count*frames,cpu,bench==1);
    fprintf(stderr,"MV %d compositions, %d frames\n",count,count*frames);
#if defined(DISC_CHECK) && defined(SLINT_GPU_DISC)
    if(bench==1){
        fprintf(stderr,"gpu=%d neon=%d live=%d\n",disc.hits,disc.misses,disc.sock>=0);
        int broken=getenv("MV_FAILURE") && disc.sock>=0;
        disc_stop();
        if(disc.child>0)waitpid(disc.child,NULL,0);
        if(broken || (getenv("MV_GPU") && disc.hits<1))return 14;
    }
#endif
    free(cost);
    free(data);
    free(sides[0]);
    free(sides[1]);
    return !count;
}
