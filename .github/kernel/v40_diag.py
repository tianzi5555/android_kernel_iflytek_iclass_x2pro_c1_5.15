#!/usr/bin/env python3
"""v40 诊断补丁集（只在 kfence 诊断档启用）。

## 这一版最重要的事：修掉 v39 自己造成的回归

v39 让 `get_sprd_sysdump_info_paddr()` 在 DT 缺 `sysdumpinfo-mem` 时返回 0，
并让 `sysdump_early_init()` 提前 return。后果是一条完整的死亡链：

    sprd_sysdump_info 保持 NULL
      -> minidump_info_init() 被跳过
      -> unisoc_sysdump.c:431  minidump_save_extend_information() 打印
         "sprd_sysdump_info is NULL!" 并返回 -1
      -> sprd_pmic_probe() 拿到 -1, 走错误路径: kfree(devm 指针) + 缺 return
      -> sc2730 PMIC probe 失败 -> 没有 regulator -> vmmem supply 缺失
      -> eMMC (mmc0 @ 71400000) 起不来
      -> 没有 /dev/mmcblk0p39 -> magiskinit 挂不上 rootfs
      -> 卡在 "Legacy SAR Init", 功耗锁 0.52A

日志铁证：`日志七`(v37) `mmc0: SDHCI controller on 71400000.sdio` 有、
`mmcblk0` 405 次、`EXT4-fs` 26 次；`日志十`(v39) 三者分别是 0 / 1 / 0。

所以 v40 把 sysdump 的**初始化全部恢复成原样**（保留 0x85500000 兜底，让
sprd_sysdump_info 非 NULL、minidump 正常工作），**只在 panic 真正要写那块内存时**
用 `sysdump_reflag` 挡住。reflag == 0 恰好等价于"DT 里没有该节点、地址是兜底值"。

## 另外四处

- `sprd-pmic-spi.c`：错误路径删掉对 devm 指针的 kfree、补 return（真 bug）
- `spi-sprd-adi.c`：devm 注册成功后的错误路径不能再 spi_controller_put（真 bug，
  就是 `日志十一` 里 device_del 读 SLUB 毒值 0x6b 的来源）
- `sprd_wdh.c`：vsprintf -> vsnprintf，并自己夹紧返回值
- `arch/arm64/mm/fault.c`：内核缺页时打印页表页归属（UDPTE:）
"""
import io
import os

ROOT = 'linux'


def patch(rel, pairs, must):
    path = os.path.join(ROOT, rel)
    if not os.path.isfile(path):
        raise SystemExit('!! %s not found (wrong cwd?)' % path)
    src = io.open(path, encoding='utf-8', errors='surrogateescape').read()
    for old, new in pairs:
        if old not in src:
            raise SystemExit('!! anchor missing in %s:\n%s' % (rel, old[:240]))
        if src.count(old) != 1:
            raise SystemExit('!! ambiguous anchor (%d) in %s:\n%s'
                             % (src.count(old), rel, old[:200]))
        src = src.replace(old, new, 1)
    io.open(path, 'w', encoding='utf-8',
            errors='surrogateescape', newline='\n').write(src)
    out = io.open(path, encoding='utf-8', errors='surrogateescape').read()
    for m in must:
        if m not in out:
            raise SystemExit('!! verification failed in %s: %r' % (rel, m))
    print('patched %s' % rel)


# ------------------------------------------------ 1. sysdump: 只挡写, 不动初始化
SYSDUMP_OLD = '''\tif (!sprd_sysdump_info_paddr)
\t\treturn;
\tmemcpy(sprd_sysdump_info->magic, SYSDUMP_MAGIC,
'''

SYSDUMP_NEW = '''\tif (!sprd_sysdump_info_paddr)
\t\treturn;
\t/*
\t * UD710v40:sysdump
\t *
\t * sysdump_reflag == 0 means the DTB had no "sysdumpinfo-mem" node, so
\t * sprd_sysdump_info_paddr is the *ramdisk* address (SPRD_SYSDUMP_MAGIC
\t * = 0x85500000).  The ramdisk is long gone and that physical range is
\t * ordinary kernel RAM, so writing the header there corrupts whatever
\t * the page allocator put at 0x85500000.
\t *
\t * Skip only the write.  Do NOT skip sysdump/minidump initialisation:
\t * sprd_pmic_probe() and spi-sprd-adi.c call
\t * minidump_save_extend_information(), which returns -1 while
\t * sprd_sysdump_info is NULL, and both callers then take broken error
\t * paths (invalid kfree / extra spi_controller_put).  That is exactly
\t * how v39 lost the PMIC, the eMMC and the whole userspace.
\t */
\tif (!sysdump_reflag)
\t\treturn;
\tmemcpy(sprd_sysdump_info->magic, SYSDUMP_MAGIC,
'''

patch('drivers/unisoc_platform/sysdump/unisoc_sysdump.c',
      [(SYSDUMP_OLD, SYSDUMP_NEW)],
      ['UD710v40:sysdump', 'if (!sysdump_reflag)'])

# ------------------------------------------------ 2. sprd-pmic-spi: 错误路径
PMIC_OLD = '''\t\tif (!sprd_pmicint_buf)
\t\t\tret = -ENOMEM;

\t\tsprd_pmicint_seq_buf = devm_kzalloc(&spi->dev, sizeof(*sprd_pmicint_seq_buf),
\t\t\t\tGFP_KERNEL);
\t\tif (!sprd_pmicint_seq_buf)
\t\t\tret = -ENOMEM;

\t\tret = minidump_save_extend_information("sprd-pmic-spi",
\t\t\t\t__pa((unsigned long)(sprd_pmicint_buf)),
\t\t\t\t__pa((unsigned long)(sprd_pmicint_buf) +
\t\t\t\t\tSPRD_PRINT_BUF_LEN));

\t\tif (ret) {
\t\t\tdev_err(&spi->dev, "alloc sprd-pmic-spi fail\\n");
\t\t\tkfree(sprd_pmicint_seq_buf);
\t\t}

\t\tseq_buf_init(sprd_pmicint_seq_buf, sprd_pmicint_buf, SPRD_PRINT_BUF_LEN);
'''

PMIC_NEW = '''\t\t/*
\t\t * UD710v40:pmic
\t\t *
\t\t * Both buffers come from devm_kzalloc(), so devres owns them.  The
\t\t * original code did kfree() on a devm pointer (SLUB: "Invalid object
\t\t * pointer", the returned address is the object base plus the devres
\t\t * node), carried on into seq_buf_init() with that freed pointer, and
\t\t * never returned on the error path either -- so the probe could still
\t\t * report success while leaving a dangling static pointer behind.
\t\t */
\t\tif (!sprd_pmicint_buf)
\t\t\treturn -ENOMEM;

\t\tsprd_pmicint_seq_buf = devm_kzalloc(&spi->dev, sizeof(*sprd_pmicint_seq_buf),
\t\t\t\tGFP_KERNEL);
\t\tif (!sprd_pmicint_seq_buf)
\t\t\treturn -ENOMEM;

\t\tret = minidump_save_extend_information("sprd-pmic-spi",
\t\t\t\t__pa((unsigned long)(sprd_pmicint_buf)),
\t\t\t\t__pa((unsigned long)(sprd_pmicint_buf) +
\t\t\t\t\tSPRD_PRINT_BUF_LEN));

\t\tif (ret) {
\t\t\tdev_err(&spi->dev, "alloc sprd-pmic-spi fail\\n");
\t\t\treturn ret;
\t\t}

\t\tseq_buf_init(sprd_pmicint_seq_buf, sprd_pmicint_buf, SPRD_PRINT_BUF_LEN);
'''

patch('drivers/mfd/sprd-pmic-spi.c',
      [(PMIC_OLD, PMIC_NEW)],
      ['UD710v40:pmic', 'return -ENOMEM;'])

# ------------------------------------------------ 3. spi-sprd-adi: 双重 put
ADI_1_OLD = '''\tsprd_adi_buf = kzalloc(SPRD_PRINT_BUF_LEN, GFP_KERNEL);
\tif (!sprd_adi_buf) {
\t\tret = -ENOMEM;
\t\tgoto put_ctlr;
\t}
'''
ADI_1_NEW = '''\tsprd_adi_buf = kzalloc(SPRD_PRINT_BUF_LEN, GFP_KERNEL);
\tif (!sprd_adi_buf) {
\t\tret = -ENOMEM;
\t\tgoto free_adi_buf;
\t}
'''

ADI_2_OLD = '''\tret = register_restart_handler(&sadi->restart_handler);
\tif (ret) {
\t\tdev_err(&pdev->dev, "can not register restart handler\\n");
\t\tgoto put_ctlr;
\t}
'''
ADI_2_NEW = '''\tret = register_restart_handler(&sadi->restart_handler);
\tif (ret) {
\t\tdev_err(&pdev->dev, "can not register restart handler\\n");
\t\tgoto free_seq_buf;
\t}
'''

ADI_3_OLD = '''free_seq_buf:
\tkfree(sprd_adi_seq_buf);
free_adi_buf:
\tkfree(sprd_adi_buf);
put_ctlr:
\tspi_controller_put(ctlr);
\treturn ret;
}
'''

ADI_3_NEW = '''free_seq_buf:
\tkfree(sprd_adi_seq_buf);
free_adi_buf:
\tkfree(sprd_adi_buf);
\t/*
\t * UD710v40:adi
\t *
\t * Reached only after devm_spi_register_controller() succeeded, so
\t * devres owns ctlr and will unregister + free it.  The original code
\t * fell through to put_ctlr here, dropped the last reference and freed
\t * the controller, and then devres touched freed memory -- that is the
\t * "device_del reads 0x6b6b6b6b" panic.
\t */
\treturn ret;

put_ctlr:
\t/* Only for failures before devm_spi_register_controller() took it. */
\tspi_controller_put(ctlr);
\treturn ret;
}
'''

patch('drivers/spi/spi-sprd-adi.c',
      [(ADI_1_OLD, ADI_1_NEW), (ADI_2_OLD, ADI_2_NEW), (ADI_3_OLD, ADI_3_NEW)],
      ['UD710v40:adi', 'put_ctlr:'])

# ------------------------------------------------ 4. sprd_wdh: 有界 vsnprintf
WDH_OLD = '\tsize += vsprintf(wdh_tmp_buf + size, fmt, args);'

WDH_NEW = '''\t/*
\t * UD710v40:wdh
\t *
\t * wdh_tmp_buf is a 256-byte static buffer and vsprintf has no bound.
\t * vsnprintf is not a drop-in replacement: it returns the length it
\t * *would* have produced, so `size += vsnprintf(...)` can exceed the
\t * buffer and sprd_write_print_buf() would then memcpy() that many bytes
\t * out of it.  Clamp the return value ourselves.
\t */
\t{
\t\tint avail = (int)sizeof(wdh_tmp_buf) - size;
\t\tint n;

\t\tif (avail < 1)
\t\t\tavail = 1;
\t\tn = vsnprintf(wdh_tmp_buf + size, avail, fmt, args);
\t\tif (n > 0) {
\t\t\tif (n > avail - 1)
\t\t\t\tn = avail - 1;
\t\t\tsize += n;
\t\t}
\t}'''

patch('drivers/unisoc_platform/hang_debug/sprd_wdh.c',
      [(WDH_OLD, WDH_NEW)],
      ['UD710v40:wdh', 'vsnprintf(wdh_tmp_buf + size'])

# ------------------------------------------------ 5. arm64 页表页归属取证
FAULT_INC_OLD = '#include <linux/mm.h>\n'
FAULT_INC_NEW = '#include <linux/mm.h>\n#include <linux/fs.h>\n'

FAULT_FN_ANCHOR = 'static void die_kernel_fault(const char *msg, unsigned long addr,'

FAULT_FN = r'''/*
 * UD710v40:ptediag
 *
 * A kernel data abort once logged pte=63626b203a353920, i.e. ASCII text in
 * page-table entries.  The only useful question then is who owns the pte page
 * now:
 *   slab          -> the pfn had been handed to slab after being a pgtable
 *   mapping != 0  -> the pfn is page cache (a file page), i.e. recycled
 *   neither       -> plain page: a wild write into a live page table
 */
static void ud710_pte_page_diag(unsigned long addr)
{
	pgd_t *pgd;
	p4d_t *p4d;
	pud_t *pud;
	pmd_t *pmd;
	struct page *pg;
	struct address_space *mapping;

	if (addr < PAGE_OFFSET)
		return;
	addr &= PAGE_MASK;

	pgd = pgd_offset(&init_mm, addr);
	if (pgd_none(*pgd))
		return;
	p4d = p4d_offset(pgd, addr);
	if (p4d_none(*p4d))
		return;
	pud = pud_offset(p4d, addr);
	if (pud_none(*pud))
		return;
	pmd = pmd_offset(pud, addr);
	if (pmd_none(*pmd)) {
		pr_alert("UDPTE: %016lx has no pmd\n", addr);
		return;
	}
	if (pmd_leaf(*pmd)) {
		pr_alert("UDPTE: %016lx is a block mapping (pmd=%016llx), no pte page\n",
			 addr, (unsigned long long)pmd_val(*pmd));
		return;
	}
	pg = pmd_page(*pmd);
	mapping = page_mapping(pg);
	pr_alert("UDPTE: addr=%016lx pte=%016llx ptepage=%px pfn=%lx flags=%lx count=%d slab=%d anon=%d mapping=%px",
		 addr, (unsigned long long)pmd_val(*pmd), page_address(pg),
		 page_to_pfn(pg), (unsigned long)pg->flags, page_count(pg),
		 PageSlab(pg), PageAnon(pg), mapping);
	if (mapping && mapping->host)
		pr_cont(" ino=%lu", mapping->host->i_ino);
	pr_cont("\n");
}

'''

FAULT_CALL_OLD = '''\tmem_abort_decode(esr);

\tshow_pte(addr);
\tdie("Oops", regs, esr);'''

FAULT_CALL_NEW = '''\tmem_abort_decode(esr);

\tud710_pte_page_diag(addr);
\tshow_pte(addr);
\tdie("Oops", regs, esr);'''

patch('arch/arm64/mm/fault.c',
      [(FAULT_INC_OLD, FAULT_INC_NEW),
       (FAULT_FN_ANCHOR, FAULT_FN + FAULT_FN_ANCHOR),
       (FAULT_CALL_OLD, FAULT_CALL_NEW)],
      ['ud710_pte_page_diag(addr);', 'UDPTE: addr=', '#include <linux/fs.h>'])

print('v40 diagnostic patch set applied')


# ------------------------------------------------ 6. 保留 U-Boot 日志区（根因修复）
# 实机抓到的决定性证据：slub_debug 报 `filp: Left Redzone overwritten`，而写进
# `struct file` 红区的内容是 U-Boot 的 bootloader 日志文本：
#     oot smc...p[0]:0x33 p1:0x9f8eb00 0 p2:0x80
#     [ 1.477226] c0 from
#     [ 2.361714] c0 have got sip smc all from uboot###
#     unlock status is matched, return unlock
# 之前还有页表页被写成 pte=63626b203a353920 (" 95: kbc")、ext4_system_zone 被写成
# "00 00 00 00"。这些从来不出现在 dmesg 里 —— 因为它们根本不是内核日志。
#
# U-Boot 自己的内嵌 FDT（uboot.img 偏移 0x906f8 处那个 2057 字节的 blob）里有节点
#     logbuffer@92400000 { reg = <0x0 0x92400000 0x0 0x50000>; }
# 也就是 U-Boot 把启动日志写在物理 0x92400000，长 0x50000（320 KB）。
# 而内核 DTB 的 reserved-memory 里**没有**这个节点，那段又正好落在
# sipc(0x89600000..0x8C600000) 与 vdsp(0x93e00000..0x94000000) 之间的空隙里，
# 于是页分配器把它当普通 RAM 发出去 —— 页里残留的 U-Boot 文本就成了"幽灵文本"。
#
# 修法：在 setup_arch() 里、setup_machine_fdt() 之后立刻 memblock_reserve。
# 必须在此之前调用，否则 memblock 已经 free_all 给伙伴系统，保留了也没用。
# 多保留到 1 MB 是给 U-Boot 可能的越界写留余量（4 GB 里 1 MB 无所谓）。
SETUP_OLD = '''\tsetup_machine_fdt(__fdt_pointer);
'''

SETUP_NEW = '''\tsetup_machine_fdt(__fdt_pointer);

\t/*
\t * UD710v41/v42:ubootlog
\t *
\t * U-Boot keeps its boot log in a fixed physical buffer described only
\t * by its *own* embedded FDT (uboot.img @0x906f8 and @0xa8018):
\t *     alterbuffer1@92000000 { reg = <0x0 0x92000000 0x0 0x200000>; };
\t *     alterbuffer2@92200000 { reg = <0x0 0x92200000 0x0 0x200000>; };
\t *     logbuffer@92400000   { reg = <0x0 0x92400000 0x0 0x50000>;  };
\t * so U-Boot really owns 0x92000000..0x92450000.
\t * The kernel DTB has no node for any of them, and the whole range falls
\t * into the gap between the sipc (ends 0x8c600000) and vdsp (starts
\t * 0x93e00000) reserved regions, so the page allocator hands those pages
\t * out as ordinary RAM.  Their leftover U-Boot log text then shows up as
\t * "corruption": slub_debug reports redzone overwrites inside struct
\t * file, page-table entries decode as ASCII (" 95: kbc"), and ext4
\t * system-zone nodes read back as "00 00 00".
\t *
\t * Reserve the whole 20 MiB window 0x92000000..0x93400000 (still well
\t * below vdsp at 0x93e00000) so neither the alter buffers nor a U-Boot
\t * overrun can ever be handed out.  20 MiB out of 4 GiB is nothing.
\t */
\tmemblock_reserve(0x92000000UL, 0x1400000UL);
\tpr_info("UD710v42: reserved uboot window 0x92000000+0x1400000\\n");
'''

patch('arch/arm64/kernel/setup.c',
      [(SETUP_OLD, SETUP_NEW)],
      ['UD710v42: reserved uboot window',
       'memblock_reserve(0x92000000UL, 0x1400000UL);'])

print('v42 uboot-window reservation applied')

