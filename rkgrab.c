/* cc -O2 -Wall -fPIC -shared rkgrab.c -o rkgrab.so $(pkg-config --cflags --libs libdrm)
 * Test only. Caller owns an atomic KMS fd and pauses flips during this call.
 * Output is one tightly packed raw frame (no header). Return 0 or -errno.
 * No master acquisition, output connector/plane change or modeset permission.
 * RKGRAB_HALF=1 requests 1024x768 WB for a live 2048x1536 display on BSPs
 * whose writeback block is limited to 1920x1080 and half-height scaling.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>
#include <drm_fourcc.h>

#define LOG(...) do { fprintf(stderr, "rkgrab: " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define FOURCC(c) ((c) & 255), (((c) >> 8) & 255), (((c) >> 16) & 255), (((c) >> 24) & 255)

struct wb {
    uint32_t id, crtc_prop, fb_prop, fence_prop, formats, old_crtc;
};

struct fmt {
    uint32_t code, bpp, uv_div; /* 0 = packed; otherwise chroma rows = height / uv_div */
};

static const struct fmt choices[] = {
    { DRM_FORMAT_XRGB8888, 32, 0 }, { DRM_FORMAT_ARGB8888, 32, 0 },
    { DRM_FORMAT_XBGR8888, 32, 0 }, { DRM_FORMAT_ABGR8888, 32, 0 },
    { DRM_FORMAT_RGB888, 24, 0 },   { DRM_FORMAT_BGR888, 24, 0 },
    { DRM_FORMAT_NV12, 8, 2 },      { DRM_FORMAT_NV21, 8, 2 },
    { DRM_FORMAT_RGB565, 16, 0 },   { DRM_FORMAT_BGR565, 16, 0 },
    { DRM_FORMAT_NV16, 8, 1 },      { DRM_FORMAT_NV61, 8, 1 }
};

static int find_wb(int fd, uint32_t crtc, struct wb *wb)
{
    drmModeRes *res = drmModeGetResources(fd);
    if (!res) return -errno;
    int rc = -ENODEV;
    for (int i = 0; i < res->count_connectors; ++i) {
        /* Don't force a fresh HDMI probe on the live display. */
        drmModeConnector *c = drmModeGetConnectorCurrent(fd, res->connectors[i]);
        if (!c) continue;
        if (c->connector_type != DRM_MODE_CONNECTOR_WRITEBACK) {
            drmModeFreeConnector(c);
            continue;
        }
        *wb = (struct wb){ .id = c->connector_id };
        for (int j = 0; j < c->count_props; ++j) {
            drmModePropertyRes *p = drmModeGetProperty(fd, c->props[j]);
            if (!p) continue;
            if (!strcmp(p->name, "CRTC_ID")) {
                wb->crtc_prop = p->prop_id;
                wb->old_crtc = c->prop_values[j];
            } else if (!strcmp(p->name, "WRITEBACK_FB_ID")) {
                wb->fb_prop = p->prop_id;
            } else if (!strcmp(p->name, "WRITEBACK_OUT_FENCE_PTR")) {
                wb->fence_prop = p->prop_id;
            } else if (!strcmp(p->name, "WRITEBACK_PIXEL_FORMATS")) {
                wb->formats = c->prop_values[j];
            }
            drmModeFreeProperty(p);
        }
        LOG("Writeback-%u id=%u old_crtc=%u props crtc=%u fb=%u fence=%u blob=%u",
            c->connector_type_id, wb->id, wb->old_crtc, wb->crtc_prop, wb->fb_prop,
            wb->fence_prop, wb->formats);
        drmModeFreeConnector(c);
        if (wb->crtc_prop && wb->fb_prop && wb->fence_prop && wb->formats &&
                (!wb->old_crtc || wb->old_crtc == crtc)) {
            rc = 0;
            break;
        }
    }
    drmModeFreeResources(res);
    return rc;
}

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int wait_fence(int fence)
{
    struct pollfd p = { .fd = fence, .events = POLLIN };
    int64_t start = now_ms();
    for (;;) {
        int left = 650 - (int)(now_ms() - start);
        if (left <= 0) return -ETIMEDOUT;
        int n = poll(&p, 1, left);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return -errno;
        if (!n) return -ETIMEDOUT;
        LOG("out-fence fd=%d revents=0x%x after %lld ms", fence, p.revents,
            (long long)(now_ms() - start));
        return (p.revents & POLLIN) && !(p.revents & (POLLERR | POLLNVAL)) ? 0 : -EIO;
    }
}

#ifdef RKGRAB_CHECK
/* A hardware regression test can inspect pixels in memory without a raw file. */
extern int rkgrab_check(const uint8_t *, uint32_t, uint32_t, uint32_t, uint32_t);
#else
static int dump_raw(const char *file, const uint8_t *src, uint32_t rows,
                    uint32_t pitch, uint32_t row_bytes)
{
    int out = open(file, O_WRONLY | O_CREAT | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK, 0600);
    if (out < 0) return -errno;
    int rc = 0;
    struct stat st;
    if (fstat(out, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1) rc = -EINVAL;
    if (!rc && ftruncate(out, 0)) rc = -errno;
    for (uint32_t y = 0; !rc && y < rows; ++y) {
        uint32_t pos = 0;
        while (pos < row_bytes) {
            ssize_t n = write(out, src + (size_t)y * pitch + pos, row_bytes - pos);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) { rc = n ? -errno : -EIO; break; }
            pos += (uint32_t)n;
        }
    }
    if (close(out) && !rc) rc = -errno;
    return rc;
}

#endif

static int capture(int fd, uint32_t crtc, const struct wb *wb, const struct fmt *fmt,
                   uint32_t w, uint32_t h, const char *file, int *submitted)
{
    uint32_t rows = h + (fmt->uv_div ? h / fmt->uv_div : 0);
    uint32_t bytes = w * (fmt->bpp / 8), fb = 0;
    struct drm_mode_create_dumb bo = { .width = w, .height = rows, .bpp = fmt->bpp };
    int32_t fence = -1;
    int rc = 0;
    const char *stage = "alloc";
    drmModeAtomicReq *req = NULL;
    void *ptr = MAP_FAILED;
    if (fmt->uv_div && ((w | h) & 1)) return -EINVAL;
    if (drmIoctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, &bo)) return -errno;
    if (bo.pitch < bytes || (uint64_t)bo.pitch * rows > bo.size ||
            bo.size > SIZE_MAX || (uint64_t)bo.pitch * h > UINT32_MAX) {
        rc = -EOVERFLOW;
        goto done;
    }
    LOG("try %c%c%c%c %ux%u pitch=%u rows=%u", FOURCC(fmt->code), w, h, bo.pitch, rows);
    uint32_t handles[4] = { bo.handle }, pitches[4] = { bo.pitch }, offsets[4] = {0};
    if (fmt->uv_div) {
        handles[1] = bo.handle;
        pitches[1] = bo.pitch;
        offsets[1] = h * bo.pitch;
    }
    stage = "AddFB2";
    if (drmModeAddFB2(fd, w, h, fmt->code, handles, pitches, offsets, &fb, 0)) {
        rc = -errno; goto done;
    }
    stage = "map";
    struct drm_mode_map_dumb map = { .handle = bo.handle };
    if (drmIoctl(fd, DRM_IOCTL_MODE_MAP_DUMB, &map)) { rc = -errno; goto done; }
    ptr = mmap(NULL, bo.size, PROT_READ, MAP_SHARED, fd, map.offset);
    if (ptr == MAP_FAILED) { rc = -errno; goto done; }
    stage = "atomic properties";
    req = drmModeAtomicAlloc();
    if (!req || drmModeAtomicAddProperty(req, wb->id, wb->crtc_prop, crtc) < 0 ||
            drmModeAtomicAddProperty(req, wb->id, wb->fb_prop, fb) < 0) {
        rc = -ENOMEM; goto done;
    }
    stage = "TEST_ONLY";
    if (drmModeAtomicCommit(fd, req, DRM_MODE_ATOMIC_TEST_ONLY, NULL)) {
        rc = -errno; goto done;
    }
    stage = "WRITEBACK_OUT_FENCE_PTR";
    if (drmModeAtomicAddProperty(req, wb->id, wb->fence_prop, (uint64_t)(uintptr_t)&fence) < 0) {
        rc = -ENOMEM; goto done;
    }
    stage = "commit";
    if (drmModeAtomicCommit(fd, req, DRM_MODE_ATOMIC_NONBLOCK, NULL)) {
        rc = -errno; goto done;
    }
    *submitted = 1;
    stage = "fence";
    rc = fence < 0 ? -EPROTO : wait_fence(fence);
    if (rc) {
        LOG("writeback completion unconfirmed; no further KMS commits issued");
        goto done;
    }
    /* WRITEBACK_FB_ID is one-shot. Restore only the virtual connector link. */
    if (!wb->old_crtc) {
        drmModeAtomicReq *undo = drmModeAtomicAlloc();
        if (!undo || drmModeAtomicAddProperty(undo, wb->id, wb->crtc_prop, 0) < 0 ||
                drmModeAtomicCommit(fd, undo, DRM_MODE_ATOMIC_NONBLOCK, NULL))
            LOG("warning: writeback detach failed (%s)", strerror(errno));
        if (undo) drmModeAtomicFree(undo);
    }
#ifdef RKGRAB_CHECK
    (void)file;
    stage = "check";
    rc = rkgrab_check(ptr, w, h, bo.pitch, fmt->code);
#else
    stage = "file";
    rc = dump_raw(file, ptr, rows, bo.pitch, bytes);
    if (!rc) LOG("saved %ux%u fourcc=%c%c%c%c raw_stride=%u bytes=%llu", w, h,
                 FOURCC(fmt->code), bytes, (unsigned long long)rows * bytes);
#endif
done:
    if (rc) LOG("%s: %s", stage, strerror(-rc));
    if (fence >= 0) close(fence);
    if (req) drmModeAtomicFree(req);
    if (ptr != MAP_FAILED) munmap(ptr, bo.size);
    if (fb) drmModeRmFB(fd, fb);
    struct drm_mode_destroy_dumb destroy = { .handle = bo.handle };
    drmIoctl(fd, DRM_IOCTL_MODE_DESTROY_DUMB, &destroy);
    return rc;
}

int rkgrab(int drm_fd, uint32_t crtc_id, const char *file)
{
    if (drm_fd < 0 || !crtc_id || !file || !*file) return -EINVAL;
    if (drmSetClientCap(drm_fd, DRM_CLIENT_CAP_WRITEBACK_CONNECTORS, 1)) {
        int rc = -errno;
        LOG("WRITEBACK_CONNECTORS: %s (atomic fd required)", strerror(-rc));
        return rc;
    }
    drmModeCrtc *c = drmModeGetCrtc(drm_fd, crtc_id);
    if (!c) return -errno;
    uint32_t w = c->mode.hdisplay, h = c->mode.vdisplay;
    int active = c->mode_valid && w && h;
    drmModeFreeCrtc(c);
    LOG("CRTC %u %ux%u active=%d", crtc_id, w, h, active);
    if (!active) return -ENODEV;
    const char *half = getenv("RKGRAB_HALF");
    if (half && !strcmp(half, "1")) {
        if (w % 32 || h % 4) return -EINVAL;
        w /= 2;
        h /= 2;
        LOG("half-size writeback only: %ux%u", w, h);
    }
    struct wb wb = {0};
    int rc = find_wb(drm_fd, crtc_id, &wb);
    if (rc) { LOG("no usable writeback connector: %s", strerror(-rc)); return rc; }
    drmModePropertyBlobRes *blob = drmModeGetPropertyBlob(drm_fd, wb.formats);
    if (!blob) return -errno;
    const uint32_t *codes = blob->data;
    size_t count = blob->length / sizeof(*codes);
    for (size_t i = 0; i < count; ++i) LOG("supports %c%c%c%c", FOURCC(codes[i]));
    int submitted = 0;
    rc = -ENOTSUP;
    for (size_t i = 0; i < sizeof(choices) / sizeof(*choices) && !submitted; ++i) {
        for (size_t j = 0; j < count; ++j) {
            if (codes[j] != choices[i].code) continue;
            rc = capture(drm_fd, crtc_id, &wb, &choices[i], w, h, file, &submitted);
            break;
        }
    }
    drmModeFreePropertyBlob(blob);
    if (rc) LOG("failed rc=%d (%s)", rc, strerror(-rc));
    return rc;
}
