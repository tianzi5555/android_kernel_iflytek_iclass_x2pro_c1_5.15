/* ud710_probe6.c -- find the largest dumb buffer that fits, then display it.
 *
 * probe5 facts: 64x64 dumb ok, 1200x1920 dumb ENOMEM, ION_ALLOC ENODEV,
 * meminfo shows 2.1 GB free -> the constraint is contiguous (CMA) memory, not
 * RAM.  The DPU has a scaler, so a smaller framebuffer can still be scanned out
 * with the real 1200x1920 mode.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define IOCTL_GETCONNECTOR 0xC05064A7UL
#define IOCTL_GETCRTC      0xC06864A1UL
#define IOCTL_SETCRTC      0xC06864A2UL
#define IOCTL_CREATE_DUMB  0xC02064B2UL
#define IOCTL_MAP_DUMB     0xC01064B3UL
#define IOCTL_ADDFB        0xC01C64AEUL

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
struct crtc {
    uint64_t set_connectors_ptr;
    uint32_t count_connectors, crtc_id, fb_id, x, y, gamma_size, mode_valid;
    struct modeinfo mode;
};
struct create_dumb { uint32_t height, width, bpp, flags, handle, pitch; uint64_t size; };
struct map_dumb { uint32_t handle, pad; uint64_t offset; };
struct fb_cmd { uint32_t fb_id, width, height, pitch, bpp, depth, handle; };

static void* M(size_t n) {
    void* p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return p == MAP_FAILED ? NULL : p;
}

int main(void) {
    int fd;
    struct crtc* cr;
    struct modeinfo mode;
    int conn_id = 94, crtc_id = 87;
    static const int sizes[][2] = {
        {1200, 1920}, {960, 1536}, {720, 1152}, {600, 960},
        {480, 768}, {300, 480}, {160, 256}, {64, 64}
    };
    int best = -1, i;
    struct create_dumb* chosen = NULL;

    setvbuf(stdout, NULL, _IONBF, 0);
    fd = open("/dev/dri/card0", O_RDWR | O_CLOEXEC);
    printf("card0 fd=%d\n", fd);
    if (fd < 0) return 1;

    cr = M(4096);
    memset(cr, 0, sizeof(*cr));
    cr->crtc_id = (uint32_t)crtc_id;
    if (ioctl(fd, IOCTL_GETCRTC, cr) < 0) { printf("GETCRTC errno=%d\n", errno); return 1; }
    mode = cr->mode;
    printf("panel mode %ux%u clock=%u\n", mode.hdisplay, mode.vdisplay, mode.clock);

    for (i = 0; i < (int)(sizeof(sizes) / sizeof(sizes[0])); i++) {
        struct create_dumb* cd = M(4096);
        int r;
        memset(cd, 0, sizeof(*cd));
        cd->width = (uint32_t)sizes[i][0];
        cd->height = (uint32_t)sizes[i][1];
        cd->bpp = 32;
        r = ioctl(fd, IOCTL_CREATE_DUMB, cd);
        printf("dumb %dx%d (%u KB) -> r=%d errno=%d", sizes[i][0], sizes[i][1],
               (unsigned)((uint32_t)sizes[i][0] * sizes[i][1] * 4 / 1024), r, errno);
        if (r == 0) {
            printf(" handle=%u pitch=%u size=%llu\n", cd->handle, cd->pitch,
                   (unsigned long long)cd->size);
            if (best < 0) { best = i; chosen = cd; }
        } else {
            printf("\n");
        }
    }
    if (best < 0) { printf("no dumb buffer at all\n"); return 1; }
    printf("using %dx%d (handle=%u pitch=%u)\n", sizes[best][0], sizes[best][1],
           chosen->handle, chosen->pitch);

    {
        struct map_dumb* md = M(4096);
        struct fb_cmd* fb = M(4096);
        struct crtc* sc = M(4096);
        uint32_t* ch = M(4096);
        void* m;
        uint32_t* px;
        size_t n, k;
        int r;

        memset(md, 0, sizeof(*md));
        md->handle = chosen->handle;
        if (ioctl(fd, IOCTL_MAP_DUMB, md) < 0) { printf("MAPDUMB errno=%d\n", errno); return 1; }
        m = mmap(NULL, chosen->size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)md->offset);
        if (m == MAP_FAILED) { printf("mmap errno=%d\n", errno); return 1; }
        px = (uint32_t*)m;
        n = (size_t)(chosen->pitch / 4) * chosen->height;
        for (k = 0; k < n; k++) px[k] = 0xFF3060A0u;
        msync(m, chosen->size, MS_SYNC);
        munmap(m, chosen->size);
        printf("filled %zu px\n", n);

        memset(fb, 0, sizeof(*fb));
        fb->width = chosen->width;
        fb->height = chosen->height;
        fb->pitch = chosen->pitch;
        fb->bpp = 32; fb->depth = 24; fb->handle = chosen->handle;
        r = ioctl(fd, IOCTL_ADDFB, fb);
        printf("ADDFB -> r=%d errno=%d fb_id=%u\n", r, errno, fb->fb_id);
        if (r < 0) return 1;

        ch[0] = (uint32_t)conn_id;
        memset(sc, 0, sizeof(*sc));
        sc->set_connectors_ptr = (uint64_t)(uintptr_t)ch;
        sc->count_connectors = 1;
        sc->crtc_id = (uint32_t)crtc_id;
        sc->fb_id = fb->fb_id;
        sc->mode_valid = 1;
        sc->mode = mode;
        r = ioctl(fd, IOCTL_SETCRTC, sc);
        printf("SETCRTC -> r=%d errno=%d\n", r, errno);
        if (r == 0) printf("RESULT: panel should show 0xFF3060A0 (scaled)\n");
    }
    sleep(600);
    return 0;
}
