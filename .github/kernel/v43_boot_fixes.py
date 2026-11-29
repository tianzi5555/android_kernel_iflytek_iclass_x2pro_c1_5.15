#!/usr/bin/env python3
"""v43 boot-completion fixes for UD710 (CB-X2) Linux 5.15 kernel.

Fixes:
  1. Display / HWC exit-1:
     - sprd_iommu.c: accept "sprd,iommuexroc1-*" alongside "unisoc,iommuexroc1-*"
       so 20300000.iommu probes and fw_devlink unblocks 20300000.dpu -> sprd_drm_bind.
     - sprd_drm.c + pvr_platform_drv.c: export sprd_drm_card0_ready and defer pvr_probe
       (up to 15s) until sprd-drm registers /dev/dri/card0 (minor 0), so
       hwcomposer/dpu/gsp open sprd-drm on /dev/dri/card0 instead of GPU render node.
  2. USB / ADB UDC (-19) & Power Domain (-22):
     - sc27xx_typec.c: fall back from "sprd,mode" to 4.14 DTB's "mode".
     - sipa_sys_pd.c: default num=16 when "reg-size" is absent (unblocks pd_ipa_sys
       required by dwc3@20f00000).
  3. SIPC (-22):
     - spipe.c / spool.c: fall back from ("label", parent "reg", "reg") to 4.14
       DTB properties ("sprd,name", "sprd,dst", "sprd,channel").
  4. Trusty CustomIPI (-22):
     - arch/arm64/kernel/smp.c + drivers/irqchip/irq-gic-v3.c: port "android,CustomIPI"
       irq domain and SGI dispatch (IPI_TRUSTY_SMC=13) to Linux 5.15.
"""

import sys
from pathlib import Path


def replace_once(path: Path, old: bytes, new: bytes, label: str):
    src = path.read_bytes()
    if b"\r\n" in src:
        old = old.replace(b"\n", b"\r\n")
        new = new.replace(b"\n", b"\r\n")
    c_old = src.count(old)
    c_new = src.count(new)
    if c_new == 1:
        print(f"[SKIP] {label} already applied ({path})")
        return
    if c_old == 1 and c_new == 0:
        path.write_bytes(src.replace(old, new, 1))
        print(f"[OK] {label} ({path})")
        return
    raise SystemExit(f"[FAIL] {label} in {path}: count(old)={c_old}, count(new)={c_new}")


def patch_iommu(root: Path):
    p = root / "drivers/unisoc_platform/iommu/sprd_iommu.c"
    old = b'''\t{ .compatible = "unisoc,iommuexroc1-dispc",
\t   .data = (void *)(IOMMU_EXROC1_DISP)},

\t{ .compatible = "unisoc,iommuexroc1-vsp",
\t   .data = (void *)(IOMMU_EXROC1_VSP)},

\t{ .compatible = "unisoc,iommuexroc1-dcam",
\t   .data = (void *)(IOMMU_EXROC1_DCAM)},

\t{ .compatible = "unisoc,iommuexroc1-isp",
\t   .data = (void *)(IOMMU_EXROC1_ISP)},

\t{ .compatible = "unisoc,iommuexroc1-cpp",
\t   .data = (void *)(IOMMU_EXROC1_CPP)},

\t{ .compatible = "unisoc,iommuexroc1-jpg",
\t   .data = (void *)(IOMMU_EXROC1_JPG)},

\t{ .compatible = "unisoc,iommuexroc1-fd",
\t  .data = (void *)(IOMMU_EXROC1_FD)},

\t{ .compatible = "unisoc,iommuexroc1-ai",
\t  .data = (void *)(IOMMU_EXROC1_AI)},

\t{ .compatible = "unisoc,iommuexroc1-epp",
\t  .data = (void *)(IOMMU_EXROC1_EPP)},

\t{ .compatible = "unisoc,iommuexroc1-edp",

\t  .data = (void *)(IOMMU_EXROC1_EDP)},'''

    new = old + b'''

\t/* UD710v43: 4.14 DTB uses sprd,iommuexroc1-* compatibles */
\t{ .compatible = "sprd,iommuexroc1-dispc",
\t   .data = (void *)(IOMMU_EXROC1_DISP)},
\t{ .compatible = "sprd,iommuexroc1-vsp",
\t   .data = (void *)(IOMMU_EXROC1_VSP)},
\t{ .compatible = "sprd,iommuexroc1-dcam",
\t   .data = (void *)(IOMMU_EXROC1_DCAM)},
\t{ .compatible = "sprd,iommuexroc1-isp",
\t   .data = (void *)(IOMMU_EXROC1_ISP)},
\t{ .compatible = "sprd,iommuexroc1-cpp",
\t   .data = (void *)(IOMMU_EXROC1_CPP)},
\t{ .compatible = "sprd,iommuexroc1-jpg",
\t   .data = (void *)(IOMMU_EXROC1_JPG)},
\t{ .compatible = "sprd,iommuexroc1-fd",
\t  .data = (void *)(IOMMU_EXROC1_FD)},
\t{ .compatible = "sprd,iommuexroc1-ai",
\t  .data = (void *)(IOMMU_EXROC1_AI)},
\t{ .compatible = "sprd,iommuexroc1-epp",
\t  .data = (void *)(IOMMU_EXROC1_EPP)},
\t{ .compatible = "sprd,iommuexroc1-edp",
\t  .data = (void *)(IOMMU_EXROC1_EDP)},'''
    replace_once(p, old, new, "sprd_iommu sprd,iommuexroc1-* aliases")


def patch_drm_order(root: Path):
    drm_p = root / "drivers/unisoc_platform/sprd_disp/sprd_drm.c"
    replace_once(
        drm_p,
        b"static int sprd_drm_bind(struct device *dev)\n{",
        b"bool sprd_drm_card0_ready;\nEXPORT_SYMBOL(sprd_drm_card0_ready);\n\nstatic int sprd_drm_bind(struct device *dev)\n{",
        "sprd_drm_card0_ready export",
    )
    replace_once(
        drm_p,
        b"""\terr = drm_dev_register(drm, 0);
\tif (err < 0)
\t\tgoto err_kms_helper_poll_fini;

\treturn 0;""",
        b"""\terr = drm_dev_register(drm, 0);
\tif (err < 0)
\t\tgoto err_kms_helper_poll_fini;

\tsprd_drm_card0_ready = true;
\tpr_info("UD710v43: sprd_drm card0 ready (minor %d)\\n",
\t\tdrm->primary ? drm->primary->index : -1);

\treturn 0;""",
        "sprd_drm_card0_ready set",
    )

    pvr_p = root / "drivers/gpu/rogue/kernel/drivers/staging/imgtec/pvr_platform_drv.c"
    replace_once(
        pvr_p,
        b"#include <linux/platform_device.h>\n#include <linux/version.h>",
        b"#include <linux/jiffies.h>\n#include <linux/platform_device.h>\n#include <linux/version.h>",
        "pvr_platform_drv jiffies include",
    )
    replace_once(
        pvr_p,
        b"""static int pvr_probe(struct platform_device *pdev)
{
#if (LINUX_VERSION_CODE >= KERNEL_VERSION(3, 18, 0))
\tstruct drm_device *ddev;
\tint ret;

\tDRM_DEBUG_DRIVER("device %p\\n", &pdev->dev);""",
        b"""extern bool sprd_drm_card0_ready;

static int pvr_probe(struct platform_device *pdev)
{
#if (LINUX_VERSION_CODE >= KERNEL_VERSION(3, 18, 0))
\tstatic unsigned long card0_wait_deadline;
\tstruct drm_device *ddev;
\tint ret;

\tDRM_DEBUG_DRIVER("device %p\\n", &pdev->dev);
\tif (!card0_wait_deadline)
\t\tcard0_wait_deadline = jiffies + 15 * HZ;
\tif (!sprd_drm_card0_ready && time_before(jiffies, card0_wait_deadline))
\t\treturn -EPROBE_DEFER;""",
        "pvr_probe defer until sprd_drm card0 ready",
    )


def patch_typec(root: Path):
    p = root / "drivers/usb/typec/sc27xx_typec.c"
    replace_once(
        p,
        b"""\tcell = nvmem_cell_get(sc->dev, "typec_cc1_cal");
\tif (IS_ERR(cell))
\t\treturn PTR_ERR(cell);""",
        b"""\tcell = nvmem_cell_get(sc->dev, "typec_cc1_cal");
\tif (IS_ERR(cell))
\t\tcell = nvmem_cell_get(sc->dev, "cc_calib");
\tif (IS_ERR(cell))
\t\treturn PTR_ERR(cell);""",
        "sc27xx_typec cc1_calib fallback",
    )
    replace_once(
        p,
        b"""\tcell = nvmem_cell_get(sc->dev, "typec_cc2_cal");
\tif (IS_ERR(cell))
\t\treturn PTR_ERR(cell);""",
        b"""\tcell = nvmem_cell_get(sc->dev, "typec_cc2_cal");
\tif (IS_ERR(cell))
\t\tcell = nvmem_cell_get(sc->dev, "cc_calib");
\tif (IS_ERR(cell))
\t\treturn PTR_ERR(cell);""",
        "sc27xx_typec cc2_calib fallback",
    )
    replace_once(
        p,
        b"""\tret = of_property_read_u32(node, "sprd,mode", &mode);
\tif (ret) {
\t\tdev_err(dev, "failed to get typec port mode type\\n");
\t\treturn ret;
\t}""",
        b"""\tret = of_property_read_u32(node, "sprd,mode", &mode);
\tif (ret)
\t\tret = of_property_read_u32(node, "mode", &mode);
\tif (ret) {
\t\tdev_err(dev, "failed to get typec port mode type\\n");
\t\treturn ret;
\t}
\tdev_info(dev, "UD710v44: sc27xx-typec mode=%u\\n", mode);""",
        "sc27xx_typec mode fallback + v44 log",
    )
    replace_once(
        p,
        b"""\tret = typec_set_rtrim(sc);
\tif (ret < 0) {
\t\tdev_err(sc->dev, "failed to set typec rtrim %d\\n", ret);
\t\tgoto error;
\t}""",
        b"""\tret = typec_set_rtrim(sc);
\tif (ret < 0)
\t\tdev_warn(sc->dev, "failed to set typec rtrim %d, continuing\\n", ret);""",
        "sc27xx_typec rtrim non-fatal",
    )


def patch_sipc(root: Path):
    sipc = root / "drivers/unisoc_platform/modem/sipc/sipc.c"
    replace_once(
        sipc,
        b"""\t/* Get sipc label */
\terr = of_property_read_string(np, "label", &ipc->name);
\tif (err)
\t\treturn err;
\tdev_info(dev, "label  =%s\\n", ipc->name);

\t/* Get sipc dst */
\terr = of_property_read_u32(np, "reg", &value);
\tif (err)
\t\treturn err;""",
        b"""\t/* Get sipc label (with 4.14 sprd,name fallback) */
\terr = of_property_read_string(np, "label", &ipc->name);
\tif (err)
\t\terr = of_property_read_string(np, "sprd,name", &ipc->name);
\tif (err)
\t\treturn err;
\tdev_info(dev, "label  =%s\\n", ipc->name);

\t/* Get sipc dst (with 4.14 sprd,dst fallback) */
\terr = of_property_read_u32(np, "reg", &value);
\tif (err)
\t\terr = of_property_read_u32(np, "sprd,dst", &value);
\tif (err)
\t\treturn err;""",
        "sipc 4.14 DT fallback",
    )

    spipe = root / "drivers/unisoc_platform/modem/sipc/spipe.c"
    replace_once(
        spipe,
        b"""\t/* Get the label id for the node of spipe */
\tret = of_property_read_string(np, "label", &pdata->name);
\tif (ret)
\t\tgoto error;

\t/* Get sipc dst id, spipe dst is share sipc dst on dtsi
\t * Get the parent of the spipe, it is the node of sipc, get reg
\t */
\tparent_np = of_get_parent(np);
\tif (parent_np) {
\t\tret = of_property_read_u32(parent_np, "reg", (u32 *)&data);
\t\tif (ret)
\t\t\tgoto error;
\t\tpdata->dst = (u8)data;
\t}
\tof_node_put(parent_np);

\t/* Get the channel id for the node of spipe */
\tret = of_property_read_u32(np, "reg", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->channel = (u8)data;""",
        b"""\t/* Get the label id for the node of spipe (with 4.14 DTB fallback) */
\tret = of_property_read_string(np, "label", &pdata->name);
\tif (ret)
\t\tret = of_property_read_string(np, "sprd,name", &pdata->name);
\tif (ret)
\t\tgoto error;

\t/* Get sipc dst id from parent reg or 4.14 sprd,dst */
\tparent_np = of_get_parent(np);
\tret = -EINVAL;
\tif (parent_np)
\t\tret = of_property_read_u32(parent_np, "reg", (u32 *)&data);
\tof_node_put(parent_np);
\tif (ret)
\t\tret = of_property_read_u32(np, "sprd,dst", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->dst = (u8)data;

\t/* Get the channel id from reg or 4.14 sprd,channel */
\tret = of_property_read_u32(np, "reg", (u32 *)&data);
\tif (ret)
\t\tret = of_property_read_u32(np, "sprd,channel", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->channel = (u8)data;""",
        "spipe 4.14 DT fallback",
    )

    spool = root / "drivers/unisoc_platform/modem/sipc/spool.c"
    replace_once(
        spool,
        b"""\t/* Get the label id for the node of spipe */
\tret = of_property_read_string(np, "label", &pdata->name);
\tif (ret)
\t\tgoto error;

\t/* Get sipc dst id, spipe dst is share sipc dst on dtsi
\t * Get the parent of the spipe, it is the node of sipc, get reg
\t */
\tparent_np = of_get_parent(np);
\tif (parent_np) {
\t\tret = of_property_read_u32(parent_np, "reg", (u32 *)&data);
\t\tif (ret)
\t\t\tgoto error;
\t\tpdata->dst = (u8)data;
\t}
\tof_node_put(parent_np);

\t/* Get the channel id for the node of spipe */
\tret = of_property_read_u32(np, "reg", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->channel = (u8)data;""",
        b"""\t/* Get the label id for the node of spool (with 4.14 DTB fallback) */
\tret = of_property_read_string(np, "label", &pdata->name);
\tif (ret)
\t\tret = of_property_read_string(np, "sprd,name", &pdata->name);
\tif (ret)
\t\tgoto error;

\t/* Get sipc dst id from parent reg or 4.14 sprd,dst */
\tparent_np = of_get_parent(np);
\tret = -EINVAL;
\tif (parent_np)
\t\tret = of_property_read_u32(parent_np, "reg", (u32 *)&data);
\tof_node_put(parent_np);
\tif (ret)
\t\tret = of_property_read_u32(np, "sprd,dst", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->dst = (u8)data;

\t/* Get the channel id from reg or 4.14 sprd,channel */
\tret = of_property_read_u32(np, "reg", (u32 *)&data);
\tif (ret)
\t\tret = of_property_read_u32(np, "sprd,channel", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->channel = (u8)data;""",
        "spool 4.14 DT fallback",
    )


def patch_sipa_sys(root: Path):
    p = root / "drivers/unisoc_platform/net/sipa_sys/sipa_sys_pd.c"
    replace_once(
        p,
        b"""\tret = of_property_read_u32(pdev_p->dev.of_node, "reg-size", &num);
\tif (ret)
\t\treturn ret;""",
        b"""\tret = of_property_read_u32(pdev_p->dev.of_node, "reg-size", &num);
\tif (ret || num < 16)
\t\tnum = 16;""",
        "sipa_sys_pd reg-size fallback",
    )

    phy = root / "drivers/unisoc_platform/net/sipa_sys/sipa_sys_phy/sipa_sys_phy_v1.c"
    replace_once(
        phy,
        b"""\t\trmap = syscon_regmap_lookup_by_phandle_args(np, reg_name,
\t\t\t\t\t\t\t    2, reg_info);
\t\tif (IS_ERR(rmap)) {""",
        b"""\t\trmap = syscon_regmap_lookup_by_phandle_args(np, reg_name,
\t\t\t\t\t\t\t    2, reg_info);
\t\tif (IS_ERR(rmap)) {
\t\t\trmap = syscon_regmap_lookup_by_name(np, reg_name);
\t\t\tif (!IS_ERR(rmap) &&
\t\t\t    syscon_get_args_by_name(np, reg_name, 2, reg_info) != 2)
\t\t\t\trmap = ERR_PTR(-EINVAL);
\t\t}
\t\tif (IS_ERR(rmap)) {""",
        "sipa_sys_phy_v1 syscons/syscon-names fallback",
    )


def patch_custom_ipi(root: Path):
    smp_p = root / "arch/arm64/kernel/smp.c"
    replace_once(
        smp_p,
        b"#include <linux/irq.h>\n#include <linux/irqchip/arm-gic-v3.h>",
        b"#include <linux/irq.h>\n#include <linux/irqdesc.h>\n#include <linux/irqdomain.h>\n#include <linux/irqchip/arm-gic-v3.h>",
        "smp.c irqdomain includes",
    )
    replace_once(
        smp_p,
        b"""enum ipi_msg_type {
\tIPI_RESCHEDULE,
\tIPI_CALL_FUNC,
\tIPI_CPU_STOP,
\tIPI_CPU_CRASH_STOP,
\tIPI_TIMER,
\tIPI_IRQ_WORK,
\tIPI_WAKEUP,
\tNR_IPI
};""",
        b"""enum ipi_msg_type {
\tIPI_RESCHEDULE,
\tIPI_CALL_FUNC,
\tIPI_CPU_STOP,
\tIPI_CPU_CRASH_STOP,
\tIPI_TIMER,
\tIPI_IRQ_WORK,
\tIPI_WAKEUP,
\tNR_IPI,
#ifdef CONFIG_TRUSTY
\tIPI_CUSTOM_FIRST = NR_IPI,
\tIPI_CUSTOM_LAST = 15,
#endif
};""",
        "smp.c IPI_CUSTOM enum",
    )
    replace_once(
        smp_p,
        b"""struct irq_desc **ipi_desc_get(void)
{
\treturn ipi_desc;
}
EXPORT_SYMBOL_GPL(ipi_desc_get);""",
        b"""struct irq_desc **ipi_desc_get(void)
{
\treturn ipi_desc;
}
EXPORT_SYMBOL_GPL(ipi_desc_get);

#ifdef CONFIG_TRUSTY
static struct irq_domain *ipi_custom_irq_domain;
void __weak gic_v3_send_custom_ipi_self(unsigned int hwirq) { }

bool arm64_handle_custom_ipi(u32 ipinr, struct pt_regs *regs)
{
\tif (ipi_custom_irq_domain &&
\t    ipinr >= IPI_CUSTOM_FIRST && ipinr <= IPI_CUSTOM_LAST) {
\t\thandle_domain_irq(ipi_custom_irq_domain, ipinr, regs);
\t\treturn true;
\t}
\treturn false;
}

static void custom_ipi_enable(struct irq_data *data)
{
\tgic_v3_send_custom_ipi_self(data->hwirq);
}

static void custom_ipi_disable(struct irq_data *data)
{
}

static struct irq_chip custom_ipi_chip = {
\t.name\t\t= "CustomIPI",
\t.irq_enable\t= custom_ipi_enable,
\t.irq_disable\t= custom_ipi_disable,
};

static void handle_custom_ipi_irq(struct irq_desc *desc)
{
\tif (!desc->action) {
\t\tpr_crit("CPU%u: Unknown IPI message 0x%x, no custom handler\\n",
\t\t\tsmp_processor_id(), irq_desc_get_irq(desc));
\t\treturn;
\t}

\tif (!cpumask_test_cpu(smp_processor_id(), desc->percpu_enabled))
\t\treturn;

\thandle_percpu_devid_irq(desc);
}

static int custom_ipi_domain_map(struct irq_domain *d, unsigned int irq,
\t\t\t\t irq_hw_number_t hw)
{
\tif (hw < IPI_CUSTOM_FIRST || hw > IPI_CUSTOM_LAST) {
\t\tpr_err("hwirq-%u is not in supported range for CustomIPI IRQ domain\\n",
\t\t       (unsigned int)hw);
\t\treturn -EINVAL;
\t}

\tirq_set_percpu_devid(irq);
\tirq_set_chip_and_handler(irq, &custom_ipi_chip, handle_custom_ipi_irq);
\tirq_set_status_flags(irq, IRQ_NOAUTOEN);

\treturn 0;
}

static const struct irq_domain_ops custom_ipi_domain_ops = {
\t.map = custom_ipi_domain_map,
};

static int __init smp_custom_ipi_init(void)
{
\tstruct device_node *np;

\tnp = of_find_compatible_node(NULL, NULL, "android,CustomIPI");
\tif (np) {
\t\tpr_info("UD710v43: Initializing CustomIPI irq domain\\n");
\t\tipi_custom_irq_domain =
\t\t\tirq_domain_add_linear(np,
\t\t\t\t\t      IPI_CUSTOM_LAST + 1,
\t\t\t\t\t      &custom_ipi_domain_ops,
\t\t\t\t\t      NULL);
\t\tWARN_ON(!ipi_custom_irq_domain);
\t\tof_node_put(np);
\t}
\treturn 0;
}
core_initcall(smp_custom_ipi_init);
#endif""",
        "smp.c CustomIPI domain",
    )

    gic_p = root / "drivers/irqchip/irq-gic-v3.c"
    replace_once(
        gic_p,
        b"""\tgic_complete_ack(irqnr);

\tif (handle_domain_irq(gic_data.domain, irqnr, regs)) {""",
        b"""\tgic_complete_ack(irqnr);

#ifdef CONFIG_TRUSTY
\tif (arm64_handle_custom_ipi(irqnr, regs))
\t\treturn;
#endif

\tif (handle_domain_irq(gic_data.domain, irqnr, regs)) {""",
        "irq-gic-v3.c CustomIPI dispatch",
    )
    replace_once(
        gic_p,
        b"""#include <trace/hooks/gic.h>""",
        b"""#include <trace/hooks/gic.h>

#ifdef CONFIG_TRUSTY
extern bool arm64_handle_custom_ipi(u32 ipinr, struct pt_regs *regs);
#endif""",
        "irq-gic-v3.c CustomIPI extern",
    )
    replace_once(
        gic_p,
        b"""static void gic_ipi_send_mask(struct irq_data *d, const struct cpumask *mask)""",
        b"""#ifdef CONFIG_TRUSTY
void gic_v3_send_custom_ipi_self(unsigned int hwirq)
{
\tunsigned int cpu = smp_processor_id();
\tu64 mpidr = cpu_logical_map(cpu);
\tu64 cluster_id = MPIDR_TO_SGI_CLUSTER_ID(mpidr);
\tu16 tlist = 1 << (mpidr & 0xf);

\tif (hwirq >= 16)
\t\treturn;
\twmb();
\tgic_send_sgi(cluster_id, tlist, hwirq);
}
#endif

static void gic_ipi_send_mask(struct irq_data *d, const struct cpumask *mask)""",
        "irq-gic-v3.c gic_v3_send_custom_ipi_self",
    )


def patch_audcp_defer(root: Path):
    """v45: sprd_audcp_boot probes before audio-sipc has created the SMSG area,
    gets -ENOMEM and fails permanently, so the audio DSP never boots and every
    AMSG/sblock channel open fails -> audioserver SIGSEGV loop."""
    p = root / "drivers/misc/sprd_audio/audiocpboot/sprd_audcp_boot.c"
    replace_once(
        p,
        b"""\tret = aud_get_aud_ipc_smsg_addr(&addr_phy, &addr_vir, &size);
\tif (ret < 0) {
\t\tdev_err(&pdev->dev, "get aud ipc smsg address failed\\n");
\t\tgoto err4;
\t}""",
        b"""\tret = aud_get_aud_ipc_smsg_addr(&addr_phy, &addr_vir, &size);
\tif (ret < 0) {
\t\tdev_err(&pdev->dev, "get aud ipc smsg address failed\\n");
\t\tif (ret == -ENOMEM) {
\t\t\tdev_info(&pdev->dev,
\t\t\t\t "UD710v45: audio sipc not ready, defer probe\\n");
\t\t\tret = -EPROBE_DEFER;
\t\t}
\t\tgoto err4;
\t}""",
        "sprd_audcp_boot defer when audio sipc not ready",
    )


def patch_sipx(root: Path):
    p = root / "drivers/unisoc_platform/modem/sipc/sipx.c"
    replace_once(
        p,
        b"""\t/* Get name */
\tret = of_property_read_string(np, "label", &pdata->name);
\tif (ret)
\t\tgoto error;
\tdev_info(dev, "label  =%s\\n", pdata->name);

\t/* Get dst, sipx dst is share sipc dsti
\t * Get the parent node
\t */
\tparent_np = of_get_parent(np);
\tif (parent_np) {
\t\tret = of_property_read_u32(parent_np, "reg", (u32 *)&data);
\t\tif (ret)
\t\t\tgoto error;
\t\tpdata->dst = (u8)data;
\t\tdev_info(dev, "dst    =%d\\n", pdata->dst);
\t}
\tof_node_put(parent_np);""",
        b"""\t/* Get name (with 4.14 sprd,name fallback) */
\tret = of_property_read_string(np, "label", &pdata->name);
\tif (ret)
\t\tret = of_property_read_string(np, "sprd,name", &pdata->name);
\tif (ret)
\t\tgoto error;
\tdev_info(dev, "label  =%s\\n", pdata->name);

\t/* Get dst: parent reg, else 4.14 sprd,dst */
\tparent_np = of_get_parent(np);
\tret = -EINVAL;
\tif (parent_np)
\t\tret = of_property_read_u32(parent_np, "reg", (u32 *)&data);
\tof_node_put(parent_np);
\tif (ret)
\t\tret = of_property_read_u32(np, "sprd,dst", (u32 *)&data);
\tif (ret)
\t\tgoto error;
\tpdata->dst = (u8)data;
\tdev_info(dev, "dst    =%d\\n", pdata->dst);""",
        "sipx 4.14 DT fallback",
    )


def patch_asoc_card(root: Path):
    """v47: THE audio blocker.

    asoc_sprd_register_card() calls agdsp_access_enable() first and only
    registers the sound card when that succeeds. agdsp_access returns
    -EPROBE_DEFER while the audio DSP (audcp) has not booted, so
    devm_snd_soc_register_card() is NEVER called -> no sound card -> no
    /dev/snd/controlC0 -> audioserver SIGSEGVs -> Android's AudioService
    blocks in system_server and boot never completes.

    The VBC DAIs register independently of audcp, so registering the card
    unconditionally is safe and gives userspace a working /dev/snd.
    """
    p = root / "sound/soc/sprd/roc1/sprd-asoc-card-utils.c"
    replace_once(
        p,
        b"""int asoc_sprd_register_card(struct device *dev, struct snd_soc_card *card)
{
\tint ret = 0;

\tret = agdsp_access_enable();
\tif (!ret) {
\t\tret = devm_snd_soc_register_card(dev, card);
\t\tagdsp_access_disable();
\t}

\treturn ret;
}""",
        b"""int asoc_sprd_register_card(struct device *dev, struct snd_soc_card *card)
{
\tint ret;
\tbool agdsp_on = false;

\tret = agdsp_access_enable();
\tif (ret) {
\t\tpr_warn("%s: agdsp_access_enable failed(%d), registering card anyway\\n",
\t\t\t__func__, ret);
\t} else {
\t\tagdsp_on = true;
\t}

\tret = devm_snd_soc_register_card(dev, card);
\tif (agdsp_on)
\t\tagdsp_access_disable();

\treturn ret;
}""",
        "asoc_sprd_register_card unconditionally registers the card",
    )


def patch_fe_dai_order(root: Path):
    """v48: 5.15 inserted FE_DAI_ID_VOICE_PCM_P at enum index 18, shifting
    FE_DAI_ID_CODEC_TEST (18 -> 19) and FE_DAI_ID_RECOGNISE_CAPTURE (19 -> 20).
    Our 4.14 DTB (dtb_v22/v23) has cpu = <&fe_dai 18> for FE_TEST_CODEC, so it
    accidentally bound to FE_DAI_ID_VOICE_PCM_P (playback-only) -> -22!
    Move FE_DAI_ID_VOICE_PCM_P after FE_DAI_ID_RECOGNISE_CAPTURE so 18/19 match."""
    h = root / "sound/soc/sprd/roc1/platform/sprd-platform-pcm-routing.h"
    replace_once(
        h,
        b"""\tFE_DAI_ID_DUMP,
\tFE_DAI_ID_BTSCO_CAP_AP,
\tFE_DAI_ID_VOICE_PCM_P,
\tFE_DAI_ID_CODEC_TEST,
\tFE_DAI_ID_RECOGNISE_CAPTURE,
\tFE_DAI_ID_MAX""",
        b"""\tFE_DAI_ID_DUMP,
\tFE_DAI_ID_BTSCO_CAP_AP,
\tFE_DAI_ID_CODEC_TEST,
\tFE_DAI_ID_RECOGNISE_CAPTURE,
\tFE_DAI_ID_VOICE_PCM_P,
\tFE_DAI_ID_MAX""",
        "sprd-platform-pcm-routing.h restore FE_DAI_ID_CODEC_TEST=18",
    )

    c = root / "sound/soc/sprd/roc1/dai/vbc/v4/sprd-fe-dai.c"
    replace_once(
        c,
        b"""\t/*18: FE_DAI_ID_VOICE_PCM_P*/
\t{
\t\t.id = FE_DAI_ID_VOICE_PCM_P,
\t\t.name = TO_STRING(FE_DAI_ID_VOICE_PCM_P),
\t\t.probe = fe_dai_probe,
\t\t.playback = {
\t\t\t.stream_name = "FE_IF_VOICE_PCM_P",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t\t.ops = &sprd_fe_dai_ops,
\t},
\t/* 19: FE_DAI_ID_CODEC_TEST */
\t{
\t\t.id = FE_DAI_ID_CODEC_TEST,
\t\t.name = TO_STRING(FE_DAI_ID_CODEC_TEST),
\t\t.playback = {
\t\t\t.stream_name = "FE_DAI_CODEC_TEST_P",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t\t.capture = {
\t\t\t.stream_name = "FE_DAI_CODEC_TEST_C",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t},

\t/* 19: FE_DAI_ID_RECOGNISE_CAPTURE */
\t{
\t\t.id = FE_DAI_ID_RECOGNISE_CAPTURE,
\t\t.name = TO_STRING(FE_DAI_ID_RECOGNISE_CAPTURE),
\t\t.probe = fe_dai_probe,
\t\t.capture = {
\t\t\t.stream_name = "FE_IF_RECOGNISE_CAP_C",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t\t.ops = &sprd_fe_dai_ops,
\t},""",
        b"""\t/* 18: FE_DAI_ID_CODEC_TEST */
\t{
\t\t.id = FE_DAI_ID_CODEC_TEST,
\t\t.name = TO_STRING(FE_DAI_ID_CODEC_TEST),
\t\t.playback = {
\t\t\t.stream_name = "FE_DAI_CODEC_TEST_P",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t\t.capture = {
\t\t\t.stream_name = "FE_DAI_CODEC_TEST_C",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t},

\t/* 19: FE_DAI_ID_RECOGNISE_CAPTURE */
\t{
\t\t.id = FE_DAI_ID_RECOGNISE_CAPTURE,
\t\t.name = TO_STRING(FE_DAI_ID_RECOGNISE_CAPTURE),
\t\t.probe = fe_dai_probe,
\t\t.capture = {
\t\t\t.stream_name = "FE_IF_RECOGNISE_CAP_C",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t\t.ops = &sprd_fe_dai_ops,
\t},

\t/* 20: FE_DAI_ID_VOICE_PCM_P */
\t{
\t\t.id = FE_DAI_ID_VOICE_PCM_P,
\t\t.name = TO_STRING(FE_DAI_ID_VOICE_PCM_P),
\t\t.probe = fe_dai_probe,
\t\t.playback = {
\t\t\t.stream_name = "FE_IF_VOICE_PCM_P",
\t\t\t.rates = SNDRV_PCM_RATE_CONTINUOUS,
\t\t\t.formats = (SNDRV_PCM_FMTBIT_S16_LE |
\t\t\t\t\t\tSNDRV_PCM_FMTBIT_S24_LE),
\t\t\t.channels_min = 1,
\t\t\t.channels_max = 2,
\t\t\t.rate_min = 8000,
\t\t\t.rate_max = 192000,
\t\t},
\t\t.ops = &sprd_fe_dai_ops,
\t},""",
        "sprd-fe-dai.c reorder sprd_fe_dais to match 4.14 IDs",
    )


def patch_asoc_dummy_fallback(root: Path):
    """v48: 鏃ュ織_018 proved system_server blocks forever in StartAudioService ->
    Waiting for service media.audio_policy because audio.primary.ud710.so logs
    'There is no one matched to <sprdphone-sc2730>' -> 'Unable to open the mixer'.
    Register a minimal dummy ALSA card named 'sprdphone-sc2730' if the real
    sound@0 card fails or keeps deferring."""
    p = root / "sound/soc/sprd/roc1/vbc-rxpx-codec-sc27xx.c"
    replace_once(
        p,
        b"""static int vbc_rxpx_codec_sc27xx_probe(struct platform_device *pdev)
{
\tint ret;
\tstruct snd_soc_card *card;
\tstruct asoc_sprd_ptr_num pn_ops = ASOC_SPRD_PRT_NUM(sprd_dai_link_ops);
\tconst struct of_device_id *of_id;
\tstruct sprd_card_data *mdata;

\tasoc_sprd_card_set_ops(&pn_ops);

\tret = asoc_sprd_card_probe(pdev, &card);
\tif (ret) {
\t\tpr_err("ERR: %s, asoc_sprd_card_probe failed!\\n", __func__);
\t\treturn ret;
\t}

\tsprd_asoc_board_comm_probe();
\t/* Get the board type. */
\tof_id = of_match_node(vbc_rxpx_codec_sc27xx_of_match,
\t\t\t      pdev->dev.of_node);
\tif (!of_id) {
\t\tpr_err("Get the asoc board of device id failed!\\n");
\t\treturn -ENODEV;
\t}
\tmdata = snd_soc_card_get_drvdata(card);
\tif (mdata)
\t\tmdata->board_type = (struct sprd_asoc_data *)of_id->data;

\t/* Add your special configurations here */
\t/* Add card special kcontrols */
\tcard->controls = sprd_asoc_card_controls.ptr;
\tcard->num_controls = sprd_asoc_card_controls.size;

\tcard->dapm_widgets = sprd_asoc_card_widgets.ptr;
\tcard->num_dapm_widgets = sprd_asoc_card_widgets.size;

\tcard->late_probe = vbc_rxpx_codec_sc27xx_late_probe;

\treturn asoc_sprd_register_card(&pdev->dev, card);
}""",
        b"""static int ud710_dummy_vol = 50;
static int ud710_dummy_ctl_get(struct snd_kcontrol *kcontrol,
\t\t\t       struct snd_ctl_elem_value *ucontrol)
{
\tucontrol->value.integer.value[0] = ud710_dummy_vol;
\treturn 0;
}
static int ud710_dummy_ctl_put(struct snd_kcontrol *kcontrol,
\t\t\t       struct snd_ctl_elem_value *ucontrol)
{
\tud710_dummy_vol = ucontrol->value.integer.value[0];
\treturn 0;
}
static const struct snd_kcontrol_new ud710_dummy_controls[] = {
\tSOC_SINGLE_EXT("Master Playback Volume", SND_SOC_NOPM, 0, 100, 0,
\t\t       ud710_dummy_ctl_get, ud710_dummy_ctl_put),
};
SND_SOC_DAILINK_DEFS(ud710_dummy_link,
\tDAILINK_COMP_ARRAY(COMP_DUMMY()),
\tDAILINK_COMP_ARRAY(COMP_DUMMY()),
\tDAILINK_COMP_ARRAY(COMP_PLATFORM("snd-soc-dummy")));
static struct snd_soc_dai_link ud710_dummy_dai_links[] = {
\t{
\t\t.name = "FE_DUMMY",
\t\t.stream_name = "FE_DUMMY",
\t\t.nonatomic = 1,
\t\tSND_SOC_DAILINK_REG(ud710_dummy_link),
\t},
};
static struct snd_soc_card ud710_dummy_card = {
\t.name = "sprdphone-sc2730",
\t.owner = THIS_MODULE,
\t.dai_link = ud710_dummy_dai_links,
\t.num_links = ARRAY_SIZE(ud710_dummy_dai_links),
\t.controls = ud710_dummy_controls,
\t.num_controls = ARRAY_SIZE(ud710_dummy_controls),
};
static int ud710_register_dummy_sc2730(struct device *dev, int reason)
{
\tpr_warn("UD710v48: real sound@0 failed(%d), registering fallback sprdphone-sc2730\\n",
\t\treason);
\tud710_dummy_card.dev = dev;
\treturn devm_snd_soc_register_card(dev, &ud710_dummy_card);
}

static int vbc_rxpx_codec_sc27xx_probe(struct platform_device *pdev)
{
\tstatic int defer_cnt;
\tint ret;
\tstruct snd_soc_card *card;
\tstruct asoc_sprd_ptr_num pn_ops = ASOC_SPRD_PRT_NUM(sprd_dai_link_ops);
\tconst struct of_device_id *of_id;
\tstruct sprd_card_data *mdata;

\tasoc_sprd_card_set_ops(&pn_ops);

\tret = asoc_sprd_card_probe(pdev, &card);
\tif (ret) {
\t\tpr_err("ERR: %s, asoc_sprd_card_probe failed(%d)!\\n", __func__, ret);
\t\tif (ret == -EPROBE_DEFER && ++defer_cnt < 5)
\t\t\treturn ret;
\t\treturn ud710_register_dummy_sc2730(&pdev->dev, ret);
\t}

\tsprd_asoc_board_comm_probe();
\t/* Get the board type. */
\tof_id = of_match_node(vbc_rxpx_codec_sc27xx_of_match,
\t\t\t      pdev->dev.of_node);
\tif (!of_id) {
\t\tpr_err("Get the asoc board of device id failed!\\n");
\t\treturn ud710_register_dummy_sc2730(&pdev->dev, -ENODEV);
\t}
\tmdata = snd_soc_card_get_drvdata(card);
\tif (mdata)
\t\tmdata->board_type = (struct sprd_asoc_data *)of_id->data;

\t/* Add your special configurations here */
\t/* Add card special kcontrols */
\tcard->controls = sprd_asoc_card_controls.ptr;
\tcard->num_controls = sprd_asoc_card_controls.size;

\tcard->dapm_widgets = sprd_asoc_card_widgets.ptr;
\tcard->num_dapm_widgets = sprd_asoc_card_widgets.size;

\tcard->late_probe = vbc_rxpx_codec_sc27xx_late_probe;

\tret = asoc_sprd_register_card(&pdev->dev, card);
\tif (ret) {
\t\tif (ret == -EPROBE_DEFER && ++defer_cnt < 5)
\t\t\treturn ret;
\t\treturn ud710_register_dummy_sc2730(&pdev->dev, ret);
\t}
\treturn 0;
}""",
        "vbc-rxpx-codec-sc27xx fallback sprdphone-sc2730 card",
    )


def patch_mailbox(root: Path):
    """v48: /soc/aon/mailbox@320a0000 in 4.14 DTB uses compatible='sprd,mailbox',
    syscons=<&aon_apb_regs 0x4 0x4>, and unnamed interrupts <82 83 84>.
    5.15 unisoc-mailbox-hal.c only matched 'unisoc,mailbox', 'sprd,mailbox_clk',
    and named IRQs -> never probed at all."""
    p = root / "drivers/unisoc_platform/modem/mailbox/unisoc-mailbox-hal.c"
    replace_once(
        p,
        b"""\t/* Requeset IRQ for inbox */
\tpriv->inbox_irq = platform_get_irq_byname(pdev, "inbox");
\tif (priv->inbox_irq < 0)
\t\treturn priv->inbox_irq;

\tret = devm_request_irq(dev, priv->inbox_irq, sprd_mbox_inbox_isr,
\t\t\t\t   IRQF_NO_SUSPEND, dev_name(dev), priv);
\tif (ret) {
\t\tdev_err(dev, "failed to request inbox IRQ: %d\\n", ret);
\t\treturn ret;
\t}

\t/* Requeset IRQ for outbox */
\tpriv->outbox_irq = platform_get_irq_byname(pdev, "outbox");
\tif (priv->outbox_irq < 0)
\t\treturn priv->outbox_irq;

\tret = devm_request_irq(dev, priv->outbox_irq, sprd_mbox_outbox_isr,
\t\t\t\t   IRQF_NO_SUSPEND, dev_name(dev), priv);
\tif (ret) {
\t\tdev_err(dev, "failed to request outbox IRQ: %d\\n", ret);
\t\treturn ret;
\t}

\t/* Requeset IRQ for out-of-band outbox for no-wakeup-sensor */
\tpriv->oob_irq = platform_get_irq_byname(pdev, "oob-outbox");""",
        b"""\t/* Requeset IRQ for inbox (with 4.14 index 0 fallback) */
\tpriv->inbox_irq = platform_get_irq_byname(pdev, "inbox");
\tif (priv->inbox_irq < 0)
\t\tpriv->inbox_irq = platform_get_irq(pdev, 0);
\tif (priv->inbox_irq < 0)
\t\treturn priv->inbox_irq;

\tret = devm_request_irq(dev, priv->inbox_irq, sprd_mbox_inbox_isr,
\t\t\t\t   IRQF_NO_SUSPEND, dev_name(dev), priv);
\tif (ret) {
\t\tdev_err(dev, "failed to request inbox IRQ: %d\\n", ret);
\t\treturn ret;
\t}

\t/* Requeset IRQ for outbox (with 4.14 index 1 fallback) */
\tpriv->outbox_irq = platform_get_irq_byname(pdev, "outbox");
\tif (priv->outbox_irq < 0)
\t\tpriv->outbox_irq = platform_get_irq(pdev, 1);
\tif (priv->outbox_irq < 0)
\t\treturn priv->outbox_irq;

\tret = devm_request_irq(dev, priv->outbox_irq, sprd_mbox_outbox_isr,
\t\t\t\t   IRQF_NO_SUSPEND, dev_name(dev), priv);
\tif (ret) {
\t\tdev_err(dev, "failed to request outbox IRQ: %d\\n", ret);
\t\treturn ret;
\t}

\t/* Requeset IRQ for out-of-band outbox (with 4.14 index 2 fallback) */
\tpriv->oob_irq = platform_get_irq_byname(pdev, "oob-outbox");
\tif (priv->oob_irq < 0)
\t\tpriv->oob_irq = platform_get_irq_optional(pdev, 2);""",
        "unisoc-mailbox-hal.c IRQ index fallback",
    )
    replace_once(
        p,
        b"""\tregmap = syscon_regmap_lookup_by_phandle_args(np, "sprd,mailbox_clk", 2, out_args);
\tif (IS_ERR(regmap)) {
\t\tdev_err(dev, "failed to get mailbox clock\\n");
\t\treturn -EINVAL;
\t}""",
        b"""\tregmap = syscon_regmap_lookup_by_phandle_args(np, "sprd,mailbox_clk", 2, out_args);
\tif (IS_ERR(regmap))
\t\tregmap = syscon_regmap_lookup_by_phandle_args(np, "syscons", 2, out_args);
\tif (IS_ERR(regmap)) {
\t\tdev_err(dev, "failed to get mailbox clock\\n");
\t\treturn -EINVAL;
\t}
\tdev_info(dev, "UD710v48: mailbox probed\\n");""",
        "unisoc-mailbox-hal.c syscons clk fallback",
    )
    replace_once(
        p,
        b"""static const struct of_device_id sprd_mbox_of_match[] = {
\t{ .compatible = "unisoc,mailbox", },
\t{ },
};""",
        b"""static const struct of_device_id sprd_mbox_of_match[] = {
\t{ .compatible = "unisoc,mailbox", },
\t{ .compatible = "sprd,mailbox", },
\t{ },
};""",
        "unisoc-mailbox-hal.c sprd,mailbox compatible",
    )


def patch_goodix_confirm(root: Path):
    """v48: Uncomment `goto out;` so non-Goodix boards don't keep spawning
    gt738x 3-005d and hammering 70600000.i2c with ADDR_DVD* timeouts every 10s."""
    p = root / "drivers/input/touchscreen/goodix_ts_core.c"
    replace_once(
        p,
        b"""\tif (r) {
\t\tts_err("goodix device confirm failed");
\t//\tgoto out;
\t}""",
        b"""\tif (r) {
\t\tts_err("UD710v48: goodix device confirm failed, aborting");
\t\tgoto out;
\t}""",
        "goodix_ts_core.c abort when dev_confirm fails",
    )


def patch_musb_unblock(root: Path):
    """v48: dwc3-sprd 20f00000.usb3 never completes probe, leaving
    dwc3_sprd_probe_finish()==0 forever, which blocks musb_sprd (5fff0000,
    sys.usb.controller=musb-hdrc.0.auto) from ever probing -> no ADB."""
    p = root / "drivers/usb/musb/musb_sprd.c"
    replace_once(
        p,
        b"""static int dwc3_sprd_driver_probe_finish(struct device *dev)
{
\twhile (!dwc3_sprd_probe_finish())
\t\treturn -EPROBE_DEFER;

\tdev_info(dev, "dwc3 probe finish or donnot need loading, musb start probe\\n");
\treturn 0;
}""",
        b"""static int dwc3_sprd_driver_probe_finish(struct device *dev)
{
\tstatic int wait_cnt;

\tif (!dwc3_sprd_probe_finish()) {
\t\tif (++wait_cnt <= 5)
\t\t\treturn -EPROBE_DEFER;
\t\tdev_warn(dev, "UD710v48: dwc3 not ready, probing musb anyway\\n");
\t\treturn 0;
\t}

\tdev_info(dev, "dwc3 probe finish or donnot need loading, musb start probe\\n");
\treturn 0;
}""",
        "musb_sprd.c bounded dwc3 wait for ADB",
    )


def patch_musb_unblock(root: Path):
    """v48/v49: dwc3-sprd 20f00000.usb3 never completes probe, leaving
    dwc3_sprd_probe_finish()==0 forever, which blocks musb_sprd (5fff0000,
    sys.usb.controller=musb-hdrc.0.auto) from ever probing -> no ADB.
    v49: never defer at all; the bounded wait still lost the race because
    deferred_probe was only re-triggered a few times."""
    p = root / "drivers/usb/musb/musb_sprd.c"
    replace_once(
        p,
        b"""static int dwc3_sprd_driver_probe_finish(struct device *dev)
{
\twhile (!dwc3_sprd_probe_finish())
\t\treturn -EPROBE_DEFER;

\tdev_info(dev, "dwc3 probe finish or donnot need loading, musb start probe\\n");
\treturn 0;
}""",
        b"""static int dwc3_sprd_driver_probe_finish(struct device *dev)
{
\tif (!dwc3_sprd_probe_finish())
\t\tdev_info(dev, "UD710v49: dwc3 not ready, probing musb anyway\\n");
\telse
\t\tdev_info(dev, "dwc3 probe finish or donnot need loading, musb start probe\\n");
\treturn 0;
}""",
        "musb_sprd.c never defer on dwc3",
    )


def patch_lastkmsg(root: Path):
    """v49: THE memory-corruption bug.

    drivers/unisoc_platform/sysdump/last_kmsg.c used to kzalloc() a 128 KiB
    buffer, SetPageReserved() only its head page (1 of 32), then vmap() the
    SAME slab-owned pages with pgprot_writecombine() and use that alias for
    every kmsg_dump() write. Two aliases over live slab memory, one of them
    write-combined: the log text lands in recycled slab objects, and the
    device DTB has no sysdumpinfo-mem node (the kernel itself warns "Not
    find sysdumpinfo-mem node from dts"), so nothing protects the range:

        list_del corruption. next->prev should be ffffff8083dda1a8,
        but was 31202020205b0a30      (== "0\\n[    1")

    which killed init right after the SELinux policy burst at 26.9 s.
    Own the pages instead and keep a single, cacheable linear mapping.
    """
    p = root / "drivers/unisoc_platform/sysdump/last_kmsg.c"
    replace_once(
        p,
        b"#include <linux/kernel.h>\n",
        b"#include <linux/kernel.h>\n#include <linux/gfp.h>\n",
        "last_kmsg.c: include gfp.h",
    )
    replace_once(
        p,
        b"""\tint ret;
\tphys_addr_t lkmsg_paddr;
\tphys_addr_t page_start;
\tunsigned int page_count;
\tpgprot_t prot;
\tstruct page **pages;
\tvoid *vaddr;
\tunsigned int i;
""",
        b"""\tint ret;
\t/* UD710v49: vmap()/page-array locals dropped, see alloc below */
""",
        "last_kmsg.c: drop vmap locals",
    )
    replace_once(
        p,
        b"""\tkmsg_buf = kzalloc(KMSG_BUF_SIZE, GFP_KERNEL);
\tif (kmsg_buf == NULL)
\t\treturn -1;

\tSetPageReserved(virt_to_page(kmsg_buf));

\tret = minidump_save_extend_information("last_kmsg", __pa(kmsg_buf),
\t\t\t__pa(kmsg_buf + KMSG_BUF_SIZE));
\tif (ret)
\t\tpr_err("last_kmsg added to minidump failed\\n");
\t/* map buffer as noncached */
\tlkmsg_paddr = __pa(kmsg_buf);
\tif (!pfn_valid(lkmsg_paddr >> PAGE_SHIFT)) {
\t\tpr_err("invalid pfn, do nothing\\n");
\t\treturn -1;
\t}
\tpage_start = lkmsg_paddr - offset_in_page(lkmsg_paddr);
\tpage_count = DIV_ROUND_UP(KMSG_BUF_SIZE + offset_in_page(lkmsg_paddr), PAGE_SIZE);
\tprot = pgprot_writecombine(PAGE_KERNEL);
\tpages = kmalloc_array(page_count, sizeof(struct page *), GFP_KERNEL);
\tif (!pages) {
\t\tpr_err("%s: Failed to allocate array for %u pages\\n",
\t\t\t\t__func__, page_count);
\t\treturn -1;
\t}
\tfor (i = 0; i < page_count; i++) {
\t\tphys_addr_t addr = page_start + i * PAGE_SIZE;

\t\tpages[i] = pfn_to_page(addr >> PAGE_SHIFT);
\t}
\tvaddr = vmap(pages, page_count, VM_MAP, prot);
\tkfree(pages);
\tkmsg_buf = vaddr + offset_in_page(lkmsg_paddr);
""",
        b"""\t/*
\t * UD710v49: do NOT use kzalloc() + SetPageReserved() + vmap() here.
\t * That created a write-combined alias over pages the slab allocator
\t * still owned, so every kmsg_dump() wrote kernel-log text into recycled
\t * slab objects (seen as list_del corruption of an inode list, poison
\t * "0\\n[    1") and hung init after the SELinux policy load.
\t * Allocate our own pages and use the linear mapping only.
\t */
\tkmsg_buf = (char *)__get_free_pages(GFP_KERNEL | __GFP_ZERO,
\t\t\t\t\t    get_order(KMSG_BUF_SIZE));
\tif (kmsg_buf == NULL) {
\t\tpr_err("last_kmsg: no memory for %d bytes\\n", KMSG_BUF_SIZE);
\t\treturn -1;
\t}
\tpr_info("UD710v49: last_kmsg owns %d KiB, no WC alias\\n",
\t\tKMSG_BUF_SIZE / 1024);

\tret = minidump_save_extend_information("last_kmsg", __pa(kmsg_buf),
\t\t\t__pa(kmsg_buf + KMSG_BUF_SIZE));
\tif (ret)
\t\tpr_err("last_kmsg added to minidump failed\\n");
""",
        "last_kmsg.c: own pages, no WC alias",
    )
    replace_once(
        p,
        b"""\tif (kmsg_buf != NULL) {
\t\tClearPageReserved(virt_to_page(kmsg_buf));
\t\tkfree(kmsg_buf);
\t}
""",
        b"""\tif (kmsg_buf != NULL) {
\t\tfree_pages((unsigned long)kmsg_buf, get_order(KMSG_BUF_SIZE));
\t\tkmsg_buf = NULL;
\t}
""",
        "last_kmsg.c: free own pages",
    )


def patch_sysdump_unowned(root: Path):
    """v50: stop UNISOC sysdump from writing into memory it does not own.

    (a) THE 0x85500000 BUG.  `get_sprd_sysdump_info_paddr()` falls back to
        SPRD_SYSDUMP_MAGIC when the DTB has no "sysdumpinfo-mem" node, and
        that macro is literally documented as "the ramdisk addr":

            #define SPRD_SYSDUMP_MAGIC  0x85500000

        `sysdump_info_init()` then does phys_to_virt(0x85500000) and writes
        a whole struct sysdump_info there.  On this board 0x85500000 sits
        inside the ramdisk area the kernel has already unpacked and handed
        back to the buddy allocator, i.e. we scribble on live slab.  With no
        reserved node the only sane answer is "sysdump unavailable".

    (b) Five places mark the FIRST page of a kzalloc'd (slab) buffer as
        reserved via SetPageReserved(virt_to_page(...)).  Reserving a slab
        page corrupts the page allocator's view of that page; the buffers
        are ylog_buffer, sprd_minidump_info, sprd_minidump_regs, hang_info
        and nh_log_buf.  Drop the flag, keep the buffers.

    (c) sprd_wdh.c's printk ring wraps with the wrong length: on wrap it
        copies `log_buf_pos` bytes to the head instead of
        `size - (SPRD_PRINT_BUF_LEN - log_buf_pos)`, so any printk that
        straddles the end of the 32 KiB ring writes past the buffer with
        kernel-log text.  It is only built as a module here, but the bug is
        real and would bite the moment anything loads it.
    """
    base = root / "drivers/unisoc_platform/sysdump"
    p = base / "unisoc_sysdump.c"

    # (a) refuse the ramdisk-address fallback
    replace_once(
        p,
        b"""\tif (!node) {
\t\tpr_err("Not find %s node from dts, use RAMDISK addr when panic\\n",
\t\t\t\tSPRD_SYSDUMP_RESERVED);
\t\tsysdump_re_paddr = SPRD_SYSDUMP_MAGIC;
\t\tsysdump_reflag = 0;
\t} else {""",
        b"""\tif (!node) {
\t\t/*
\t\t * UD710v50: the old fallback wrote a struct sysdump_info into
\t\t * SPRD_SYSDUMP_MAGIC (0x85500000) == the ramdisk address, which the
\t\t * kernel has already freed back to the page allocator -> we were
\t\t * corrupting live slab.  No reserved node means no sysdump.
\t\t */
\t\tpr_err("Not find %s node from dts, sysdump disabled (UD710v50)\\n",
\t\t\t\tSPRD_SYSDUMP_RESERVED);
\t\treturn 0;
\t} else {""",
        "sysdump: no RAMDISK-addr fallback (0x85500000 is freed ramdisk)",
    )

    # (a2) /dev/ylog remaps a kzalloc'd buffer with a USER-controlled length:
    #      asking for more than YLOG_BUF_SIZE exposes the unrelated physical
    #      pages right behind it and lets userland write log text into them.
    replace_once(
        p,
        b"""\tylog_buffer_paddr = virt_to_phys(ylog_buffer);
\tif (remap_pfn_range(vma,
\t\t\tvma->vm_start,
\t\t\tylog_buffer_paddr >> PAGE_SHIFT, /*\tget pfn */
\t\t\tvma->vm_end - vma->vm_start,
\t\t\tvma->vm_page_prot))
\t\treturn -1;""",
        b"""\t/*
\t * UD710v50: the length comes straight from the user's mmap() call, but
\t * the buffer is only YLOG_BUF_SIZE long - a larger request mapped (and
\t * allowed writes to) whatever physical pages happen to follow it.
\t */
\tif ((vma->vm_end - vma->vm_start) > YLOG_BUF_SIZE)
\t\treturn -EINVAL;

\tylog_buffer_paddr = virt_to_phys(ylog_buffer);
\tif (remap_pfn_range(vma,
\t\t\tvma->vm_start,
\t\t\tylog_buffer_paddr >> PAGE_SHIFT, /*\tget pfn */
\t\t\tvma->vm_end - vma->vm_start,
\t\t\tvma->vm_page_prot))
\t\treturn -1;""",
        "sysdump: clamp /dev/ylog mmap length",
    )

    # (b) never SetPageReserved() a kzalloc'd page
    replace_once(
        p,
        b"\tSetPageReserved(virt_to_page(ylog_buffer));\n",
        b"\t/* UD710v50: ylog slab page, do not fake PG_reserved */\n",
        "sysdump: ylog_buffer not reserved",
    )
    replace_once(
        p,
        b"\tSetPageReserved(virt_to_page(sprd_minidump_info));\n",
        b"\t/* UD710v50: minidump info slab page, do not fake PG_reserved */\n",
        "sysdump: minidump_info not reserved",
    )
    replace_once(
        p,
        b"\tSetPageReserved(virt_to_page(sprd_minidump_regs));\n",
        b"\t/* UD710v50: minidump regs slab page, do not fake PG_reserved */\n",
        "sysdump: minidump_regs not reserved",
    )
    replace_once(
        base / "hang_monitor.c",
        b"\t\tSetPageReserved(virt_to_page(hang_info));\n",
        b"\t\t/* UD710v50: hang info slab page, do not fake PG_reserved */\n",
        "hang_monitor: hang_info not reserved",
    )
    replace_once(
        base / "hang_monitor.c",
        b"\t\tSetPageReserved(virt_to_page(nh_log_buf));\n",
        b"\t\t/* UD710v50: hang log slab page, do not fake PG_reserved */\n",
        "hang_monitor: nh_log_buf not reserved",
    )

    # (c) fix the printk ring wrap
    replace_once(
        root / "drivers/unisoc_platform/hang_debug/sprd_wdh.c",
        b"""\tif (sprd_log_buf[cpu]) {
\t\tlog_buf = sprd_log_buf[cpu];
\t\tlog_buf_pos = sprd_log_buf_pos[cpu];

\t\tif (log_buf_pos + size <= SPRD_PRINT_BUF_LEN) {
\t\t\tmemcpy(log_buf + log_buf_pos, source, size);
\t\t\tsprd_log_buf_pos[cpu] = log_buf_pos + size;
\t\t} else {
\t\t\tmemcpy(log_buf + log_buf_pos, source, (SPRD_PRINT_BUF_LEN - log_buf_pos));
\t\t\tsprd_log_buf_pos[cpu] = log_buf_pos + size - SPRD_PRINT_BUF_LEN;
\t\t\tmemcpy(log_buf, source, log_buf_pos);
\t\t}
\t}""",
        b"""\tif (!sprd_log_buf[cpu] || size <= 0)
\t\treturn;

\tlog_buf = sprd_log_buf[cpu];
\tlog_buf_pos = sprd_log_buf_pos[cpu];
\tif (log_buf_pos < 0 || log_buf_pos >= SPRD_PRINT_BUF_LEN)
\t\tlog_buf_pos = 0;

\t/* UD710v50: one record bigger than the ring - keep only its tail */
\tif (size >= SPRD_PRINT_BUF_LEN) {
\t\tsource += size - SPRD_PRINT_BUF_LEN;
\t\tsize = SPRD_PRINT_BUF_LEN;
\t\tlog_buf_pos = 0;
\t}

\tif (log_buf_pos + size <= SPRD_PRINT_BUF_LEN) {
\t\tmemcpy(log_buf + log_buf_pos, source, size);
\t\tsprd_log_buf_pos[cpu] = log_buf_pos + size;
\t\tif (sprd_log_buf_pos[cpu] == SPRD_PRINT_BUF_LEN)
\t\t\tsprd_log_buf_pos[cpu] = 0;
\t} else {
\t\tint room = SPRD_PRINT_BUF_LEN - log_buf_pos;

\t\t/*
\t\t * UD710v50: the old code copied log_buf_pos bytes to the head
\t\t * instead of the remaining (size - room), so every printk that
\t\t * straddled the end of the ring wrote kernel-log text PAST the
\t\t * buffer, straight into whatever slab object followed it.
\t\t */
\t\tmemcpy(log_buf + log_buf_pos, source, room);
\t\tmemcpy(log_buf, source + room, size - room);
\t\tsprd_log_buf_pos[cpu] = size - room;
\t}""",
        "sprd_wdh: printk ring wrap length",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    patch_iommu(root)
    patch_drm_order(root)
    patch_typec(root)
    patch_sipc(root)
    patch_sipa_sys(root)
    patch_sipx(root)
    patch_audcp_defer(root)
    patch_asoc_card(root)
    patch_fe_dai_order(root)
    patch_asoc_dummy_fallback(root)
    patch_mailbox(root)
    patch_goodix_confirm(root)
    patch_musb_unblock(root)
    patch_lastkmsg(root)
    patch_sysdump_unowned(root)
    patch_custom_ipi(root)


if __name__ == "__main__":
    main()
