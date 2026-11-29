#!/usr/bin/env python3
"""v49: 压掉"已确认完好、后面不会再动"的子系统的刷屏日志。

背景：日志量本身是 UD710 内存踩踏的放大器 —— last_kmsg 那块 128 KiB
kzalloc 缓冲没有对应的保留内存节点，日志一多就把 slab 里的 list_head
写成内核日志文本（`list_del corruption ... was 31202020205b0a30`
== "0\\n[    1"），init 随即在 SELinux 策略加载后死锁。

这里只动日志级别/early-return，不改任何功能路径：
  * eMMC 每 10 秒一次的 |__c2e/|__d2e/|__blocks/|__speed 统计（纯噪音）
  * ION carveout/system heap 每次分配的堆打印（每帧都刷）
  * sprd-gsp 每次 io 的 io_cnt 打印（每帧都刷）

闪存/eMMC 的**功能**代码一行都没碰（只让 debug 打印直接返回），
force_clk_init.py 里那套时钟强探测也完全没用动。
"""
import sys
from pathlib import Path


def replace_once(path: Path, old: bytes, new: bytes, label: str) -> bool:
    if not path.is_file():
        print(f"[MISS] {label} ({path})")
        return False
    src = path.read_bytes()
    if new in src:
        print(f"[SKIP] {label} already applied")
        return True
    if src.count(old) != 1:
        print(f"[WARN] {label}: pattern count = {src.count(old)}")
        return False
    path.write_bytes(src.replace(old, new, 1))
    print(f"[OK] {label}")
    return True


def quiet_emmc_stats(root: Path):
    """sdhci-sprd-debug.c mmc_debug_print(): 每 10s 打一次 eMMC 统计。

    只删掉四行打印(rq_log x3 + |__speed), 计算、计数器清零、慢速 io 的
    cqe_timeout 检查全部原样保留, 所以对闪存功能零影响。
    """
    p = root / "drivers/mmc/host/sdhci-sprd-debug.c"
    replace_once(
        p,
        b"""\tu64 read_speed = 0;
\tu64 write_speed = 0;
\tu64 wspeed_temp = 0, rspeed_temp = 0;
\tu64 wspeed_mod = 0, rspeed_mod = 0;
""",
        b"""\tu64 read_speed = 0;
\tu64 write_speed = 0;
\t/* UD710v49: wspeed/rspeed temps removed together with the periodic dump */
""",
        "sdhci-sprd-debug.c: drop unused speed-print locals",
    )
    replace_once(
        p,
        b"""\t\t/* print debug messages of mmc io */
\t\trq_log(info->cmd_2_end, "|__c2e%9s", info->name);
\t\trq_log(info->data_2_end, "|__d2e%9s", info->name);
\t\trq_log(info->block_len, "|__blocks%6s", info->name);
\t\trspeed_temp = read_speed;
\t\twspeed_temp = write_speed;
\t\trspeed_mod = do_div(rspeed_temp, 100);
\t\twspeed_mod = do_div(wspeed_temp, 100);
\t\tpr_err("|__speed%7s: r= %lld.%lldM/s, w= %lld.%lldM/s, r_blk= %lld, w_blk= %lld\\n",
\t\t\tinfo->name, rspeed_temp, rspeed_mod, wspeed_temp, wspeed_mod,
\t\t\tinfo->read_total_blocks, info->write_total_blocks);
""",
        b"""\t\t/* UD710v49: the periodic |__c2e / |__d2e / |__blocks / |__speed
\t\t * dump (~30 lines every 10 s) is pure console noise and was one of
\t\t * the biggest contributors to the log flood. Accounting, memset and
\t\t * the slow-io check below are kept exactly as before.
\t\t */
""",
        "sdhci-sprd-debug.c: silence eMMC 10s stats",
    )


def quiet_ion_alloc(root: Path):
    """sprd_ion.c: 每次 carveout 分配/释放都 pr_info 一行。"""
    p = root / "drivers/staging/android/ion/sprd/sprd_ion.c"
    if not p.is_file():
        print("[MISS] sprd_ion.c")
        return
    src = p.read_bytes()
    pats = (
        b'\tpr_info("%s: heap id: %u, paddr: 0x%llx, size: %lu\\n",',
        b'\tpr_info("%s: heap id: %u, paddr: 0x%llx, size: %zu\\n",',
    )
    if not any(src.count(x) for x in pats):
        print("[SKIP] sprd_ion.c already applied")
        return
    n = 0
    for old in pats:
        if src.count(old) == 1:
            src = src.replace(old, old.replace(b"pr_info", b"pr_debug", 1), 1)
            n += 1
    if n:
        p.write_bytes(src)
        print(f"[OK] sprd_ion.c: {n} alloc prints -> pr_debug")
    else:
        print("[WARN] sprd_ion.c: no alloc print matched uniquely")


def quiet_gsp(root: Path):
    """gsp_dev.c: 每次 io 都打的 io_cnt。GSP_DEV_DBG 这个宏在本树里不存在,
    所以直接降到 dev_dbg(默认不会输出)。"""
    p = root / "drivers/unisoc_platform/sprd_disp/gsp/gsp_dev.c"
    replace_once(
        p,
        b'GSP_DEV_INFO(dev, "io_cnt:%d, core_cnt:%d ,size:%zu, cap->size:%d",',
        b'dev_dbg(dev, "UD710v49 io_cnt:%d, core_cnt:%d ,size:%zu, cap->size:%d",',
        "gsp_dev.c: io_cnt info -> dev_dbg",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    quiet_emmc_stats(root)
    quiet_ion_alloc(root)
    quiet_gsp(root)
    print("v49 quiet-logs done")


if __name__ == "__main__":
    main()
