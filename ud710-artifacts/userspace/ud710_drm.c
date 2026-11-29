/* ud710_drm.c -- validated DRM present path for the custom HWComposer.
 *
 * Everything here comes from measurements taken on the device through the root
 * serial shell (probe4/5/6), not from guesses:
 *
 *   connector 94 (DSI, connection=1), encoder 93 -> crtc 87,
 *   crtc 87 mode_valid=1 1200x1920 clock=153600,
 *   CREATE_DUMB fails above ~4 MB while the vendor HWC holds DRM master,
 *   SETCRTC returns EACCES unless we are the DRM master,
 *   legacy ADDFB + SETCRTC works as master (r=0, colour appeared),
 *   PRIME_FD_TO_HANDLE + ADDFB2 is the path for gralloc buffers.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#include <android/log.h>

#include "ud710_drm.h"

#define IOCTL_GETCONNECTOR       0xC05064A7UL
#define IOCTL_GETENCODER         0xC01464A6UL
#define IOCTL_GETCRTC            0xC06864A1UL
#define IOCTL_SETCRTC            0xC06864A2UL
#define IOCTL_CREATE_DUMB        0xC02064B2UL
#define IOCTL_MAP_DUMB           0xC01064B3UL
#define IOCTL_ADDFB              0xC01C64AEUL
#define IOCTL_ADDFB2             0xC06864B8UL
#define IOCTL_PAGE_FLIP          0xC01864B0UL
#define IOCTL_PRIME_FD_TO_HANDLE 0xC00C642EUL
#define IOCTL_SET_MASTER         0x0000641EUL
#define IOCTL_DROP_MASTER        0x0000641FUL

struct modeinfo {
    uint32_t clock;
    uint16_t hdisplay, hsync_start, hsync_end, htotal, hskew;
    uint16_t vdisplay, vsync_start, vsync_end, vtotal, vscan;
    uint32_t vrefresh, flags, type;
    char name[32];
};
struct get_connector {
    uint64_t encoders_ptr, modes_ptr, props_ptr, prop_values_ptr;
    uint32_t count_modes, count_props, count_encoders;
    uint32_t encoder_id, connector_id, connector_type, connector_type_id;
    uint32_t connection, mm_width, mm_height, subpixel, pad;
};
struct get_encoder {
    uint32_t encoder_id, encoder_type, crtc_id, possible_crtcs, possible_clones;
};
struct crtc {
    uint64_t set_connectors_ptr;
    uint32_t count_connectors, crtc_id, fb_id, x, y, gamma_size, mode_valid;
    struct modeinfo mode;
};
struct create_dumb { uint32_t height, width, bpp, flags, handle, pitch; uint64_t size; };
struct map_dumb { uint32_t handle, pad; uint64_t offset; };
struct fb_cmd { uint32_t fb_id, width, height, pitch, bpp, depth, handle; };
struct prime_handle { uint32_t handle, flags; int32_t fd; };
struct addfb2 {
    uint32_t fb_id, width, height, pixel_format, flags;
    uint32_t handles[4], pitches[4], offsets[4];
    uint64_t modifier[4];
};
struct page_flip { uint32_t crtc_id, fb_id, flags, reserved; uint64_t user_data; };

struct drm_state {
    int fd;
    int conn_id, crtc_id;
    struct modeinfo mode;
    uint32_t cur_fb;
    int have_mode;
    int splash_done;
};
static struct drm_state g;

#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, "UD710DRM", __VA_ARGS__)

static void* M(size_t n) {
    void* p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return p == MAP_FAILED ? NULL : p;
}

static int scan_ids(void) {
    struct get_connector* c = M(4096);
    struct get_encoder* e = M(4096);
    struct crtc* cr = M(4096);
    int id;
    if (!c || !e || !cr) return -1;

    g.conn_id = g.crtc_id = -1;
    for (id = 1; id <= 128 && g.conn_id < 0; id++) {
        memset(c, 0, sizeof(*c));
        c->connector_id = (uint32_t)id;
        if (ioctl(g.fd, IOCTL_GETCONNECTOR, c) < 0) continue;
        if (c->connection != 1) continue;
        g.conn_id = id;
        memset(e, 0, sizeof(*e));
        e->encoder_id = c->encoder_id;
        if (ioctl(g.fd, IOCTL_GETENCODER, e) == 0 && e->crtc_id)
            g.crtc_id = (int)e->crtc_id;
    }
    if (g.conn_id < 0) return -1;
    if (g.crtc_id < 0) {
        for (id = 1; id <= 128; id++) {
            memset(cr, 0, sizeof(*cr));
            cr->crtc_id = (uint32_t)id;
            if (ioctl(g.fd, IOCTL_GETCRTC, cr) == 0) { g.crtc_id = id; break; }
        }
    }
    if (g.crtc_id < 0) return -1;

    memset(cr, 0, sizeof(*cr));
    cr->crtc_id = (uint32_t)g.crtc_id;
    if (ioctl(g.fd, IOCTL_GETCRTC, cr) < 0) return -1;
    g.mode = cr->mode;
    g.have_mode = 1;
    LOGI("ids conn=%d crtc=%d mode=%ux%u", g.conn_id, g.crtc_id,
         g.mode.hdisplay, g.mode.vdisplay);
    return 0;
}

int ud710_drm_init(int width, int height) {
    (void)width; (void)height;
    if (g.fd > 0) return 0;
    g.fd = open("/dev/dri/card0", O_RDWR | O_CLOEXEC);
    if (g.fd < 0) { LOGI("open card0 errno=%d", errno); return -1; }
    if (ioctl(g.fd, IOCTL_SET_MASTER, 0) < 0)
        LOGI("SET_MASTER errno=%d (continuing)", errno);
    else
        LOGI("drm master acquired");
    if (scan_ids() < 0) { LOGI("scan_ids failed"); return -1; }
    return 0;
}

int ud710_drm_mode_info(int* w, int* h) {
    if (!g.have_mode) return -1;
    if (w) *w = g.mode.hdisplay;
    if (h) *h = g.mode.vdisplay;
    return 0;
}

int ud710_drm_splash(uint32_t color) {
    struct create_dumb* cd;
    struct map_dumb* md;
    struct fb_cmd* fb;
    struct crtc* sc;
    uint32_t* ch;
    void* m;
    int r;

    if (g.fd < 0 || !g.have_mode) return -1;
    if (g.splash_done) return 0;

    cd = M(4096); md = M(4096); fb = M(4096); sc = M(4096); ch = M(4096);
    if (!cd || !md || !fb || !sc || !ch) return -1;
    memset(cd, 0, sizeof(*cd));
    cd->width = g.mode.hdisplay; cd->height = g.mode.vdisplay; cd->bpp = 32;
    if (ioctl(g.fd, IOCTL_CREATE_DUMB, cd) < 0) {
        LOGI("CREATEDUMB errno=%d", errno);
        return -1;
    }
    memset(md, 0, sizeof(*md));
    md->handle = cd->handle;
    if (ioctl(g.fd, IOCTL_MAP_DUMB, md) < 0) { LOGI("MAPDUMB errno=%d", errno); return -1; }
    m = mmap(NULL, cd->size, PROT_READ | PROT_WRITE, MAP_SHARED, g.fd, (off_t)md->offset);
    if (m == MAP_FAILED) { LOGI("dumb mmap errno=%d", errno); return -1; }
    {
        uint32_t* px = (uint32_t*)m;
        size_t n = (size_t)(cd->pitch / 4) * cd->height, k;
        for (k = 0; k < n; k++) px[k] = color;
    }
    msync(m, cd->size, MS_SYNC);
    munmap(m, cd->size);

    memset(fb, 0, sizeof(*fb));
    fb->width = cd->width; fb->height = cd->height; fb->pitch = cd->pitch;
    fb->bpp = 32; fb->depth = 24; fb->handle = cd->handle;
    if (ioctl(g.fd, IOCTL_ADDFB, fb) < 0) { LOGI("ADDFB errno=%d", errno); return -1; }

    ch[0] = (uint32_t)g.conn_id;
    memset(sc, 0, sizeof(*sc));
    sc->set_connectors_ptr = (uint64_t)(uintptr_t)ch;
    sc->count_connectors = 1;
    sc->crtc_id = (uint32_t)g.crtc_id;
    sc->fb_id = fb->fb_id;
    sc->mode_valid = 1;
    sc->mode = g.mode;
    r = ioctl(g.fd, IOCTL_SETCRTC, sc);
    if (r < 0) { LOGI("SETCRTC errno=%d", errno); return -1; }
    g.cur_fb = fb->fb_id;
    g.splash_done = 1;
    LOGI("splash modeset ok fb=%u", fb->fb_id);
    return 0;
}

int ud710_drm_present(const void* nh, int width, int height, int stride_px) {
    const char* h = (const char*)nh;
    struct prime_handle* ph;
    struct addfb2* fb;
    struct crtc* sc;
    struct page_flip* pf;
    uint32_t* ch;
    int fd, r, i;
    uint32_t w, hh, hfmt, hstride;
    static const uint32_t fmts[] = {
        0x34324241u /* ABGR8888 */, 0x34325241u /* ARGB8888 */,
        0x34325258u /* XRGB8888 */, 0x34324142u /* BGRA8888 */
    };

    if (g.fd < 0 || !g.have_mode || !nh) return -1;
    fd = *(const int*)(h + 0x0c);
    if (fd < 0) return -1;
    w = *(const uint32_t*)(h + 0x24);
    hh = *(const uint32_t*)(h + 0x28);
    hfmt = *(const uint32_t*)(h + 0x2c);
    hstride = *(const uint32_t*)(h + 0x44);
    if (w == 0 || w > 4096) w = (uint32_t)width;
    if (hh == 0 || hh > 4096) hh = (uint32_t)height;
    if (hstride == 0 || hstride > 4096) hstride = w;
    (void)hfmt;

    ph = M(4096); fb = M(4096); sc = M(4096); pf = M(4096); ch = M(4096);
    if (!ph || !fb || !sc || !pf || !ch) return -1;

    memset(ph, 0, sizeof(*ph));
    ph->fd = fd;
    if (ioctl(g.fd, IOCTL_PRIME_FD_TO_HANDLE, ph) < 0) {
        static int once;
        if (!once) { once = 1; LOGI("PRIME errno=%d", errno); }
        return -1;
    }

    for (i = 0; i < 4; i++) {
        memset(fb, 0, sizeof(*fb));
        fb->width = w; fb->height = hh;
        fb->pixel_format = fmts[i];
        fb->handles[0] = ph->handle;
        fb->pitches[0] = hstride * 4;
        r = ioctl(g.fd, IOCTL_ADDFB2, fb);
        if (r == 0) break;
    }
    if (i == 4) {
        static int once2;
        if (!once2) { once2 = 1; LOGI("ADDFB2 all fmt failed errno=%d", errno); }
        return -1;
    }

    if (g.cur_fb && g.cur_fb != fb->fb_id) {
        memset(pf, 0, sizeof(*pf));
        pf->crtc_id = (uint32_t)g.crtc_id;
        pf->fb_id = fb->fb_id;
        if (ioctl(g.fd, IOCTL_PAGE_FLIP, pf) == 0) {
            g.cur_fb = fb->fb_id;
            return 0;
        }
    }

    ch[0] = (uint32_t)g.conn_id;
    memset(sc, 0, sizeof(*sc));
    sc->set_connectors_ptr = (uint64_t)(uintptr_t)ch;
    sc->count_connectors = 1;
    sc->crtc_id = (uint32_t)g.crtc_id;
    sc->fb_id = fb->fb_id;
    sc->mode_valid = 1;
    sc->mode = g.mode;
    if (ioctl(g.fd, IOCTL_SETCRTC, sc) < 0) {
        static int once3;
        if (!once3) { once3 = 1; LOGI("SETCRTC errno=%d", errno); }
        return -1;
    }
    g.cur_fb = fb->fb_id;
    return 0;
}

void ud710_drm_close(void) {
    if (g.fd > 0) {
        (void)ioctl(g.fd, IOCTL_DROP_MASTER, 0);
        close(g.fd);
        g.fd = -1;
    }
}

/* ------------------------------------------------------------------ */
/* dumb-buffer scanout (no PRIME import needed)                        */
/* ------------------------------------------------------------------ */

static void*   s_map;
static uint64_t s_size;
static uint32_t s_pitch, s_dumb, s_fb, s_shown;

int ud710_drm_alloc_scanout(void) {
    struct create_dumb* cd;
    struct map_dumb* md;
    struct fb_cmd* fb;
    int r;

    if (s_map) return 0;
    if (g.fd < 0 || !g.have_mode) return -1;

    cd = M(4096); md = M(4096); fb = M(4096);
    if (!cd || !md || !fb) return -1;

    memset(cd, 0, sizeof(*cd));
    cd->width = g.mode.hdisplay; cd->height = g.mode.vdisplay; cd->bpp = 32;
    if (ioctl(g.fd, IOCTL_CREATE_DUMB, cd) < 0) { LOGI("scanout CREATEDUMB errno=%d", errno); return -1; }
    s_dumb = cd->handle; s_pitch = cd->pitch; s_size = cd->size;

    memset(md, 0, sizeof(*md));
    md->handle = s_dumb;
    if (ioctl(g.fd, IOCTL_MAP_DUMB, md) < 0) { LOGI("scanout MAPDUMB errno=%d", errno); return -1; }

    s_map = mmap(NULL, s_size, PROT_READ | PROT_WRITE, MAP_SHARED, g.fd, (off_t)md->offset);
    if (s_map == MAP_FAILED) { s_map = NULL; LOGI("scanout mmap errno=%d", errno); return -1; }
    memset(s_map, 0, (size_t)s_size);

    memset(fb, 0, sizeof(*fb));
    fb->width = cd->width; fb->height = cd->height; fb->pitch = s_pitch;
    fb->bpp = 32; fb->depth = 24; fb->handle = s_dumb;
    r = ioctl(g.fd, IOCTL_ADDFB, fb);
    if (r < 0) { LOGI("scanout ADDFB errno=%d", errno); return -1; }
    s_fb = fb->fb_id;
    LOGI("scanout ready %ux%u pitch=%u fb=%u", cd->width, cd->height, s_pitch, s_fb);
    return 0;
}

int ud710_drm_push(const void* src, int src_stride_bytes) {
    struct crtc* sc;
    struct page_flip* pf;
    uint32_t* ch;
    const char* s = (const char*)src;
    char* d;
    int y, w, cw;

    if (!src) return -1;
    if (!s_map && ud710_drm_alloc_scanout() < 0) return -1;

    w = (int)g.mode.hdisplay;
    cw = w * 4;
    if (src_stride_bytes > 0 && cw > src_stride_bytes) cw = src_stride_bytes;
    if ((uint32_t)cw > s_pitch) cw = (int)s_pitch;
    if (cw <= 0) return -1;

    d = (char*)s_map;
    for (y = 0; y < (int)g.mode.vdisplay; y++)
        memcpy(d + (size_t)y * s_pitch, s + (size_t)y * (size_t)src_stride_bytes, (size_t)cw);

    if (!s_shown) {
        sc = M(4096); ch = M(4096);
        if (!sc || !ch) return -1;
        ch[0] = (uint32_t)g.conn_id;
        memset(sc, 0, sizeof(*sc));
        sc->set_connectors_ptr = (uint64_t)(uintptr_t)ch;
        sc->count_connectors = 1;
        sc->crtc_id = (uint32_t)g.crtc_id;
        sc->fb_id = s_fb;
        sc->mode_valid = 1;
        sc->mode = g.mode;
        if (ioctl(g.fd, IOCTL_SETCRTC, sc) < 0) { LOGI("scanout SETCRTC errno=%d", errno); return -1; }
        s_shown = 1;
        g.cur_fb = s_fb;
        return 0;
    }

    pf = M(4096);
    if (!pf) return -1;
    memset(pf, 0, sizeof(*pf));
    pf->crtc_id = (uint32_t)g.crtc_id;
    pf->fb_id = s_fb;
    if (ioctl(g.fd, IOCTL_PAGE_FLIP, pf) < 0) {
        /* fall back to a full modeset if the flip is refused */
        sc = M(4096); ch = M(4096);
        if (!sc || !ch) return -1;
        ch[0] = (uint32_t)g.conn_id;
        memset(sc, 0, sizeof(*sc));
        sc->set_connectors_ptr = (uint64_t)(uintptr_t)ch;
        sc->count_connectors = 1;
        sc->crtc_id = (uint32_t)g.crtc_id;
        sc->fb_id = s_fb;
        sc->mode_valid = 1;
        sc->mode = g.mode;
        if (ioctl(g.fd, IOCTL_SETCRTC, sc) < 0) return -1;
    }
    return 0;
}
