/*
 * libdrmshim.so -- LD_PRELOAD interposer for the SPRD composer process.
 *
 * Purpose: the vendor hwcomposer.ud710.so is a drm_hwcomposer derivative and
 * calls drmModeAddFB2WithModifiers() from libdrm.so.  On the 5.15 mainline
 * sprd-drm driver that call fails with -EINVAL, so no DRM framebuffer is ever
 * created, no plane is bound to crtc-0, and the panel stays black.
 *
 * This shim logs the real arguments and, when the first attempt fails, retries
 * with progressively more conservative parameters (modifiers dropped, then
 * format forced to a plain linear XRGB8888 fourcc).  If a retry succeeds the
 * vendor HWC happily continues with a valid framebuffer id.
 *
 * Every other libdrm entry point is forwarded verbatim to the real libdrm.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <android/log.h>

#define TAG "drmShim"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, TAG, __VA_ARGS__)

typedef void* P;

static P (*r_drmModeGetResources)(int);
static P (*r_drmModeGetConnector)(int, uint32_t);
static P (*r_drmModeGetEncoder)(int, uint32_t);
static P (*r_drmModeGetCrtc)(int, uint32_t);
static P (*r_drmModeGetPlane)(int, uint32_t);
static P (*r_drmModeGetPlaneResources)(int);
static P (*r_drmModeGetProperty)(int, uint32_t);
static P (*r_drmModeObjectGetProperties)(int, uint32_t, uint32_t);
static P (*r_drmModeAtomicAlloc)(void);
static int (*r_drmModeAtomicAddProperty)(P, uint32_t, uint32_t, uint64_t);
static int (*r_drmModeAtomicCommit)(int, P, uint32_t, void*);
static void (*r_drmModeAtomicFree)(P);
static int (*r_drmModeConnectorSetProperty)(int, uint32_t, uint32_t, uint64_t);
static void (*r_drmModeFreeConnector)(P);
static void (*r_drmModeFreeCrtc)(P);
static void (*r_drmModeFreeEncoder)(P);
static void (*r_drmModeFreeObjectProperties)(P);
static void (*r_drmModeFreePlane)(P);
static void (*r_drmModeFreePlaneResources)(P);
static void (*r_drmModeFreeProperty)(P);
static void (*r_drmModeFreeResources)(P);
static int (*r_drmModeRmFB)(int, uint32_t);
static int (*r_drmPrimeFDToHandle)(int, int, uint32_t*);
static int (*r_drmSetClientCap)(int, uint64_t, uint64_t);
static int (*r_drmWaitVBlank)(int, P);
static int (*r_drmHandleEvent)(int, P);
static int (*r_drmIoctl)(int, unsigned long, void*);
static int (*r_drmModeAddFB2WithModifiers)(int, uint32_t, uint32_t, uint32_t,
                                           const uint32_t*, const uint32_t*,
                                           const uint32_t*, const uint64_t*,
                                           uint32_t*, uint32_t);

static void resolve(void) {
    static int done;
    if (done) return;
    done = 1;
    r_drmModeGetResources = (P(*)(int))dlsym(RTLD_NEXT, "drmModeGetResources");
    r_drmModeGetConnector = (P(*)(int, uint32_t))dlsym(RTLD_NEXT, "drmModeGetConnector");
    r_drmModeGetEncoder = (P(*)(int, uint32_t))dlsym(RTLD_NEXT, "drmModeGetEncoder");
    r_drmModeGetCrtc = (P(*)(int, uint32_t))dlsym(RTLD_NEXT, "drmModeGetCrtc");
    r_drmModeGetPlane = (P(*)(int, uint32_t))dlsym(RTLD_NEXT, "drmModeGetPlane");
    r_drmModeGetPlaneResources = (P(*)(int))dlsym(RTLD_NEXT, "drmModeGetPlaneResources");
    r_drmModeGetProperty = (P(*)(int, uint32_t))dlsym(RTLD_NEXT, "drmModeGetProperty");
    r_drmModeObjectGetProperties = (P(*)(int, uint32_t, uint32_t))dlsym(RTLD_NEXT, "drmModeObjectGetProperties");
    r_drmModeAtomicAlloc = (P(*)(void))dlsym(RTLD_NEXT, "drmModeAtomicAlloc");
    r_drmModeAtomicAddProperty = (int(*)(P, uint32_t, uint32_t, uint64_t))dlsym(RTLD_NEXT, "drmModeAtomicAddProperty");
    r_drmModeAtomicCommit = (int(*)(int, P, uint32_t, void*))dlsym(RTLD_NEXT, "drmModeAtomicCommit");
    r_drmModeAtomicFree = (void(*)(P))dlsym(RTLD_NEXT, "drmModeAtomicFree");
    r_drmModeConnectorSetProperty = (int(*)(int, uint32_t, uint32_t, uint64_t))dlsym(RTLD_NEXT, "drmModeConnectorSetProperty");
    r_drmModeFreeConnector = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreeConnector");
    r_drmModeFreeCrtc = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreeCrtc");
    r_drmModeFreeEncoder = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreeEncoder");
    r_drmModeFreeObjectProperties = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreeObjectProperties");
    r_drmModeFreePlane = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreePlane");
    r_drmModeFreePlaneResources = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreePlaneResources");
    r_drmModeFreeProperty = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreeProperty");
    r_drmModeFreeResources = (void(*)(P))dlsym(RTLD_NEXT, "drmModeFreeResources");
    r_drmModeRmFB = (int(*)(int, uint32_t))dlsym(RTLD_NEXT, "drmModeRmFB");
    r_drmPrimeFDToHandle = (int(*)(int, int, uint32_t*))dlsym(RTLD_NEXT, "drmPrimeFDToHandle");
    r_drmSetClientCap = (int(*)(int, uint64_t, uint64_t))dlsym(RTLD_NEXT, "drmSetClientCap");
    r_drmWaitVBlank = (int(*)(int, P))dlsym(RTLD_NEXT, "drmWaitVBlank");
    r_drmHandleEvent = (int(*)(int, P))dlsym(RTLD_NEXT, "drmHandleEvent");
    r_drmIoctl = (int(*)(int, unsigned long, void*))dlsym(RTLD_NEXT, "drmIoctl");
    r_drmModeAddFB2WithModifiers = (int(*)(int, uint32_t, uint32_t, uint32_t,
                                           const uint32_t*, const uint32_t*,
                                           const uint32_t*, const uint64_t*,
                                           uint32_t*, uint32_t))
            dlsym(RTLD_NEXT, "drmModeAddFB2WithModifiers");
    LOGI("resolved real libdrm (addfb2=%p)", (void*)r_drmModeAddFB2WithModifiers);
}

static const char* fourcc(uint32_t f, char* b) {
    b[0] = (char)(f & 0xff);
    b[1] = (char)((f >> 8) & 0xff);
    b[2] = (char)((f >> 16) & 0xff);
    b[3] = (char)((f >> 24) & 0xff);
    b[4] = 0;
    return b;
}

int drmModeAddFB2WithModifiers(int fd, uint32_t width, uint32_t height,
                               uint32_t pixel_format, const uint32_t handles[4],
                               const uint32_t pitches[4], const uint32_t offsets[4],
                               const uint64_t modifiers[4], uint32_t* buf_id,
                               uint32_t flags) {
    char fc[8];
    static int calls;
    int r, e;

    resolve();
    if (!r_drmModeAddFB2WithModifiers) return -EINVAL;

    r = r_drmModeAddFB2WithModifiers(fd, width, height, pixel_format, handles,
                                     pitches, offsets, modifiers, buf_id, flags);
    e = errno;

    if (calls < 12) {
        calls++;
        LOGI("addfb fmt=%s(0x%x) %ux%u pitch=%u off=%u h=%u mod=0x%llx flags=%u -> r=%d errno=%d",
             fourcc(pixel_format, fc), pixel_format, width, height,
             pitches ? pitches[0] : 0, offsets ? offsets[0] : 0,
             handles ? handles[0] : 0,
             modifiers ? (unsigned long long)modifiers[0] : 0ULL,
             flags, r, e);
    }
    if (r == 0) return 0;

    /* Attempt 1: drop the modifiers entirely (linear layout). */
    {
        static const uint64_t lin[4] = {0, 0, 0, 0};
        uint32_t id = 0;
        int r2 = r_drmModeAddFB2WithModifiers(fd, width, height, pixel_format,
                                              handles, pitches, offsets, lin, &id, 0);
        if (r2 == 0) {
            LOGI("addfb fallback A (no modifiers) OK id=%u", id);
            if (buf_id) *buf_id = id;
            return 0;
        }
        LOGI("addfb fallback A failed (%d errno=%d)", r2, errno);
    }

    /* Attempt 2: force a plain linear 32-bit fourcc. */
    {
        static const uint64_t lin[4] = {0, 0, 0, 0};
        const uint32_t cand[] = {0x34325241u, /* AR24 */
                                 0x34324241u, /* AB24 */
                                 0x34325258u, /* XR24 */
                                 0x34324258u};/* XB24 */
        unsigned i;
        for (i = 0; i < sizeof(cand) / sizeof(cand[0]); i++) {
            uint32_t id = 0;
            int r3 = r_drmModeAddFB2WithModifiers(fd, width, height, cand[i],
                                                  handles, pitches, offsets, lin, &id, 0);
            if (r3 == 0) {
                LOGI("addfb fallback B OK fourcc=0x%x id=%u", cand[i], id);
                if (buf_id) *buf_id = id;
                return 0;
            }
        }
        LOGI("addfb fallback B failed for all fourcc");
    }

    errno = e;
    return r;
}

/* ---- verbatim forwarding ---- */
P drmModeGetResources(int a) { resolve(); return r_drmModeGetResources(a); }
P drmModeGetConnector(int a, uint32_t b) { resolve(); return r_drmModeGetConnector(a, b); }
P drmModeGetEncoder(int a, uint32_t b) { resolve(); return r_drmModeGetEncoder(a, b); }
P drmModeGetCrtc(int a, uint32_t b) { resolve(); return r_drmModeGetCrtc(a, b); }
P drmModeGetPlane(int a, uint32_t b) { resolve(); return r_drmModeGetPlane(a, b); }
P drmModeGetPlaneResources(int a) { resolve(); return r_drmModeGetPlaneResources(a); }
P drmModeGetProperty(int a, uint32_t b) { resolve(); return r_drmModeGetProperty(a, b); }
P drmModeObjectGetProperties(int a, uint32_t b, uint32_t c) { resolve(); return r_drmModeObjectGetProperties(a, b, c); }
P drmModeAtomicAlloc(void) { resolve(); return r_drmModeAtomicAlloc(); }
int drmModeAtomicAddProperty(P a, uint32_t b, uint32_t c, uint64_t d) { resolve(); return r_drmModeAtomicAddProperty(a, b, c, d); }

int drmModeAtomicCommit(int fd, P req, uint32_t flags, void* user_data) {
    int r;
    resolve();
    r = r_drmModeAtomicCommit(fd, req, flags, user_data);
    {
        static int n;
        if (n < 12) {
            n++;
            LOGI("atomicCommit flags=0x%x -> r=%d errno=%d", flags, r, errno);
        }
    }
    return r;
}

void drmModeAtomicFree(P a) { resolve(); r_drmModeAtomicFree(a); }
int drmModeConnectorSetProperty(int a, uint32_t b, uint32_t c, uint64_t d) { resolve(); return r_drmModeConnectorSetProperty(a, b, c, d); }
void drmModeFreeConnector(P a) { resolve(); r_drmModeFreeConnector(a); }
void drmModeFreeCrtc(P a) { resolve(); r_drmModeFreeCrtc(a); }
void drmModeFreeEncoder(P a) { resolve(); r_drmModeFreeEncoder(a); }
void drmModeFreeObjectProperties(P a) { resolve(); r_drmModeFreeObjectProperties(a); }
void drmModeFreePlane(P a) { resolve(); r_drmModeFreePlane(a); }
void drmModeFreePlaneResources(P a) { resolve(); r_drmModeFreePlaneResources(a); }
void drmModeFreeProperty(P a) { resolve(); r_drmModeFreeProperty(a); }
void drmModeFreeResources(P a) { resolve(); r_drmModeFreeResources(a); }
int drmModeRmFB(int a, uint32_t b) { resolve(); return r_drmModeRmFB(a, b); }
int drmPrimeFDToHandle(int a, int b, uint32_t* c) { resolve(); return r_drmPrimeFDToHandle(a, b, c); }
int drmSetClientCap(int a, uint64_t b, uint64_t c) { resolve(); return r_drmSetClientCap(a, b, c); }
int drmWaitVBlank(int a, P b) { resolve(); return r_drmWaitVBlank(a, b); }
int drmHandleEvent(int a, P b) { resolve(); return r_drmHandleEvent(a, b); }
int drmIoctl(int a, unsigned long b, void* c) { resolve(); return r_drmIoctl(a, b, c); }
