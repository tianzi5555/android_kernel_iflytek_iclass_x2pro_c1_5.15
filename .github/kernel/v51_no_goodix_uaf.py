#!/usr/bin/env python3
"""v51: 撤掉 v48 在 goodix 触摸屏里新引入的"释放活对象"路径。

v48 的 patch_goodix_confirm 把注释掉的 `goto out;` 打开了, 于是
dev_confirm() 失败(这块板子本来就不是 Goodix)就跳到 out: 标签,
执行

        if (core_data)
                kfree(core_data);

但此时
  * platform_set_drvdata(pdev, core_data)          (原文件 :2006)
  * goodix_modules.core_data = core_data;          (原文件 :2003)
都还指向这块内存, 而且 out: 之后紧接着的

        complete_all(&goodix_modules.core_comp);

会唤醒 goodix ext-module 注册线程, 该线程拿着 core_data 继续用。
于是 kfree 之后这块 slab 可以立刻被任何同尺寸分配复用(开机阶段就是
printk 的 syslog 读缓冲, 内容形如 "[    1.234567] ..."), 而复用期间
仍挂在某个 list 上的节点指针就被写成了内核日志文本 —— 串口上看到的

  list_del corruption. next->prev should be ... but was 31202020205b0a30
  (= "0\\n[    1")

正是这个形态。v47 里这一行的 kfree 不可达, 所以 v47 干净。

本补丁做两件事, 都不改变触摸屏行为(这块板子上 Goodix 从来 confirm 不
成功):
  1. 恢复 v47 的行为: confirm 失败不 goto out, 继续往下探测;
  2. 顺手把 out: 的释放路径改安全: 先清 platform_set_drvdata() 和
     goodix_modules.core_data, 再 kfree。

注意: 只动 drivers/input/touchscreen/goodix_ts_core.c 这一个文件,
不碰闪存/时钟/音频。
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


def revert_goodix_abort(root: Path):
    """把 v48 打开的 `goto out;` 再关掉, 恢复 v47 的"继续探测"语义。"""
    p = root / "drivers/input/touchscreen/goodix_ts_core.c"
    replace_once(
        p,
        b"""\tif (r) {
\t\tts_err("UD710v48: goodix device confirm failed, aborting");
\t\tgoto out;
\t}""",
        b"""\tif (r) {
\t\tts_err("UD710v51: goodix device confirm failed, keep probing (no kfree UAF)");
\t}""",
        "goodix_ts_core.c: revert v48 abort-on-confirm-fail",
    )


def harden_free_path(root: Path):
    """out: 里 kfree(core_data) 之前先摘掉两处悬空引用。"""
    p = root / "drivers/input/touchscreen/goodix_ts_core.c"
    replace_once(
        p,
        b"""out:
\tif (r) {
\t\tif (core_data)
\t\t\tkfree(core_data);
\t\tcore_data = NULL;
\t\tcore_module_prob_sate = CORE_MODULE_PROB_FAILED;
\t}""",
        b"""out:
\tif (r) {
\t\tif (core_data) {
\t\t\t/* UD710v51: v48 freed core_data while platform_set_drvdata()
\t\t\t * and goodix_modules.core_data still pointed at it; the
\t\t\t * ext-module thread woken by complete_all() below then used
\t\t\t * freed memory, and the slot was reused by a printk syslog
\t\t\t * buffer -> list_del corruption with ASCII log text in it.
\t\t\t * Drop both references before freeing.
\t\t\t */
\t\t\tplatform_set_drvdata(pdev, NULL);
\t\t\tgoodix_modules.core_data = NULL;
\t\t\tkfree(core_data);
\t\t}
\t\tcore_data = NULL;
\t\tcore_module_prob_sate = CORE_MODULE_PROB_FAILED;
\t}""",
        "goodix_ts_core.c: clear drvdata + global before kfree",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    revert_goodix_abort(root)
    harden_free_path(root)
    print("v51 no-goodix-uaf done")


if __name__ == "__main__":
    main()
