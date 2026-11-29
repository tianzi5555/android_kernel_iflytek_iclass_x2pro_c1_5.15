#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v61: make sprd-drm actually accept gralloc dma-bufs.

Measured on device (v60): DRM_IOCTL_PRIME_FD_TO_HANDLE on /dev/dri/card0 returns
EINVAL for every gralloc fd (the fds really are /dmabuf:).  Without PRIME import
AddFB2 can never succeed, so neither the vendor HWComposer nor a custom one can
ever put a frame on the panel.

This patch:
  * installs sprd_gem_prime_import() as drm_driver.gem_prime_import,
  * logs every step of the generic import path (so the boot log tells us exactly
    which call returns EINVAL),
  * falls back to importing straight from the ION buffer when the generic
    attach/map path fails.

Marker strings used by CI gates: "UD710v61:"
"""
import os
import sys

MARK = "UD710v61:"

FUNC = r'''
/* ---- UD710v61: prime import with diagnostics + ION fallback ---- */
struct drm_gem_object *sprd_gem_prime_import(struct drm_device *drm,
					     struct dma_buf *dma_buf)
{
	struct dma_buf_attachment *attach;
	struct sg_table *sgt;
	struct drm_gem_object *obj;
	struct ion_buffer *ionbuf;
	struct sprd_gem_obj *g;
	unsigned long long phys;

	pr_info("UD710v61: prime_import enter size=%zu exp=%s\n",
		(size_t)dma_buf->size, dma_buf->exp_name);

	attach = dma_buf_attach(dma_buf, drm->dev);
	if (IS_ERR(attach)) {
		pr_info("UD710v61: dma_buf_attach FAILED %ld\n", PTR_ERR(attach));
		goto fallback;
	}
	sgt = dma_buf_map_attachment(attach, DMA_BIDIRECTIONAL);
	if (IS_ERR(sgt)) {
		pr_info("UD710v61: map_attachment FAILED %ld\n", PTR_ERR(sgt));
		dma_buf_detach(dma_buf, attach);
		goto fallback;
	}
	pr_info("UD710v61: attach ok nents=%u\n", sgt->nents);

	obj = sprd_gem_prime_import_sg_table(drm, attach, sgt);
	if (IS_ERR(obj)) {
		pr_info("UD710v61: import_sg_table FAILED %ld\n", PTR_ERR(obj));
		dma_buf_unmap_attachment(attach, sgt, DMA_BIDIRECTIONAL);
		dma_buf_detach(dma_buf, attach);
		goto fallback;
	}
	obj->import_attach = attach;
	pr_info("UD710v61: generic import OK obj=%p\n", obj);
	return obj;

fallback:
	ionbuf = ion_dmabuf_to_buffer(dma_buf);
	if (IS_ERR(ionbuf)) {
		pr_info("UD710v61: not an ion buffer, giving up\n");
		return ERR_PTR(-EINVAL);
	}
	phys = (unsigned long long)sg_phys(ionbuf->sg_table->sgl);
	pr_info("UD710v61: ion fallback heap=%d nents=%u phys=0x%llx\n",
		ionbuf->heap ? ionbuf->heap->type : -1,
		ionbuf->sg_table->nents, phys);

	g = sprd_gem_obj_create(drm, dma_buf->size);
	if (IS_ERR(g))
		return ERR_CAST(g);
	g->need_iommu = (!ionbuf->heap ||
			 ionbuf->heap->type == ION_HEAP_TYPE_SYSTEM ||
			 ionbuf->sg_table->nents != 1 ||
			 phys > (unsigned long long)U32_MAX);
	if (!g->need_iommu)
		g->dma_addr = sg_phys(ionbuf->sg_table->sgl);
	pr_info("UD710v61: ion fallback obj=%p need_iommu=%d dma=0x%llx\n",
		&g->base, g->need_iommu, (unsigned long long)g->dma_addr);
	return &g->base;
}
'''


def patch(path, old, new, tag):
    with open(path, "r", encoding="utf-8", errors="surrogateescape") as f:
        s = f.read()
    if new in s or (MARK in s and tag != "call"):
        print("[SKIP] %s (%s)" % (path, tag))
        return True
    if old not in s:
        print("[FAIL] %s: pattern not found (%s)" % (path, tag))
        return False
    s = s.replace(old, new, 1)
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write(s)
    print("[OK] %s (%s)" % (path, tag))
    return True


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "linux"
    disp = os.path.join(root, "drivers/unisoc_platform/sprd_disp")
    gem_c = os.path.join(disp, "sprd_gem.c")
    gem_h = os.path.join(disp, "sprd_gem.h")
    drm_c = os.path.join(disp, "sprd_drm.c")

    ok = True

    # 1) append the new import function to sprd_gem.c
    with open(gem_c, "r", encoding="utf-8", errors="surrogateescape") as f:
        src = f.read()
    if MARK not in src:
        src += FUNC
        with open(gem_c, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(src)
        print("[OK] %s (append import fn)" % gem_c)
    else:
        print("[SKIP] %s (append)" % gem_c)

    # 2) declare it in sprd_gem.h
    ok &= patch(gem_h,
                "struct drm_gem_object *sprd_gem_prime_import_sg_table(",
                "struct drm_gem_object *sprd_gem_prime_import("
                "struct drm_device *drm, struct dma_buf *dma_buf);\n"
                "struct drm_gem_object *sprd_gem_prime_import_sg_table(",
                "header decl")

    # 3) point drm_driver at it
    ok &= patch(drm_c,
                ".gem_prime_import\t= drm_gem_prime_import,",
                ".gem_prime_import\t= sprd_gem_prime_import,",
                "driver hook")

    if not ok:
        sys.exit(1)
    print("v61 done")


if __name__ == "__main__":
    main()
