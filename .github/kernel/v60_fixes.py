#!/usr/bin/env python3
"""v60 fixes based on log_041 (v59):
1. sprd_dsi_panel.c: ignore sprd,surface-width/height (1296x2368 USERDEF mode)
   so sprd_dsi.c does not delete the native 1200x1920 PREFERRED mode; 3x 1200x1920x4
   (27.6 MB) fits in 27 MB carveout_fb, avoiding v47's 3rd-buffer -ENOMEM.
2. trusty-log.c: restore 4.14 contiguous-buffer ABI for SMC_SC_SHARED_LOG_ADD
   (pa + byte_size) instead of 5.15's 4 KB pfn_list page, stopping TOS from
   overflowing into adjacent kernel memory (netd libc.so PTE corruption).
3. sprd_sc27xx_fuel_gauge.c: fallback from sprd,calib-resistance-micro-ohms
   to 4.14's sprd,calib-resistance-real (or default 10000) so sprd-fgu probes.
4. sprd_vchg_detect.c: fallback to USB_PHY_TYPE_USB2 when DT charger-manager
   lacks a "phys" phandle.
5. charger-manager.c: allow optional secondary chargers (e.g. eta6937_charger,
   disabled in Kconfig) to be pruned when absent so battery power_supply probes
   and healthd stops triggering false shutdown,battery at 164s.
"""
import sys
from pathlib import Path


def replace_once(path: Path, old: bytes, new: bytes, label: str):
    if not path.is_file():
        raise SystemExit(f"[MISS] {label}: {path}")
    src = path.read_bytes()
    if new in src:
        print(f"[SKIP] {label} already applied")
        return
    n = src.count(old)
    if n != 1:
        raise SystemExit(f"[WARN] {label}: pattern count = {n}")
    path.write_bytes(src.replace(old, new, 1))
    print(f"[OK] {label}")


def fix_panel_native_mode(root: Path):
    p = root / "drivers/unisoc_platform/sprd_disp/sprd_dsi_panel.c"
    replace_once(
        p,
        b"""\tof_property_read_u32(np, "sprd,surface-width", &surface_width);
\tof_property_read_u32(np, "sprd,surface-height", &surface_height);
\tif (surface_width && surface_height) {""",
        b"""\tof_property_read_u32(np, "sprd,surface-width", &surface_width);
\tof_property_read_u32(np, "sprd,surface-height", &surface_height);
\tif (surface_width && surface_height)
\t\tDRM_INFO("UD710v60: ignoring surface mode %ux%u, keeping native panel mode\\n",
\t\t\t surface_width, surface_height);
\tif (0 && surface_width && surface_height) {""",
        "sprd_dsi_panel.c: keep native 1200x1920 mode",
    )


def fix_trusty_log_contiguous(root: Path):
    p = root / "drivers/trusty/trusty-log.c"
    replace_once(
        p,
        b"""static void trusty_log_free_pages(struct page **pages, size_t num_pages,
\t\t\t\t  void *va)
{
\tsize_t n = num_pages;

\tif (va != NULL)
\t\tvm_unmap_ram(va, num_pages);

\twhile (n--)
\t\t__free_page(pages[n]);
\tkfree(pages);
}

static struct page **trusty_log_alloc_pages(size_t size, void **va)
{
\tstruct page *page, **pages;
\tvoid *addr;
\tint i, n;
\tint result = 0;

\tif (size == 0 || size > (TRUSTY_LOG_MAX_SIZE >> PAGE_SHIFT))
\t\treturn ERR_PTR(-EINVAL);

\tn = size;
\tpages = kmalloc_array(n, sizeof(struct page *), GFP_KERNEL);
\tif (!pages)
\t\treturn ERR_PTR(-ENOMEM);

\tfor (i = 0; i < n; i++) {
\t\tpage = alloc_page(GFP_KERNEL | __GFP_HIGHMEM);
\t\tif (!page) {
\t\t\tresult = -ENOMEM;
\t\t\tgoto err;
\t\t}
\t\tpages[i] = page;
\t}

\t//addr = vm_map_ram(pages, n, -1, PAGE_KERNEL);
\taddr = vm_map_ram(pages, n, -1);
\tif (!addr) {
\t\tresult = -ENOMEM;
\t\tgoto err;
\t}
\t*va = addr;

\treturn pages;

err:
\ttrusty_log_free_pages(pages, i, NULL);
\treturn ERR_PTR(result);
}

static void *trusty_log_register_buf(struct device *trusty_dev,
\t\t\t\t     struct page **pages, size_t num_pages)
{
\tuint64_t *pfn_list;
\tu32 high_4bytes;
\tphys_addr_t pa;
\tint n = num_pages;
\tint result = 0;

\tif (n * sizeof(uint64_t) > PAGE_SIZE)
\t\treturn ERR_PTR(-EINVAL);

\tpfn_list = (uint64_t *)__get_free_page(GFP_KERNEL | __GFP_ZERO);
\tif (!pfn_list)
\t\treturn ERR_PTR(-ENOMEM);

\twhile (n--)
\t\tpfn_list[n] = page_to_pfn(pages[n]);

\tpa = virt_to_phys(pfn_list);
#ifdef CONFIG_PHYS_ADDR_T_64BIT
\thigh_4bytes = (u32)(pa >> 32);
#else
\thigh_4bytes = 0;
#endif
\tresult = trusty_std_call32(trusty_dev, SMC_SC_SHARED_LOG_ADD,
\t\t\t\t   (u32)pa, high_4bytes, num_pages);
\tif (result < 0) {
\t\tpr_err("Trusty std call SMC_SC_SHARED_LOG_ADD failed(%d)\\n",
\t\t\tresult);
\t\tfree_page((unsigned long)pfn_list);
\t\treturn ERR_PTR(result);
\t}

\treturn pfn_list;
}

static int trusty_log_unregister_buf(struct device *trusty_dev, void *buf)
{
\tint result;
\tu32 high_4bytes;
\tphys_addr_t pa = virt_to_phys(buf);

#ifdef CONFIG_PHYS_ADDR_T_64BIT
\thigh_4bytes = (u32)(pa >> 32);
#else
\thigh_4bytes = 0;
#endif
\tresult = trusty_std_call32(trusty_dev, SMC_SC_SHARED_LOG_RM,
\t\t\t\t   (u32)pa, high_4bytes, 0);
\tif (result) {
\t\tpr_err("Trusty std call SMC_SC_SHARED_LOG_RM failed(%d)\\n",
\t\t       result);
\t\treturn result;
\t}

\tfree_page((unsigned long)buf);

\treturn 0;
}""",
        b"""static void trusty_log_free_pages(struct page **pages, size_t num_pages,
\t\t\t\t  void *va)
{
\tif (pages && pages[0])
\t\t__free_pages(pages[0], get_order(num_pages << PAGE_SHIFT));
\tkfree(pages);
}

static struct page **trusty_log_alloc_pages(size_t size, void **va)
{
\tstruct page *page, **pages;
\tint i, n;

\tif (size == 0 || size > (TRUSTY_LOG_MAX_SIZE >> PAGE_SHIFT))
\t\treturn ERR_PTR(-EINVAL);

\tn = size;
\tpages = kmalloc_array(n, sizeof(struct page *), GFP_KERNEL);
\tif (!pages)
\t\treturn ERR_PTR(-ENOMEM);

\t/* UD710v60: 2020 roc1 TOS expects a physically contiguous log buffer (4.14 ABI). */
\tpage = alloc_pages(GFP_KERNEL | __GFP_ZERO, get_order(n << PAGE_SHIFT));
\tif (!page) {
\t\tkfree(pages);
\t\treturn ERR_PTR(-ENOMEM);
\t}
\tfor (i = 0; i < n; i++)
\t\tpages[i] = page + i;

\t*va = page_address(page);

\treturn pages;
}

static void *trusty_log_register_buf(struct device *trusty_dev,
\t\t\t\t     struct page **pages, size_t num_pages)
{
\tu32 high_4bytes;
\tphys_addr_t pa = page_to_phys(pages[0]);
\tint result = 0;

#ifdef CONFIG_PHYS_ADDR_T_64BIT
\thigh_4bytes = (u32)(pa >> 32);
#else
\thigh_4bytes = 0;
#endif
\tpr_info("UD710v60: trusty-log contiguous %zu B @ %pa\\n",
\t\tnum_pages << PAGE_SHIFT, &pa);
\tresult = trusty_std_call32(trusty_dev, SMC_SC_SHARED_LOG_ADD,
\t\t\t\t   (u32)pa, high_4bytes, num_pages << PAGE_SHIFT);
\tif (result < 0) {
\t\tpr_err("Trusty std call SMC_SC_SHARED_LOG_ADD failed(%d)\\n",
\t\t\tresult);
\t\treturn ERR_PTR(result);
\t}

\treturn pages[0];
}

static int trusty_log_unregister_buf(struct device *trusty_dev, void *buf)
{
\tint result;
\tu32 high_4bytes;
\tphys_addr_t pa = page_to_phys((struct page *)buf);

#ifdef CONFIG_PHYS_ADDR_T_64BIT
\thigh_4bytes = (u32)(pa >> 32);
#else
\thigh_4bytes = 0;
#endif
\tresult = trusty_std_call32(trusty_dev, SMC_SC_SHARED_LOG_RM,
\t\t\t\t   (u32)pa, high_4bytes, 0);
\tif (result) {
\t\tpr_err("Trusty std call SMC_SC_SHARED_LOG_RM failed(%d)\\n",
\t\t       result);
\t\treturn result;
\t}

\treturn 0;
}""",
        "trusty-log.c: contiguous shared log buffer (4.14 TOS ABI)",
    )


def fix_fgu_calib_resist(root: Path):
    p = root / "drivers/power/supply/sprd_sc27xx_fuel_gauge.c"
    replace_once(
        p,
        b"""\tret = device_property_read_u32(dev, "sprd,calib-resistance-micro-ohms",
\t\t\t\t       &info->calib_resist);
\tif (ret) {
\t\tdev_err(dev, "failed to get fgu calibration resistance\\n");
\t\treturn ERR_PTR(ret);
\t}""",
        b"""\tret = device_property_read_u32(dev, "sprd,calib-resistance-micro-ohms",
\t\t\t\t       &info->calib_resist);
\tif (ret) {
\t\tif (device_property_read_u32(dev, "sprd,calib-resistance-real",
\t\t\t\t\t     &info->calib_resist))
\t\t\tinfo->calib_resist = 10000;
\t\tdev_info(dev, "UD710v60: fgu calib_resist=%u from fallback\\n",
\t\t\t info->calib_resist);
\t}""",
        "sprd_sc27xx_fuel_gauge.c: fallback to 4.14 sprd,calib-resistance-real",
    )


def fix_vchg_usb_phy(root: Path):
    p = root / "drivers/power/supply/sprd_vchg_detect.c"
    replace_once(
        p,
        b"""\tinfo->usb_phy = devm_usb_get_phy_by_phandle(info->dev, "phys", 0);
\tif (IS_ERR(info->usb_phy)) {
\t\tdev_err(info->dev, "%s: failed to find USB phy\\n", SPRD_VCHG_TAG);
\t\treturn -EINVAL;
\t}""",
        b"""\tinfo->usb_phy = devm_usb_get_phy_by_phandle(info->dev, "phys", 0);
\tif (IS_ERR(info->usb_phy)) {
\t\tinfo->usb_phy = devm_usb_get_phy(info->dev, USB_PHY_TYPE_USB2);
\t\tif (IS_ERR(info->usb_phy)) {
\t\t\tdev_err(info->dev, "%s: failed to find USB phy\\n", SPRD_VCHG_TAG);
\t\t\treturn -EINVAL;
\t\t}
\t\tdev_info(info->dev, "UD710v60: vchg using USB2 phy fallback\\n");
\t}""",
        "sprd_vchg_detect.c: USB2 phy fallback when DT charger-manager lacks phys",
    )


def fix_charger_manager_optional(root: Path):
    p = root / "drivers/power/supply/charger-manager.c"
    replace_once(
        p,
        b"""\t/* Check if charger's supplies are present at probe */
\tfor (i = 0; desc->psy_charger_stat[i]; i++) {
\t\tpsy = power_supply_get_by_name(desc->psy_charger_stat[i]);
\t\tif (!psy) {
\t\t\tdev_err(cm->dev, "Cannot find power supply \\"%s\\"\\n",
\t\t\t\tdesc->psy_charger_stat[i]);
\t\t\treturn -EPROBE_DEFER;
\t\t}
\t\tpower_supply_put(psy);
\t}""",
        b"""\t/* Check if charger's supplies are present at probe */
\tfor (i = 0; desc->psy_charger_stat[i]; i++) {
\t\tpsy = power_supply_get_by_name(desc->psy_charger_stat[i]);
\t\tif (!psy) {
\t\t\tif (i > 0) {
\t\t\t\tdev_warn(cm->dev, "UD710v60: optional charger %s absent, dropping\\n",
\t\t\t\t\t desc->psy_charger_stat[i]);
\t\t\t\tdesc->psy_charger_stat[i] = NULL;
\t\t\t\tbreak;
\t\t\t}
\t\t\tdev_err(cm->dev, "Cannot find power supply \\"%s\\"\\n",
\t\t\t\tdesc->psy_charger_stat[i]);
\t\t\treturn -EPROBE_DEFER;
\t\t}
\t\tpower_supply_put(psy);
\t}""",
        "charger-manager.c: prune absent optional secondary charger",
    )


# ---- UD710v61: make sprd-drm accept gralloc dma-bufs -------------------
# Measured on device: DRM_IOCTL_PRIME_FD_TO_HANDLE on /dev/dri/card0 returns
# EINVAL for every gralloc fd (the fds really are /dmabuf:).  Without PRIME
# import, AddFB2 can never succeed and no frame can reach the panel.
# This installs a custom .gem_prime_import that logs every step and falls back
# to importing straight from the ION buffer.
V61_FUNC = r"""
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
"""


def fix_prime_import(root):
    disp = root / "drivers/unisoc_platform/sprd_disp"
    gem_c = disp / "sprd_gem.c"
    gem_h = disp / "sprd_gem.h"
    drm_c = disp / "sprd_drm.c"

    src = gem_c.read_text(encoding="utf-8", errors="surrogateescape")
    if "UD710v61:" in src:
        print("[SKIP] sprd_gem.c prime import (already applied)")
    else:
        gem_c.write_text(src + V61_FUNC, encoding="utf-8",
                         errors="surrogateescape")
        print("[OK] sprd_gem.c prime import")

    h = gem_h.read_text(encoding="utf-8", errors="surrogateescape")
    if "sprd_gem_prime_import(struct drm_device" in h:
        print("[SKIP] sprd_gem.h decl")
    else:
        anchor = "struct drm_gem_object *sprd_gem_prime_import_sg_table("
        if anchor not in h:
            raise SystemExit("[FAIL] sprd_gem.h anchor missing")
        h = h.replace(anchor,
                      "struct drm_gem_object *sprd_gem_prime_import("
                      "struct drm_device *drm, struct dma_buf *dma_buf);\n"
                      + anchor, 1)
        gem_h.write_text(h, encoding="utf-8", errors="surrogateescape")
        print("[OK] sprd_gem.h decl")

    d = drm_c.read_text(encoding="utf-8", errors="surrogateescape")
    if "sprd_gem_prime_import," in d:
        print("[SKIP] sprd_drm.c hook")
    else:
        old = ".gem_prime_import\t= drm_gem_prime_import,"
        if old not in d:
            raise SystemExit("[FAIL] sprd_drm.c hook anchor missing")
        d = d.replace(old, ".gem_prime_import\t= sprd_gem_prime_import,", 1)
        drm_c.write_text(d, encoding="utf-8", errors="surrogateescape")
        print("[OK] sprd_drm.c hook")


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    fix_panel_native_mode(root)
    fix_trusty_log_contiguous(root)
    fix_fgu_calib_resist(root)
    fix_vchg_usb_phy(root)
    fix_charger_manager_optional(root)
    fix_prime_import(root)
    print("v60 fixes done")


if __name__ == "__main__":
    main()
