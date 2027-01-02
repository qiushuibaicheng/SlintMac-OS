#pragma once
#include <stdint.h>
#include <libavutil/frame.h>
/* Decoded surface limits, independent of the active HDMI timing. */
#ifdef RKLINK
enum { VIDEO_SIDE=1920, VIDEO_PIXELS=1920*1088 };
#else
enum { VIDEO_SIDE=2560, VIDEO_PIXELS=2560*1440 };
#endif
static inline int video_size_ok(int w,int h)
{
    return w>=32 && h>=32 && w<=VIDEO_SIDE && h<=VIDEO_SIDE &&
           !((w|h)&1) && w*h<=VIDEO_PIXELS;
}

/* Desktop brightness in 20..100. 100 leaves the overlay planes untouched. */
int display_open(int brightness);
/* Consumes the frame reference on success. */
int display_frame(AVFrame *f);
/* Same ownership rule. 1 moves up, -1 down, 0 presents immediately. */
int display_slide(AVFrame *f, int direction);
/* 0 clears the optional overlay, 1 play, 2 loading, 3 end of list. */
void display_hint(int icon);
/* A negative position dismisses the seek overlay. Times are milliseconds. */
void display_progress(int64_t position_ms,int64_t duration_ms,int dragging);
void display_close(void);

#ifdef RKLINK
#include <stdint.h>
enum { RKLINK_KEYBOARD_ROWS=816, RKLINK_BAR_MAX=RKLINK_KEYBOARD_ROWS+44 };
/* Coordinates are millionths of the full image, width == height.
 * Stage immediately before display_frame/display_remote_frame if a new
 * picture is available. Read status after its successful presentation.
 * Otherwise crop the retained frame directly. 0 means committed. */
int display_remote_crop(int x,int y,int w,int h);
void display_remote_crop_stage(int x,int y,int w,int h);
int display_remote_crop_status(void);
int display_remote_bar(int source,int height,int patch);
/* Apply a same-size header patch at the next frame's vblank, when possible.
 * *patched is 1 for success, 0 for failure or -1 if a full bar is needed. */
int display_remote_frame(AVFrame *f,int source,int height,int patch,int *patched);
void display_remote_cursor(int x,int y,int touch,int with_frame);
int64_t display_previous_refresh(void);
void display_remote_flash(int x,int y,int w,int h,int with_frame);
#endif
