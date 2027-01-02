#ifndef SLINT_WEBPLANE_H
#define SLINT_WEBPLANE_H

#include "slint_codec_ipc.h"

/* Single presentation thread. Open applies desktop brightness (20..100).
 * Retain the current decoder frame and DMA-BUF until a successful blocking
 * show, hide, or close. Close before releasing it if hide fails. */
struct WebPlane;
struct WebPlane *webplane_open(int brightness);
/* Physical output pixels. Stage only, no DRM work until the next show.
 * Either negative coordinate hides the cursor. Capability can be lost if
 * the real three-plane composition fails its first atomic test. */
int webplane_pointer_ready(struct WebPlane *);
void webplane_pointer(struct WebPlane *,int x,int y);
int webplane_show(struct WebPlane *,int dmabuf_fd,const SlintCodecMsg *frame);
/* Sampled immediately after the current video flip. Returns 0 on success. */
int webplane_stamp(struct WebPlane *,uint64_t *seq,uint64_t *ns);
/* Remove only the video. Safe to call repeatedly. */
int webplane_hide(struct WebPlane *);
void webplane_close(struct WebPlane *);
/* Post-fork child only. Close inherited fd without issuing DRM requests. */
void webplane_child_detach(struct WebPlane *);

#endif
