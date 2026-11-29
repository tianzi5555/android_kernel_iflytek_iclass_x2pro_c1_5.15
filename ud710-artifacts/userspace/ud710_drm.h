/* ud710_drm.h -- raw DRM/KMS helper used by the custom HWComposer. */
#ifndef UD710_DRM_H
#define UD710_DRM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Open /dev/dri/card0, pick the connected connector's CRTC and mode. */
int ud710_drm_init(int width, int height);

/* Report the mode the panel is actually running. */
int ud710_drm_mode_info(int* w, int* h);

/* Fill the panel with a solid colour through a dumb buffer.
 * This proves the userspace -> DPU path without touching any vendor code. */
int ud710_drm_splash(uint32_t color);

/* Import a gralloc handle's dma-buf and flip it onto the panel.
 * nh is a native_handle_t* (its data[0] is the prime fd). */
int ud710_drm_present(const void* nh, int width, int height, int stride_px);

void ud710_drm_close(void);

/* Scanout-through-a-dumb-buffer path (works even though the kernel refuses
 * PRIME import of gralloc dma-bufs): allocate one dumb buffer, keep it mapped,
 * copy caller pixels into it row by row and page-flip. */
int ud710_drm_alloc_scanout(void);
int ud710_drm_push(const void* src, int src_stride_bytes);

#ifdef __cplusplus
}
#endif

#endif /* UD710_DRM_H */
