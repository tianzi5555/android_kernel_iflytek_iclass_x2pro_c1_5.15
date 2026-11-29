#!/usr/bin/env python3
"""v31: 给 drivers/trusty/*.c 的 of_match_table 补上 android, 前缀的 compatible。

背景(由读源码 + v30 实机日志定位):

    drivers/trusty/trusty-core.c
        static const struct of_device_id trusty_of_match[] = {
            { .compatible = "sprd,trusty-smc-v1", },
            {},
        };

CB-X2 原厂 DTB 的 //trusty 子树写的是 "android,trusty-smc-v1",
已逐字节确认原厂 DTB 与我们的 DTB 在这四个节点上完全一致:

    trusty    -> android,trusty-smc-v1
    irq       -> android,trusty-irq-v1
    virtio    -> android,trusty-virtio-v1
    log       -> android,trusty-log-v1

而 Evarentha 的 5.15 树是为 C8Pro 写的, C8Pro 用 sprd, 前缀。
于是四个 trusty 驱动一个都绑不上, 后果链条与 v30 日志逐条对应:

    trusty_probe() 从不执行
      -> 没有 /dev/trusty-ipc-dev0
      -> init: Service 'vendor.keymaster-3-0' (pid 2404) exited with status 1
      -> hwservicemanager 反复发 interface_start, init 回
         "Could not find service hosting interface
          android.hardware.keymaster@3.0::IKeymasterDevice/default"
      -> exec 2 (/system/bin/vdc --wait cryptfs enablefilecrypto) 的
         SVC_EXEC 永久等待 (AOSP 9 的 SVC_EXEC 没有超时)
      -> init 停在 post-fs-data, adbd 永不启动, zygote 永不启动

旁证: trusty-pm.c 调用的是 trusty_fast_call32(NULL, SMC_FC_SYNC_TIMER_CNT, ...),
传的是 NULL device, 直接走 SMC 层而不经过 trusty 设备, 所以它在 core 没绑定时
也会打印 "sprd-trusty-pm: Trusty fastcall SMC_FC_SYNC_TIMER_CNT failed(-1)"。
那条不是独立故障, 而是 core 没 probe 的必然结果, 不能拿它当 trusty 可用的证据。

做法: 保留原有 sprd, 条目, 紧随其后追加同名的 android, 条目。两种前缀的设备树
都能绑定, 因此不需要改动 DTB —— 这符合"DTB 向原厂收敛"的既定方向。

用法: python3 fix_trusty_compat.py [linux]     # 参数是内核源码根目录
"""
import pathlib
import re
import sys

FIXES = [
    ("drivers/trusty/trusty-core.c",   "trusty-smc-v1"),
    ("drivers/trusty/trusty-irq.c",    "trusty-irq-v1"),
    ("drivers/trusty/trusty-log.c",    "trusty-log-v1"),
    ("drivers/trusty/trusty-virtio.c", "trusty-virtio-v1"),
]


def main(root):
    base = pathlib.Path(root)
    bad = 0
    for rel, name in FIXES:
        p = base / rel
        if not p.exists():
            print("!! %s 不存在" % rel)
            bad = 1
            continue
        text = p.read_text()
        if '"android,%s"' % name in text:
            print("   %s: android,%s 已存在, 跳过" % (rel, name))
            continue
        # 不硬编码缩进和空格, 用正则匹配整条 of_match 条目
        pat = re.compile(r'([ \t]*)\{\s*\.compatible\s*=\s*"sprd,'
                         + re.escape(name) + r'"\s*,\s*\},')
        m = pat.search(text)
        if not m:
            print("!! %s 里找不到 sprd,%s 的 of_match 条目 (格式变了?)" % (rel, name))
            bad = 1
            continue
        indent = m.group(1) or "\t"
        add = '\n%s{ .compatible = "android,%s", },' % (indent, name)
        p.write_text(text[:m.end()] + add + text[m.end():])
        print("   %s: 已在 sprd,%s 之后追加 android,%s" % (rel, name, name))

    # 自检: 四个文件都必须同时含两种拼写
    for rel, name in FIXES:
        p = base / rel
        if not p.exists():
            continue
        t = p.read_text()
        has_sprd = ('"sprd,%s"' % name) in t
        has_and = ('"android,%s"' % name) in t
        mark = "OK " if (has_sprd and has_and) else "!! "
        print("  %s %-34s sprd=%s android=%s" % (mark, rel, has_sprd, has_and))
        if not (has_sprd and has_and):
            bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "linux"))
