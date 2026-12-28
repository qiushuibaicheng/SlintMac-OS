#pragma once
#include <libavutil/frame.h>
/* Desktop brightness in 20..100. 100 leaves the overlay planes untouched. */
int display_open(int brightness);
/* Consumes the frame reference on success. */
int display_frame(AVFrame *f);
/* Same ownership rule. 1 moves up, -1 down, 0 presents immediately. */
int display_slide(AVFrame *f, int direction);
/* 0 clears the optional overlay, 1 play, 2 loading, 3 end of list. */
void display_hint(int icon);
void display_close(void);
