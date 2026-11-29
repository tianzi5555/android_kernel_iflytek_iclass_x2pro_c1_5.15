/*
 * hwcomposer_custom.c -- minimal HWC2 (HWComposer 2) device HAL for
 *                        Android 9 / API 28, "all client composition" baseline.
 *
 * Build (no AOSP headers required, NDK only):
 *
 *   aarch64-linux-android21-clang -shared -fPIC -O2 \
 *       -Wall -Wextra -Wno-unused-parameter \
 *       -o hwcomposer.custom.so hwcomposer_custom.c -llog
 *
 * Install as /vendor/lib64/hw/hwcomposer.<ro.hardware>.so  (ud710 on this board)
 * with the file_contexts label of the original file (HAL file, likely
 * u:object_r:vendor_file:s0 or a hwcomposer-specific type).
 *
 * DESIGN: every layer is reported as HWC2_COMPOSITION_CLIENT, so
 * SurfaceFlinger GPU-composites everything into its client target and this HAL
 * only has to push that one buffer to the panel.  Nothing is composed here,
 * but the client target MUST still reach the display -- see
 * hwc2_present_client_target(), which is where the DRM/KMS commit goes.
 */

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>
#include <sys/mman.h>

#if defined(__ANDROID__)
#include <android/log.h>
#define LOG_TAG "hwc2custom"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)
#else
#define LOGI(...)                              \
    do {                                       \
        fprintf(stderr, "[hwc2custom] ");      \
        fprintf(stderr, __VA_ARGS__);          \
        fprintf(stderr, "\n");                 \
    } while (0)
#define LOGE(...) LOGI(__VA_ARGS__)
#endif

#include "hwc2_abi.h"
#include "ud710_drm.h"
#include "probe.h"

#define TRACE_ENTER(nm) LOGI("CALL %s", nm)

/* ------------------------------------------------------------------ */
/* tunables: set to the real panel mode of the UD710 board             */
/* ------------------------------------------------------------------ */

#ifndef HWC2_PANEL_WIDTH
#define HWC2_PANEL_WIDTH 1200
#endif
#ifndef HWC2_PANEL_HEIGHT
#define HWC2_PANEL_HEIGHT 1920
#endif
#ifndef HWC2_PANEL_VSYNC_NS
#define HWC2_PANEL_VSYNC_NS 16666667 /* 60 Hz */
#endif
#ifndef HWC2_PANEL_DPI
#define HWC2_PANEL_DPI 280.0f
#endif

/* Fire vsync callbacks from a helper thread at the panel rate.
 * Set to 0 if the DRM vblank event path is used instead. */
#ifndef HWC2_SOFTWARE_VSYNC
#define HWC2_SOFTWARE_VSYNC 0
#endif

#define HWC2_PRIMARY_DISPLAY 0u
#define HWC2_PRIMARY_CONFIG 1u
#define HWC2_MAX_LAYERS 128
#define HWC2_BACKLIGHT_ON 408 /* /sys/class/backlight/sprd_backlight max=1030 */

#define UNUSED(x) (void)(x)

/* ------------------------------------------------------------------ */
/* state                                                              */
/* ------------------------------------------------------------------ */

typedef struct {
    hwc2_layer_t id;
    int in_use;

    buffer_handle_t buffer;
    int acquire_fence;

    int32_t composition;
    hwc_rect_t frame;
    hwc_frect_t crop;
    hwc_region_t visible; /* not retained, only logged */
    float alpha;
    int32_t blend;
    int32_t transform;
    uint32_t z;
    hwc_color_t color;
    int32_t dataspace;
} layer_rec_t;

typedef struct {
    /* base must be first: it is what we hand out as hwc2_device_t* */
    hwc2_device_t base;

    pthread_mutex_t lock;

    hwc2_layer_t next_layer_id;

    layer_rec_t layers[HWC2_MAX_LAYERS];

    /* primary display */
    int connected;
    int32_t power_mode;
    int32_t vsync_enabled;
    int validated;
    hwc2_config_t active_config;

    /* client target (SurfaceFlinger's GPU-composited output) */
    buffer_handle_t client_target;
    int client_target_fence;
    int32_t client_target_dataspace;

    /* output buffer / readback (virtual displays only) */
    buffer_handle_t output_buffer;

    /* callbacks */
    hwc2_callback_data_t hotplug_data;
    HWC2_PFN_HOTPLUG hotplug_fn;
    hwc2_callback_data_t refresh_data;
    HWC2_PFN_REFRESH refresh_fn;
    hwc2_callback_data_t vsync_data;
    HWC2_PFN_VSYNC vsync_fn;

    uint64_t frame_count;

#if HWC2_SOFTWARE_VSYNC
    pthread_t vsync_thread;
    int vsync_thread_running;
#endif
} hwc2_dev_t;

static hwc2_dev_t g_dev;

static hwc2_function_pointer_t g_functions[HWC2_FUNCTION_COUNT];

static void set_backlight(int value);

static int hwc2_close_dev(struct hw_device_t* device);

/* ------------------------------------------------------------------ */
/* helpers                                                            */
/* ------------------------------------------------------------------ */

static layer_rec_t* find_layer(hwc2_layer_t id) {
    size_t i;
    for (i = 0; i < HWC2_MAX_LAYERS; i++) {
        if (g_dev.layers[i].in_use && g_dev.layers[i].id == id) {
            return &g_dev.layers[i];
        }
    }
    return NULL;
}

static void close_fence(int* fd) {
    if (*fd >= 0) {
        close(*fd);
        *fd = -1;
    }
}

/* Frame hook: this is the ONLY place real work is needed.
 *
 * The panel must end up showing g_dev.client_target.  Outline of the DRM/KMS
 * path (raw ioctls -- libdrm is not part of the NDK):
 *
 *   1. open("/dev/dri/card0", O_RDWR)
 *   2. import the client target: the gralloc handle carries the DRM PRIME fd in
 *      native_handle_t::data[0]; call drmPrimeFDToHandle() (_IOWR('d','h',14))
 *      then drmModeAddFB2() (_IOWR('d','M',175)) with the fourcc/pitch/offset
 *      that the vendor gralloc actually allocated (see work/audit_img/
 *      gralloc_format_re.md; if the buffer is AFBC/tiled you must either add
 *      the modifier or ask for a linear client target).
 *   3. wait for the client target's acquire fence (g_dev.client_target_fence)
 *      with sync_wait(), or hand it to the atomic commit as the IN_FENCE_FD
 *      property.
 *   4. drmModeSetCrtc() (_IOWR('d','s',...)) or the atomic path:
 *      drmModeAtomicCommit() with FB_ID / CRTC_* / SRC_* per plane.
 *   5. return a present fence (or -1, which SurfaceFlinger treats as
 *      "already signaled").
 *
 * Until then this is a no-op that only counts frames, so Sisyphus boots and
 * SurfaceFlinger runs with a black/unchanged panel.
 */
static int32_t hwc2_present_client_target(void) {
    TRACE_ENTER("hwc2_present_client_target");
    static int logged, drm_ready, splash_done;
    static int present_ok, present_fail;
    g_dev.frame_count++;

    if (!drm_ready) {
        int r = ud710_drm_init(HWC2_PANEL_WIDTH, HWC2_PANEL_HEIGHT);
        if (r == 0) {
            int mw = 0, mh = 0;
            ud710_drm_mode_info(&mw, &mh);
            LOGI("drm: card0 ready, mode %dx%d", mw, mh);
            if (ud710_drm_splash(0xFF204060u) == 0) {
                splash_done = 1;
                LOGI("drm: splash committed");
            } else {
                LOGE("drm: splash failed (%d)", errno);
            }
            drm_ready = 1;
        } else {
            if (g_dev.frame_count <= 20 || (g_dev.frame_count % 30) == 0)
                LOGE("drm: init failed r=%d errno=%d (retrying)", r, errno);
        }
    }

    if (!logged) {
        logged = 1;
        LOGI("present: first frame, client_target=%p handle=%p",
             (void*)g_dev.client_target,
             g_dev.client_target ? (void*)(uintptr_t)g_dev.client_target->data[0]
                                 : NULL);
    }

    if (g_dev.frame_count <= 20)
        LOGI("present: f=%llu drm_ready=%d ct=%p", (unsigned long long)g_dev.frame_count,
             drm_ready, (void*)g_dev.client_target);
    if (g_dev.client_target) {
        const char* h = (const char*)g_dev.client_target;
        int fd = *(const int32_t*)(h + 0x0c);
        int cw = *(const uint32_t*)(h + 0x34);
        int ch = *(const uint32_t*)(h + 0x38);
        int r = -1;
        if (cw <= 0 || cw > 4096) cw = HWC2_PANEL_WIDTH;
        if (ch <= 0 || ch > 4096) ch = HWC2_PANEL_HEIGHT;
        if (fd >= 0) {
            size_t sz = (size_t)cw * (size_t)ch * 4u;
            void* m = mmap(NULL, sz, PROT_READ, MAP_SHARED, fd, 0);
            if (m != MAP_FAILED) {
                r = ud710_drm_push(m, cw * 4);
                munmap(m, sz);
            } else if (present_fail++ == 0) {
                LOGE("drm: ct mmap failed fd=%d errno=%d", fd, errno);
            }
        }
        if (r == 0) {
            set_backlight(HWC2_BACKLIGHT_ON);
            if (present_ok++ == 0) LOGI("drm: first frame presented (dumb copy)");
        } else if (present_fail++ == 0) {
            LOGE("drm: present failed splash=%d", splash_done);
        }
    }

    if ((g_dev.frame_count % 120) == 0) {
        LOGI("present: %llu frames (ok=%d fail=%d)",
             (unsigned long long)g_dev.frame_count, present_ok, present_fail);
    }
    return -1;
}

/* ------------------------------------------------------------------ */
/* 1  acceptDisplayChanges                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_accept_display_changes(hwc2_device_t* device,
                                           hwc2_display_t display) {
    TRACE_ENTER("hwc2_accept_display_changes");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    LOGI("acceptDisplayChanges(%llu)", (unsigned long long)display);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 2  createLayer                                                     */
/* ------------------------------------------------------------------ */
static int32_t hwc2_create_layer(hwc2_device_t* device, hwc2_display_t display,
                                 hwc2_layer_t* outLayer) {
    TRACE_ENTER("hwc2_create_layer");
    size_t i;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outLayer == NULL) return HWC2_ERROR_BAD_PARAMETER;

    pthread_mutex_lock(&g_dev.lock);
    for (i = 0; i < HWC2_MAX_LAYERS; i++) {
        if (!g_dev.layers[i].in_use) {
            layer_rec_t* l = &g_dev.layers[i];
            memset(l, 0, sizeof(*l));
            l->in_use = 1;
            l->id = ++g_dev.next_layer_id; /* 0 is reserved = invalid */
            l->composition = HWC2_COMPOSITION_CLIENT;
            l->blend = HWC2_BLEND_MODE_PREMULTIPLIED;
            l->alpha = 1.0f;
            l->crop.right = (float)HWC2_PANEL_WIDTH;
            l->crop.bottom = (float)HWC2_PANEL_HEIGHT;
            l->frame.right = HWC2_PANEL_WIDTH;
            l->frame.bottom = HWC2_PANEL_HEIGHT;
            l->color.a = 0xff;
            l->acquire_fence = -1;
            *outLayer = l->id;
            pthread_mutex_unlock(&g_dev.lock);
            return HWC2_ERROR_NONE;
        }
    }
    pthread_mutex_unlock(&g_dev.lock);
    LOGE("createLayer: out of layer slots");
    return HWC2_ERROR_NO_RESOURCES;
}

/* ------------------------------------------------------------------ */
/* 3  createVirtualDisplay                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_create_virtual_display(hwc2_device_t* device,
                                           uint32_t width, uint32_t height,
                                           int32_t* format,
                                           hwc2_display_t* outDisplay) {
    TRACE_ENTER("hwc2_create_virtual_display");
    UNUSED(device);
    UNUSED(width);
    UNUSED(height);
    UNUSED(format);
    UNUSED(outDisplay);
    /* getMaxVirtualDisplayCount() returns 0, so this must never be reached. */
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* 4  destroyLayer                                                    */
/* ------------------------------------------------------------------ */
static int32_t hwc2_destroy_layer(hwc2_device_t* device, hwc2_display_t display,
                                  hwc2_layer_t layer) {
    TRACE_ENTER("hwc2_destroy_layer");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;

    pthread_mutex_lock(&g_dev.lock);
    l = find_layer(layer);
    if (l == NULL) {
        pthread_mutex_unlock(&g_dev.lock);
        return HWC2_ERROR_BAD_LAYER;
    }
    close_fence(&l->acquire_fence);
    memset(l, 0, sizeof(*l)); /* clears in_use */
    pthread_mutex_unlock(&g_dev.lock);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 5  destroyVirtualDisplay                                           */
/* ------------------------------------------------------------------ */
static int32_t hwc2_destroy_virtual_display(hwc2_device_t* device,
                                            hwc2_display_t display) {
    TRACE_ENTER("hwc2_destroy_virtual_display");
    UNUSED(device);
    UNUSED(display);
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* 6  dump                                                            */
/* ------------------------------------------------------------------ */
static void hwc2_dump(hwc2_device_t* device, uint32_t* outSize,
                      char* outBuffer) {
    TRACE_ENTER("hwc2_dump");
    char buf[512];
    int n;
    size_t i;
    UNUSED(device);

    if (outSize == NULL) return;

    n = snprintf(buf, sizeof(buf),
                 "hwcomposer_custom (all-client baseline)\n"
                 "  display %u: connected=%d power=%d configs=1 active=%u "
                 "vsync=%d\n"
                 "  frames=%llu client_target=%p\n",
                 HWC2_PRIMARY_DISPLAY, g_dev.connected, g_dev.power_mode,
                 g_dev.active_config, g_dev.vsync_enabled,
                 (unsigned long long)g_dev.frame_count,
                 (void*)g_dev.client_target);

    for (i = 0; i < HWC2_MAX_LAYERS; i++) {
        const layer_rec_t* l = &g_dev.layers[i];
        if (!l->in_use) continue;
        if (n < 0 || n >= (int)sizeof(buf)) break;
        n += snprintf(buf + n, sizeof(buf) - (size_t)n,
                      "  layer %llu: comp=%d z=%u buffer=%p frame=[%d,%d,%d,%d]\n",
                      (unsigned long long)l->id, l->composition, l->z,
                      (void*)l->buffer, l->frame.left, l->frame.top,
                      l->frame.right, l->frame.bottom);
    }
    if (n > (int)sizeof(buf)) n = (int)sizeof(buf);

    if (outBuffer == NULL) {
        *outSize = (uint32_t)n;
        return;
    }
    if (*outSize < (uint32_t)n) n = (int)*outSize;
    memcpy(outBuffer, buf, (size_t)n);
    *outSize = (uint32_t)n;
}

/* ------------------------------------------------------------------ */
/* 7  getActiveConfig                                                 */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_active_config(hwc2_device_t* device,
                                      hwc2_display_t display,
                                      hwc2_config_t* outConfig) {
    TRACE_ENTER("hwc2_get_active_config");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outConfig == NULL) return HWC2_ERROR_BAD_PARAMETER;
    *outConfig = g_dev.active_config;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 8  getChangedCompositionTypes                                      */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_changed_composition_types(
        hwc2_device_t* device, hwc2_display_t display,
        uint32_t* outNumElements, hwc2_layer_t* outLayers, int32_t* outTypes) {
    TRACE_ENTER("hwc2_get_changed_composition_types");
    UNUSED(device);
    UNUSED(outLayers);
    UNUSED(outTypes);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumElements == NULL) return HWC2_ERROR_BAD_PARAMETER;
    /* Nothing to change: SurfaceFlinger's own choice (CLIENT for every
     * layer) is accepted as-is. */
    *outNumElements = 0;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 9  getClientTargetSupport                                          */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_client_target_support(hwc2_device_t* device,
                                              hwc2_display_t display,
                                              uint32_t width, uint32_t height,
                                              int32_t format, int32_t dataspace) {
    TRACE_ENTER("hwc2_get_client_target_support");
    UNUSED(device);
    UNUSED(dataspace);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    /* 1 == HAL_PIXEL_FORMAT_RGBA_8888, 2 == RGBX_8888, 0 == RGBA_8888 in
     * older enumerations; accept whatever fits the panel and let gralloc
     * decide.  Returning NONE here keeps SF from bailing out early. */
    if (width > (uint32_t)HWC2_PANEL_WIDTH || height > (uint32_t)HWC2_PANEL_HEIGHT) {
        return HWC2_ERROR_UNSUPPORTED;
    }
    LOGI("getClientTargetSupport(%ux%u fmt=%d)", width, height, format);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 10  getColorModes                                                  */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_color_modes(hwc2_device_t* device,
                                    hwc2_display_t display,
                                    uint32_t* outNumModes, int32_t* outModes) {
    TRACE_ENTER("hwc2_get_color_modes");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumModes == NULL) return HWC2_ERROR_BAD_PARAMETER;
    if (outModes == NULL) {
        *outNumModes = 1;
        return HWC2_ERROR_NONE;
    }
    if (*outNumModes < 1) return HWC2_ERROR_BAD_PARAMETER;
    outModes[0] = HAL_COLOR_MODE_NATIVE;
    *outNumModes = 1;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 11  getDisplayAttribute                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_display_attribute(hwc2_device_t* device,
                                          hwc2_display_t display,
                                          hwc2_config_t config, int32_t attribute,
                                          int32_t* outValue) {
    TRACE_ENTER("hwc2_get_display_attribute");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    /* SurfaceFlinger queries attributes with whatever config id it has at hand
     * (sometimes 0 before it has read the active config).  Refusing anything
     * but 1 leaves it with uninitialised width/height and it crashes while
     * building the framebuffer surface, so be permissive here. */
    if (config != HWC2_PRIMARY_CONFIG && config != 0) return HWC2_ERROR_BAD_CONFIG;
    if (outValue == NULL) return HWC2_ERROR_BAD_PARAMETER;

    switch (attribute) {
        case HWC2_ATTRIBUTE_WIDTH:
            *outValue = HWC2_PANEL_WIDTH;
            break;
        case HWC2_ATTRIBUTE_HEIGHT:
            *outValue = HWC2_PANEL_HEIGHT;
            break;
        case HWC2_ATTRIBUTE_VSYNC_PERIOD:
            *outValue = HWC2_PANEL_VSYNC_NS;
            break;
        case HWC2_ATTRIBUTE_DPI_X:
        case HWC2_ATTRIBUTE_DPI_Y:
            *outValue = (int32_t)(HWC2_PANEL_DPI * 1000.0f); /* dpi * 1000 */
            break;
        default:
            /* Be permissive: an error here leaves SurfaceFlinger with an
             * uninitialised attribute, which is far worse than a zero. */
            *outValue = 0;
            break;
    }
    if (attribute == HWC2_ATTRIBUTE_VSYNC_PERIOD ||
        attribute == HWC2_ATTRIBUTE_WIDTH || attribute == HWC2_ATTRIBUTE_HEIGHT) {
        LOGI("getDisplayAttribute(cfg=%llu attr=%d) = %d",
             (unsigned long long)config, attribute, *outValue);
    }
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 12  getDisplayConfigs                                              */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_display_configs(hwc2_device_t* device,
                                        hwc2_display_t display,
                                        uint32_t* outNumConfigs,
                                        hwc2_config_t* outConfigs) {
    TRACE_ENTER("hwc2_get_display_configs");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumConfigs == NULL) return HWC2_ERROR_BAD_PARAMETER;
    if (outConfigs == NULL) {
        *outNumConfigs = 1;
        return HWC2_ERROR_NONE;
    }
    if (*outNumConfigs < 1) return HWC2_ERROR_BAD_PARAMETER;
    outConfigs[0] = HWC2_PRIMARY_CONFIG;
    *outNumConfigs = 1;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 13  getDisplayName                                                 */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_display_name(hwc2_device_t* device,
                                     hwc2_display_t display, uint32_t* outSize,
                                     char* outName) {
    TRACE_ENTER("hwc2_get_display_name");
    static const char name[] = "builtin_display";
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outSize == NULL) return HWC2_ERROR_BAD_PARAMETER;
    if (outName == NULL) {
        *outSize = (uint32_t)sizeof(name);
        return HWC2_ERROR_NONE;
    }
    if (*outSize < sizeof(name)) return HWC2_ERROR_BAD_PARAMETER;
    memcpy(outName, name, sizeof(name));
    *outSize = (uint32_t)sizeof(name);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 14  getDisplayRequests                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_display_requests(hwc2_device_t* device,
                                         hwc2_display_t display,
                                         int32_t* outDisplayRequests,
                                         uint32_t* outNumElements,
                                         hwc2_layer_t* outLayers,
                                         int32_t* outLayerRequests) {
    TRACE_ENTER("hwc2_get_display_requests");
    UNUSED(device);
    UNUSED(outLayers);
    UNUSED(outLayerRequests);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outDisplayRequests == NULL || outNumElements == NULL)
        return HWC2_ERROR_BAD_PARAMETER;
    /* We never ask SF to flip or clear the client target: SF always writes the
     * full client target itself, so no request is needed. */
    *outDisplayRequests = 0;
    *outNumElements = 0;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 15  getDisplayType                                                 */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_display_type(hwc2_device_t* device,
                                     hwc2_display_t display, int32_t* outType) {
    TRACE_ENTER("hwc2_get_display_type");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outType == NULL) return HWC2_ERROR_BAD_PARAMETER;
    *outType = HWC2_DISPLAY_TYPE_PHYSICAL;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 16  getDozeSupport                                                 */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_doze_support(hwc2_device_t* device,
                                     hwc2_display_t display, int32_t* outSupport) {
    TRACE_ENTER("hwc2_get_doze_support");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outSupport == NULL) return HWC2_ERROR_BAD_PARAMETER;
    *outSupport = 0;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 17  getHdrCapabilities                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_hdr_capabilities(hwc2_device_t* device,
                                         hwc2_display_t display,
                                         uint32_t* outNumTypes, int32_t* outTypes,
                                         float* outMaxLuminance,
                                         float* outMaxAverageLuminance,
                                         float* outMinLuminance) {
    TRACE_ENTER("hwc2_get_hdr_capabilities");
    UNUSED(device);
    UNUSED(outTypes);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumTypes == NULL || outMaxLuminance == NULL ||
        outMaxAverageLuminance == NULL || outMinLuminance == NULL) {
        return HWC2_ERROR_BAD_PARAMETER;
    }
    *outNumTypes = 0; /* no HDR */
    *outMaxLuminance = 0.0f;
    *outMaxAverageLuminance = 0.0f;
    *outMinLuminance = 0.0f;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 18  getMaxVirtualDisplayCount                                      */
/* ------------------------------------------------------------------ */
static uint32_t hwc2_get_max_virtual_display_count(hwc2_device_t* device) {
    UNUSED(device);
    return 0; /* no virtual displays: WFD/screencast simply stays off */
}

/* ------------------------------------------------------------------ */
/* 19  getReleaseFences                                              */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_release_fences(hwc2_device_t* device,
                                       hwc2_display_t display,
                                       uint32_t* outNumElements,
                                       hwc2_layer_t* outLayers,
                                       int32_t* outFences) {
    TRACE_ENTER("hwc2_get_release_fences");
    size_t i;
    uint32_t n = 0;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumElements == NULL) return HWC2_ERROR_BAD_PARAMETER;

    /* We hold no buffers, so every layer that was given a buffer in a previous
     * frame is free.  -1 means "already signaled"; a distinct dup() per layer
     * is what the spec asks for, and -1 is acceptable and always safe. */
    if (outLayers == NULL || outFences == NULL) {
        for (i = 0; i < HWC2_MAX_LAYERS; i++) {
            if (g_dev.layers[i].in_use && g_dev.layers[i].buffer) n++;
        }
        *outNumElements = n;
        return HWC2_ERROR_NONE;
    }

    for (i = 0; i < HWC2_MAX_LAYERS && n < *outNumElements; i++) {
        if (g_dev.layers[i].in_use && g_dev.layers[i].buffer) {
            outLayers[n] = g_dev.layers[i].id;
            outFences[n] = -1;
            n++;
        }
    }
    *outNumElements = n;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 20  presentDisplay                                                */
/* ------------------------------------------------------------------ */
static int32_t hwc2_present_display(hwc2_device_t* device,
                                    hwc2_display_t display,
                                    int32_t* outPresentFence) {
    TRACE_ENTER("hwc2_present_display");
    int32_t fence;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outPresentFence == NULL) return HWC2_ERROR_BAD_PARAMETER;
    if (!g_dev.validated) {
        /* SF always validates first; being strict here catches mistakes. */
        LOGE("presentDisplay without validateDisplay");
        return HWC2_ERROR_NOT_VALIDATED;
    }

    fence = hwc2_present_client_target();
    g_dev.validated = 0;

    close_fence(&g_dev.client_target_fence);
    *outPresentFence = fence;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 21  registerCallback                                              */
/* ------------------------------------------------------------------ */
/* Hotplug delivery semantics.
 *
 * Measured on this device (logcat, 08:12:37.767): SurfaceFlinger registers its
 * callbacks and then calls HWComposer::isConnected(0) *in the same
 * millisecond*.  A vendor HWC calls the hotplug callback synchronously from
 * inside registerCallback(), so by the time registerCallback() returns the
 * display is already in the composer's table.  We used to defer the callback by
 * 20 ms, which lost that race every single boot:
 *
 *   37.767 registerCallback(2) fn=0x7b78990ef8
 *   37.767 E HWComposer: isConnected failed for display 0: Invalid display
 *   37.767 F libc: Fatal signal 11 ... DisplayDevice::makeCurrent()+16
 *   37.787 hwc2custom: hotplug: report #1 display 0 connected   <- 20 ms late
 *
 * So: deliver inline, synchronously, before returning.  The repeats below are
 * only a safety net for the case where SF drops the notification (e.g. it is
 * torn down mid-init); duplicate "connected" events are idempotent.
 */
static pthread_mutex_t g_hp_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_hp_cond = PTHREAD_COND_INITIALIZER;
static int g_hp_done;

static void* hwc2_hotplug_thread(void* arg) {
    UNUSED(arg);
    int i;
    static const useconds_t gaps[2] = {300000, 800000};
    for (i = 0; i < 2; i++) {
        usleep(gaps[i]);
        if (g_dev.hotplug_fn != NULL) {
            LOGI("hotplug: resend #%d display 0 connected", i + 1);
            g_dev.hotplug_fn(g_dev.hotplug_data, HWC2_PRIMARY_DISPLAY,
                             HWC2_CONNECTION_CONNECTED);
        }
    }
    pthread_mutex_lock(&g_hp_lock);
    g_hp_done = 1;
    pthread_cond_broadcast(&g_hp_cond);
    pthread_mutex_unlock(&g_hp_lock);
    return NULL;
}

static int32_t hwc2_register_callback(hwc2_device_t* device,
                                      int32_t descriptor,
                                      hwc2_callback_data_t callbackData,
                                      hwc2_function_pointer_t pointer) {
    TRACE_ENTER("hwc2_register_callback");
    UNUSED(device);
    switch (descriptor) {
        case HWC2_CALLBACK_HOTPLUG:
            g_dev.hotplug_data = callbackData;
            g_dev.hotplug_fn = (HWC2_PFN_HOTPLUG)pointer;
            if (g_dev.hotplug_fn != NULL && g_dev.connected) {
                /* Synchronous, before we return: this is what a vendor HWC does
                 * and what HWComposer::isConnected() depends on -- see the
                 * comment above hwc2_hotplug_thread(). */
                LOGI("hotplug: SYNC deliver in registerCallback (display 0 connected)");
                g_dev.hotplug_fn(g_dev.hotplug_data, HWC2_PRIMARY_DISPLAY,
                                 HWC2_CONNECTION_CONNECTED);
                LOGI("hotplug: SYNC deliver returned");
                /* Safety net only; duplicates are idempotent. */
                {
                    pthread_t th;
                    pthread_attr_t attr;
                    g_hp_done = 0;
                    pthread_attr_init(&attr);
                    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
                    if (pthread_create(&th, &attr, hwc2_hotplug_thread, NULL) == 0) {
                        LOGI("hotplug: resend worker armed (300/800 ms)");
                    }
                    pthread_attr_destroy(&attr);
                }
            } else {
                LOGI("hotplug: registered but not delivering (fn=%p connected=%d)",
                     (void*)g_dev.hotplug_fn, g_dev.connected);
            }
            break;
        case HWC2_CALLBACK_REFRESH:
            g_dev.refresh_data = callbackData;
            g_dev.refresh_fn = (HWC2_PFN_REFRESH)pointer;
            break;
        case HWC2_CALLBACK_VSYNC:
            g_dev.vsync_data = callbackData;
            g_dev.vsync_fn = (HWC2_PFN_VSYNC)pointer;
            break;
        default:
            return HWC2_ERROR_BAD_PARAMETER;
    }
    LOGI("registerCallback(%d) fn=%p", descriptor, (void*)pointer);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 22  setActiveConfig                                               */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_active_config(hwc2_device_t* device,
                                      hwc2_display_t display,
                                      hwc2_config_t config) {
    TRACE_ENTER("hwc2_set_active_config");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (config != HWC2_PRIMARY_CONFIG) return HWC2_ERROR_BAD_CONFIG;
    g_dev.active_config = config;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 23  setClientTarget                                               */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_client_target(hwc2_device_t* device,
                                      hwc2_display_t display,
                                      buffer_handle_t target, int32_t acquireFence,
                                      int32_t dataspace, hwc_region_t damage) {
    TRACE_ENTER("hwc2_set_client_target");
    UNUSED(device);
    UNUSED(damage);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;

    close_fence(&g_dev.client_target_fence); /* previous frame's fence */
    g_dev.client_target = target;
    g_dev.client_target_fence = acquireFence; /* ownership transferred to us */
    g_dev.client_target_dataspace = dataspace;
    {
        static int n_ct;
        if (target && n_ct < 12) {
            n_ct++;
            kdump("SETCLIENTTGT", target, 0x60);
            kraw("SETCLIENTTGT fence=%d dataspace=0x%x n=%d",
                 acquireFence, dataspace, n_ct);
        }
    }
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 24  setColorMode                                                  */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_color_mode(hwc2_device_t* device, hwc2_display_t display,
                                   int32_t mode) {
    TRACE_ENTER("hwc2_set_color_mode");
    UNUSED(device);
    UNUSED(mode);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 25  setColorTransform                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_color_transform(hwc2_device_t* device,
                                        hwc2_display_t display,
                                        const float* matrix, int32_t hint) {
    TRACE_ENTER("hwc2_set_color_transform");
    UNUSED(device);
    UNUSED(matrix);
    UNUSED(hint);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 26  setCursorPosition                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_cursor_position(hwc2_device_t* device,
                                        hwc2_display_t display,
                                        hwc2_layer_t layer, int32_t x,
                                        int32_t y) {
    TRACE_ENTER("hwc2_set_cursor_position");
    UNUSED(device);
    UNUSED(x);
    UNUSED(y);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (find_layer(layer) == NULL) return HWC2_ERROR_BAD_LAYER;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 27  setLayerBlendMode                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_blend_mode(hwc2_device_t* device,
                                         hwc2_display_t display,
                                         hwc2_layer_t layer, int32_t mode) {
    TRACE_ENTER("hwc2_set_layer_blend_mode");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->blend = mode;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 28  setLayerBuffer                                                */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_buffer(hwc2_device_t* device,
                                     hwc2_display_t display, hwc2_layer_t layer,
                                     buffer_handle_t buffer,
                                     int32_t acquireFence) {
    TRACE_ENTER("hwc2_set_layer_buffer");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;

    pthread_mutex_lock(&g_dev.lock);
    l = find_layer(layer);
    if (l == NULL) {
        pthread_mutex_unlock(&g_dev.lock);
        return HWC2_ERROR_BAD_LAYER;
    }
    close_fence(&l->acquire_fence);
    l->buffer = buffer;
    l->acquire_fence = acquireFence;
    {
        static int n_lb;
        if (buffer && n_lb < 12) {
            n_lb++;
            kdump("SETLAYERBUF", buffer, 0x60);
            kraw("SETLAYERBUF layer=%llu fence=%d n=%d",
                 (unsigned long long)layer, acquireFence, n_lb);
        }
    }
    pthread_mutex_unlock(&g_dev.lock);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 29  setLayerColor                                                 */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_color(hwc2_device_t* device,
                                    hwc2_display_t display, hwc2_layer_t layer,
                                    hwc_color_t color) {
    TRACE_ENTER("hwc2_set_layer_color");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->color = color;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 30  setLayerCompositionType                                       */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_composition_type(hwc2_device_t* device,
                                               hwc2_display_t display,
                                               hwc2_layer_t layer,
                                               int32_t type) {
    TRACE_ENTER("hwc2_set_layer_composition_type");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->composition = type;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 31  setLayerDataspace                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_dataspace(hwc2_device_t* device,
                                        hwc2_display_t display,
                                        hwc2_layer_t layer, int32_t dataspace) {
    TRACE_ENTER("hwc2_set_layer_dataspace");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->dataspace = dataspace;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 32  setLayerDisplayFrame                                          */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_display_frame(hwc2_device_t* device,
                                            hwc2_display_t display,
                                            hwc2_layer_t layer,
                                            hwc_rect_t frame) {
    TRACE_ENTER("hwc2_set_layer_display_frame");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->frame = frame;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 33  setLayerPlaneAlpha                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_plane_alpha(hwc2_device_t* device,
                                          hwc2_display_t display,
                                          hwc2_layer_t layer, float alpha) {
    TRACE_ENTER("hwc2_set_layer_plane_alpha");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->alpha = alpha;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 34  setLayerSidebandStream                                        */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_sideband_stream(hwc2_device_t* device,
                                              hwc2_display_t display,
                                              hwc2_layer_t layer,
                                              const native_handle_t* stream) {
    TRACE_ENTER("hwc2_set_layer_sideband_stream");
    UNUSED(device);
    UNUSED(layer);
    UNUSED(stream);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    /* No HWC2_CAPABILITY_SIDEBAND_STREAM, so SF never sends this. */
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* 35  setLayerSourceCrop                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_source_crop(hwc2_device_t* device,
                                          hwc2_display_t display,
                                          hwc2_layer_t layer, hwc_frect_t crop) {
    TRACE_ENTER("hwc2_set_layer_source_crop");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->crop = crop;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 36  setLayerSurfaceDamage                                         */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_surface_damage(hwc2_device_t* device,
                                             hwc2_display_t display,
                                             hwc2_layer_t layer,
                                             hwc_region_t damage) {
    TRACE_ENTER("hwc2_set_layer_surface_damage");
    layer_rec_t* l;
    UNUSED(device);
    UNUSED(damage);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 37  setLayerTransform                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_transform(hwc2_device_t* device,
                                        hwc2_display_t display,
                                        hwc2_layer_t layer, int32_t transform) {
    TRACE_ENTER("hwc2_set_layer_transform");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->transform = transform;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 38  setLayerVisibleRegion                                         */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_visible_region(hwc2_device_t* device,
                                             hwc2_display_t display,
                                             hwc2_layer_t layer,
                                             hwc_region_t visible) {
    TRACE_ENTER("hwc2_set_layer_visible_region");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->visible = visible; /* points into SF memory: do not dereference later */
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 39  setLayerZOrder                                                */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_z_order(hwc2_device_t* device,
                                      hwc2_display_t display, hwc2_layer_t layer,
                                      uint32_t z) {
    TRACE_ENTER("hwc2_set_layer_z_order");
    layer_rec_t* l;
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    l = find_layer(layer);
    if (l == NULL) return HWC2_ERROR_BAD_LAYER;
    l->z = z;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 40  setOutputBuffer                                               */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_output_buffer(hwc2_device_t* device,
                                      hwc2_display_t display,
                                      buffer_handle_t buffer,
                                      int32_t releaseFence) {
    TRACE_ENTER("hwc2_set_output_buffer");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    g_dev.output_buffer = buffer;
    close_fence(&releaseFence);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 41  setPowerMode                                                  */
/* ------------------------------------------------------------------ */
/* Write the panel backlight.  The stock HAL does this; ours must too, otherwise
 * the DPU scans out but the panel stays dark. */
static void set_backlight(int value) {
    static int last = -1;
    int fd;
    char buf[16];
    int n;
    if (value == last) return;
    fd = open("/sys/class/backlight/sprd_backlight/brightness", O_WRONLY);
    if (fd < 0) return;
    n = snprintf(buf, sizeof(buf), "%d", value);
    if (write(fd, buf, (size_t)n) == n) last = value;
    close(fd);
}

static int32_t hwc2_set_power_mode(hwc2_device_t* device,
                                   hwc2_display_t display, int32_t mode) {
    TRACE_ENTER("hwc2_set_power_mode");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    LOGI("setPowerMode(%d)", mode);
    g_dev.power_mode = mode;
    if (mode == HWC2_POWER_MODE_ON) set_backlight(HWC2_BACKLIGHT_ON);
    else if (mode == HWC2_POWER_MODE_OFF) set_backlight(0);
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 42  setVsyncEnabled                                               */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_vsync_enabled(hwc2_device_t* device,
                                      hwc2_display_t display, int32_t enabled) {
    TRACE_ENTER("hwc2_set_vsync_enabled");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (enabled != HWC2_VSYNC_ENABLE && enabled != HWC2_VSYNC_DISABLE)
        return HWC2_ERROR_BAD_PARAMETER;
    if (g_dev.vsync_enabled != enabled) {
        LOGI("setVsyncEnabled(%d)", enabled);
    }
    g_dev.vsync_enabled = enabled;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 43  validateDisplay                                               */
/* ------------------------------------------------------------------ */
static int32_t hwc2_validate_display(hwc2_device_t* device,
                                     hwc2_display_t display,
                                     uint32_t* outNumTypes,
                                     uint32_t* outNumRequests) {
    TRACE_ENTER("hwc2_validate_display");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumTypes == NULL || outNumRequests == NULL)
        return HWC2_ERROR_BAD_PARAMETER;

    /* Everything stays client-composed: no composition type changes, no
     * display requests.  Must be exactly 0/0, otherwise SF expects the
     * corresponding layers in getChangedCompositionTypes(). */
    *outNumTypes = 0;
    *outNumRequests = 0;
    g_dev.validated = 1;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 44  setLayerFloatColor                                            */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_float_color(hwc2_device_t* device,
                                          hwc2_display_t display,
                                          hwc2_layer_t layer,
                                          hwc_float_color_t color) {
    TRACE_ENTER("hwc2_set_layer_float_color");
    UNUSED(device);
    UNUSED(layer);
    UNUSED(color);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 45  setLayerPerFrameMetadata                                      */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_layer_per_frame_metadata(
        hwc2_device_t* device, hwc2_display_t display, hwc2_layer_t layer,
        uint32_t numElements, const int32_t* keys, const float* metadata) {
    TRACE_ENTER("hwc2_set_layer_per_frame_metadata");
    UNUSED(device);
    UNUSED(layer);
    UNUSED(numElements);
    UNUSED(keys);
    UNUSED(metadata);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 46  getPerFrameMetadataKeys                                       */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_per_frame_metadata_keys(hwc2_device_t* device,
                                                hwc2_display_t display,
                                                uint32_t* outNumKeys,
                                                int32_t* outKeys) {
    TRACE_ENTER("hwc2_get_per_frame_metadata_keys");
    UNUSED(device);
    UNUSED(outKeys);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (outNumKeys == NULL) return HWC2_ERROR_BAD_PARAMETER;
    *outNumKeys = 0;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 47  setReadbackBuffer                                             */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_readback_buffer(hwc2_device_t* device,
                                        hwc2_display_t display,
                                        buffer_handle_t buffer,
                                        int32_t releaseFence) {
    TRACE_ENTER("hwc2_set_readback_buffer");
    UNUSED(device);
    UNUSED(buffer);
    UNUSED(display);
    close_fence(&releaseFence);
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* 48  getReadbackBufferAttributes                                   */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_readback_buffer_attributes(hwc2_device_t* device,
                                                   hwc2_display_t display,
                                                   int32_t* outFormat,
                                                   int32_t* outDataspace) {
    TRACE_ENTER("hwc2_get_readback_buffer_attributes");
    UNUSED(device);
    UNUSED(display);
    if (outFormat == NULL || outDataspace == NULL)
        return HWC2_ERROR_BAD_PARAMETER;
    *outFormat = 0;
    *outDataspace = 0;
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* 49  getReadbackBufferFence                                        */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_readback_buffer_fence(hwc2_device_t* device,
                                              hwc2_display_t display,
                                              int32_t* outFence) {
    TRACE_ENTER("hwc2_get_readback_buffer_fence");
    UNUSED(device);
    UNUSED(display);
    if (outFence == NULL) return HWC2_ERROR_BAD_PARAMETER;
    *outFence = -1;
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* 50  getRenderIntents                                              */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_render_intents(hwc2_device_t* device,
                                       hwc2_display_t display, int32_t mode,
                                       uint32_t* outNumIntents,
                                       int32_t* outIntents) {
    TRACE_ENTER("hwc2_get_render_intents");
    UNUSED(device);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    if (mode != HAL_COLOR_MODE_NATIVE) return HWC2_ERROR_BAD_PARAMETER;
    if (outNumIntents == NULL) return HWC2_ERROR_BAD_PARAMETER;
    if (outIntents == NULL) {
        *outNumIntents = 1;
        return HWC2_ERROR_NONE;
    }
    if (*outNumIntents < 1) return HWC2_ERROR_BAD_PARAMETER;
    outIntents[0] = HAL_RENDER_INTENT_COLORIMETRIC;
    *outNumIntents = 1;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 51  setColorModeWithRenderIntent                                  */
/* ------------------------------------------------------------------ */
static int32_t hwc2_set_color_mode_with_render_intent(
        hwc2_device_t* device, hwc2_display_t display, int32_t mode,
        int32_t intent) {
    TRACE_ENTER("hwc2_set_color_mode_with_render_intent");
    UNUSED(device);
    UNUSED(mode);
    UNUSED(intent);
    if (display != HWC2_PRIMARY_DISPLAY) return HWC2_ERROR_BAD_DISPLAY;
    return HWC2_ERROR_NONE;
}

/* ------------------------------------------------------------------ */
/* 52  getDataspaceSaturationMatrix                                  */
/* ------------------------------------------------------------------ */
static int32_t hwc2_get_dataspace_saturation_matrix(hwc2_device_t* device,
                                                    int32_t dataspace,
                                                    float* outMatrix) {
    TRACE_ENTER("hwc2_get_dataspace_saturation_matrix");
    UNUSED(device);
    UNUSED(dataspace);
    UNUSED(outMatrix);
    return HWC2_ERROR_UNSUPPORTED;
}

/* ------------------------------------------------------------------ */
/* software vsync source                                             */
/* ------------------------------------------------------------------ */

#if HWC2_SOFTWARE_VSYNC
static void* hwc2_vsync_thread(void* arg) {
    const long period_ns = HWC2_PANEL_VSYNC_NS;
    struct timespec next;
    UNUSED(arg);

    clock_gettime(CLOCK_MONOTONIC, &next);
    while (g_dev.vsync_thread_running) {
        struct timespec now;
        long long ts;

        next.tv_nsec += period_ns;
        while (next.tv_nsec >= 1000000000L) {
            next.tv_nsec -= 1000000000L;
            next.tv_sec++;
        }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);

        if (!g_dev.vsync_enabled || g_dev.vsync_fn == NULL) continue;
        clock_gettime(CLOCK_MONOTONIC, &now);
        ts = (long long)now.tv_sec * 1000000000LL + now.tv_nsec;
        /* The callback is guaranteed not to call back into the device. */
        g_dev.vsync_fn(g_dev.vsync_data, HWC2_PRIMARY_DISPLAY, (int64_t)ts);
    }
    return NULL;
}
#endif

/* ------------------------------------------------------------------ */
/* getCapabilities / getFunction                                     */
/* ------------------------------------------------------------------ */

static void hwc2_get_capabilities(hwc2_device_t* device, uint32_t* outCount,
                                  int32_t* outCapabilities) {
    TRACE_ENTER("hwc2_get_capabilities");
    UNUSED(device);
    if (outCount == NULL) return;
    if (outCapabilities != NULL) {
        /* Advertise nothing: no sideband, no skip-validate, and (important)
         * no PRESENT_FENCE_IS_NOT_RELIABLE so SF does not distrust our -1
         * fence in an unexpected way. */
        *outCount = 0;
        return;
    }
    *outCount = 0;
}

static hwc2_function_pointer_t hwc2_get_function(
        hwc2_device_t* device, int32_t descriptor) {
    UNUSED(device);
    if (descriptor <= HWC2_FUNCTION_INVALID ||
        descriptor >= HWC2_FUNCTION_COUNT) {
        LOGE("getFunction: bad descriptor %d", descriptor);
        return NULL;
    }
    {
        static int traced[HWC2_FUNCTION_COUNT];
        hwc2_function_pointer_t fp = g_functions[descriptor];
        if (descriptor >= 0 && descriptor < HWC2_FUNCTION_COUNT && !traced[descriptor]) {
            traced[descriptor] = 1;
            kraw("getFunction(%d) -> %p", descriptor, (void*)fp);
        }
        return fp;
    }
}

/* ------------------------------------------------------------------ */
/* the function table -- filled by name, so it can never be misordered */
/* ------------------------------------------------------------------ */

static void hwc2_fill_function_table(void) {
    TRACE_ENTER("hwc2_fill_function_table");
    memset(g_functions, 0, sizeof(g_functions));

    g_functions[HWC2_FUNCTION_ACCEPT_DISPLAY_CHANGES] =
            (hwc2_function_pointer_t)hwc2_accept_display_changes;
    g_functions[HWC2_FUNCTION_CREATE_LAYER] =
            (hwc2_function_pointer_t)hwc2_create_layer;
    g_functions[HWC2_FUNCTION_CREATE_VIRTUAL_DISPLAY] =
            (hwc2_function_pointer_t)hwc2_create_virtual_display;
    g_functions[HWC2_FUNCTION_DESTROY_LAYER] =
            (hwc2_function_pointer_t)hwc2_destroy_layer;
    g_functions[HWC2_FUNCTION_DESTROY_VIRTUAL_DISPLAY] =
            (hwc2_function_pointer_t)hwc2_destroy_virtual_display;
    g_functions[HWC2_FUNCTION_DUMP] = (hwc2_function_pointer_t)hwc2_dump;
    g_functions[HWC2_FUNCTION_GET_ACTIVE_CONFIG] =
            (hwc2_function_pointer_t)hwc2_get_active_config;
    g_functions[HWC2_FUNCTION_GET_CHANGED_COMPOSITION_TYPES] =
            (hwc2_function_pointer_t)hwc2_get_changed_composition_types;
    g_functions[HWC2_FUNCTION_GET_CLIENT_TARGET_SUPPORT] =
            (hwc2_function_pointer_t)hwc2_get_client_target_support;
    g_functions[HWC2_FUNCTION_GET_COLOR_MODES] =
            (hwc2_function_pointer_t)hwc2_get_color_modes;
    g_functions[HWC2_FUNCTION_GET_DISPLAY_ATTRIBUTE] =
            (hwc2_function_pointer_t)hwc2_get_display_attribute;
    g_functions[HWC2_FUNCTION_GET_DISPLAY_CONFIGS] =
            (hwc2_function_pointer_t)hwc2_get_display_configs;
    g_functions[HWC2_FUNCTION_GET_DISPLAY_NAME] =
            (hwc2_function_pointer_t)hwc2_get_display_name;
    g_functions[HWC2_FUNCTION_GET_DISPLAY_REQUESTS] =
            (hwc2_function_pointer_t)hwc2_get_display_requests;
    g_functions[HWC2_FUNCTION_GET_DISPLAY_TYPE] =
            (hwc2_function_pointer_t)hwc2_get_display_type;
    g_functions[HWC2_FUNCTION_GET_DOZE_SUPPORT] =
            (hwc2_function_pointer_t)hwc2_get_doze_support;
    g_functions[HWC2_FUNCTION_GET_HDR_CAPABILITIES] =
            (hwc2_function_pointer_t)hwc2_get_hdr_capabilities;
    g_functions[HWC2_FUNCTION_GET_MAX_VIRTUAL_DISPLAY_COUNT] =
            (hwc2_function_pointer_t)hwc2_get_max_virtual_display_count;
    g_functions[HWC2_FUNCTION_GET_RELEASE_FENCES] =
            (hwc2_function_pointer_t)hwc2_get_release_fences;
    g_functions[HWC2_FUNCTION_PRESENT_DISPLAY] =
            (hwc2_function_pointer_t)hwc2_present_display;
    g_functions[HWC2_FUNCTION_REGISTER_CALLBACK] =
            (hwc2_function_pointer_t)hwc2_register_callback;
    g_functions[HWC2_FUNCTION_SET_ACTIVE_CONFIG] =
            (hwc2_function_pointer_t)hwc2_set_active_config;
    g_functions[HWC2_FUNCTION_SET_CLIENT_TARGET] =
            (hwc2_function_pointer_t)hwc2_set_client_target;
    g_functions[HWC2_FUNCTION_SET_COLOR_MODE] =
            (hwc2_function_pointer_t)hwc2_set_color_mode;
    g_functions[HWC2_FUNCTION_SET_COLOR_TRANSFORM] =
            (hwc2_function_pointer_t)hwc2_set_color_transform;
    g_functions[HWC2_FUNCTION_SET_CURSOR_POSITION] =
            (hwc2_function_pointer_t)hwc2_set_cursor_position;
    g_functions[HWC2_FUNCTION_SET_LAYER_BLEND_MODE] =
            (hwc2_function_pointer_t)hwc2_set_layer_blend_mode;
    g_functions[HWC2_FUNCTION_SET_LAYER_BUFFER] =
            (hwc2_function_pointer_t)hwc2_set_layer_buffer;
    g_functions[HWC2_FUNCTION_SET_LAYER_COLOR] =
            (hwc2_function_pointer_t)hwc2_set_layer_color;
    g_functions[HWC2_FUNCTION_SET_LAYER_COMPOSITION_TYPE] =
            (hwc2_function_pointer_t)hwc2_set_layer_composition_type;
    g_functions[HWC2_FUNCTION_SET_LAYER_DATASPACE] =
            (hwc2_function_pointer_t)hwc2_set_layer_dataspace;
    g_functions[HWC2_FUNCTION_SET_LAYER_DISPLAY_FRAME] =
            (hwc2_function_pointer_t)hwc2_set_layer_display_frame;
    g_functions[HWC2_FUNCTION_SET_LAYER_PLANE_ALPHA] =
            (hwc2_function_pointer_t)hwc2_set_layer_plane_alpha;
    g_functions[HWC2_FUNCTION_SET_LAYER_SIDEBAND_STREAM] =
            (hwc2_function_pointer_t)hwc2_set_layer_sideband_stream;
    g_functions[HWC2_FUNCTION_SET_LAYER_SOURCE_CROP] =
            (hwc2_function_pointer_t)hwc2_set_layer_source_crop;
    g_functions[HWC2_FUNCTION_SET_LAYER_SURFACE_DAMAGE] =
            (hwc2_function_pointer_t)hwc2_set_layer_surface_damage;
    g_functions[HWC2_FUNCTION_SET_LAYER_TRANSFORM] =
            (hwc2_function_pointer_t)hwc2_set_layer_transform;
    g_functions[HWC2_FUNCTION_SET_LAYER_VISIBLE_REGION] =
            (hwc2_function_pointer_t)hwc2_set_layer_visible_region;
    g_functions[HWC2_FUNCTION_SET_LAYER_Z_ORDER] =
            (hwc2_function_pointer_t)hwc2_set_layer_z_order;
    g_functions[HWC2_FUNCTION_SET_OUTPUT_BUFFER] =
            (hwc2_function_pointer_t)hwc2_set_output_buffer;
    g_functions[HWC2_FUNCTION_SET_POWER_MODE] =
            (hwc2_function_pointer_t)hwc2_set_power_mode;
    g_functions[HWC2_FUNCTION_SET_VSYNC_ENABLED] =
            (hwc2_function_pointer_t)hwc2_set_vsync_enabled;
    g_functions[HWC2_FUNCTION_VALIDATE_DISPLAY] =
            (hwc2_function_pointer_t)hwc2_validate_display;
    g_functions[HWC2_FUNCTION_SET_LAYER_FLOAT_COLOR] =
            (hwc2_function_pointer_t)hwc2_set_layer_float_color;
    g_functions[HWC2_FUNCTION_SET_LAYER_PER_FRAME_METADATA] =
            (hwc2_function_pointer_t)hwc2_set_layer_per_frame_metadata;
    g_functions[HWC2_FUNCTION_GET_PER_FRAME_METADATA_KEYS] =
            (hwc2_function_pointer_t)hwc2_get_per_frame_metadata_keys;
    g_functions[HWC2_FUNCTION_SET_READBACK_BUFFER] =
            (hwc2_function_pointer_t)hwc2_set_readback_buffer;
    g_functions[HWC2_FUNCTION_GET_READBACK_BUFFER_ATTRIBUTES] =
            (hwc2_function_pointer_t)hwc2_get_readback_buffer_attributes;
    g_functions[HWC2_FUNCTION_GET_READBACK_BUFFER_FENCE] =
            (hwc2_function_pointer_t)hwc2_get_readback_buffer_fence;
    g_functions[HWC2_FUNCTION_GET_RENDER_INTENTS] =
            (hwc2_function_pointer_t)hwc2_get_render_intents;
    g_functions[HWC2_FUNCTION_SET_COLOR_MODE_WITH_RENDER_INTENT] =
            (hwc2_function_pointer_t)hwc2_set_color_mode_with_render_intent;
    g_functions[HWC2_FUNCTION_GET_DATASPACE_SATURATION_MATRIX] =
            (hwc2_function_pointer_t)hwc2_get_dataspace_saturation_matrix;
}

/* ------------------------------------------------------------------ */
/* device lifecycle                                                  */
/* ------------------------------------------------------------------ */

static void hwc2_dev_init(void) {
    TRACE_ENTER("hwc2_dev_init");
    memset(&g_dev, 0, sizeof(g_dev));
    pthread_mutex_init(&g_dev.lock, NULL);
    g_dev.next_layer_id = 0;
    g_dev.connected = 1;
    g_dev.power_mode = HWC2_POWER_MODE_OFF;
    g_dev.vsync_enabled = HWC2_VSYNC_DISABLE;
    g_dev.active_config = HWC2_PRIMARY_CONFIG;
    g_dev.client_target_fence = -1;

    g_dev.base.common.tag = HARDWARE_DEVICE_TAG;
    g_dev.base.common.version = HWC_DEVICE_API_VERSION_2_0; /* 0x02000001 */
    g_dev.base.common.module = NULL; /* filled by hwc2_open */
    g_dev.base.common.close = hwc2_close_dev;
    g_dev.base.getCapabilities = hwc2_get_capabilities;
    g_dev.base.getFunction = hwc2_get_function;

    hwc2_fill_function_table();

#if HWC2_SOFTWARE_VSYNC
    g_dev.vsync_thread_running = 1;
    if (pthread_create(&g_dev.vsync_thread, NULL, hwc2_vsync_thread, NULL) != 0) {
        g_dev.vsync_thread_running = 0;
        LOGE("failed to start vsync thread");
    }
#endif
}

static int hwc2_close_dev(struct hw_device_t* device) {
    hwc2_dev_t* dev = (hwc2_dev_t*)device;
    LOGI("hwc2 close");

    if (dev == NULL) return 0;

#if HWC2_SOFTWARE_VSYNC
    if (g_dev.vsync_thread_running) {
        g_dev.vsync_thread_running = 0;
        pthread_join(g_dev.vsync_thread, NULL);
    }
#endif
    close_fence(&g_dev.client_target_fence);
    return 0;
}

/*
 * Public entry point: this is what module->methods->open() and any test
 * harness call.  Returns the device, or NULL.
 */
hwc2_device_t* hwc2_open(const struct hw_module_t* module) {
    /* Turn the panel backlight on before we touch DRM at all: writing this
     * node after our SETCRTC panics the kernel (sprd_bl <-> DPU conflict). */
    set_backlight(HWC2_BACKLIGHT_ON);
    hwc2_dev_init();
    g_dev.base.common.module = (struct hw_module_t*)module;
    LOGI("hwc2_open: %dx%d @ %d Hz", HWC2_PANEL_WIDTH, HWC2_PANEL_HEIGHT,
         1000000000 / HWC2_PANEL_VSYNC_NS);
    return &g_dev.base;
}

void hwc2_close(hwc2_device_t* device) {
    if (device == NULL) return;
    hwc2_close_dev(&device->common);
}

/* ------------------------------------------------------------------ */
/* HAL module glue                                                   */
/* ------------------------------------------------------------------ */

static int hwc2_module_open(const struct hw_module_t* module, const char* id,
                            struct hw_device_t** device) {
    hwc2_device_t* dev;

    if (id == NULL || strcmp(id, HWC_HARDWARE_COMPOSER) != 0) {
        LOGE("open: unsupported device name \"%s\"", id ? id : "(null)");
        return -22; /* -EINVAL */
    }
    dev = hwc2_open(module);
    if (dev == NULL) return -12; /* -ENOMEM */

    *device = &dev->common;
    return 0;
}

static struct hw_module_methods_t hwc2_module_methods = {
        .open = hwc2_module_open,
};

struct hw_module_t HAL_MODULE_INFO_SYM = {
        .tag = HARDWARE_MODULE_TAG,
        .module_api_version = HWC_MODULE_API_VERSION_0_1, /* 0x0001 */
        .hal_api_version = HARDWARE_HAL_API_VERSION,     /* 0x0100 */
        .id = HWC_HARDWARE_MODULE_ID,                    /* "hwcomposer" */
        .name = "custom HWC2 (UD710)",
        .author = "custom",
        .methods = &hwc2_module_methods,
        .dso = NULL,
        .reserved = {0},
};
