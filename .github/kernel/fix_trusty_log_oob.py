#!/usr/bin/env python3
"""v32: 给 trusty_dump_logs() 加上 ring buffer 头合法性校验, 阻止越界读导致的 panic。

v31 的 Trusty compatible 修复生效了, trusty-core 第一次绑定成功:

    sprd-trusty-core trusty: trusty version: roc1, Built: 10:49:50 Jul 14 2020
    sprd-trusty-core trusty: selected api version: 2 (requested 3)

但紧接着内核 panic:

    WARNING: CPU: 5 PID: 1 at drivers/trusty/trusty-log.c:87 trusty_dump_logs+0x174/0x17c
    trusty: log overflow(sz 0)
    Unable to handle kernel paging request at virtual address ffffffc0953495f4
    Internal error: Oops: 0000000096000005 [#1] PREEMPT SMP
    pc : trusty_dump_logs+0x144/0x17c
    Code: 8b010281 8a050273 11000484 8b1300d3 (39403263)
    Kernel panic - not syncing: Oops: Fatal exception

出错指令 39403263 = ldrb w3, [x19, #12]。trusty-log.h 里

    struct log_rb {
        volatile uint32_t alloc;   /* +0  */
        volatile uint32_t put;     /* +4  */
        uint32_t sz;               /* +8  */
        volatile char data[0];     /* +12 */
    } __packed;

偏移 12 正是 &log->data[0], 与出错地址 = x19 + 0xC 完全吻合。

根因链条, 每一环都有日志或源码直接证据:

1. trusty-log.c:87  WARN_ON(!is_power_of_2(log->sz)) 触发 -> log->sz == 0。
2. trusty-log.c:116 pr_err("trusty: log overflow(sz %d)", log->sz) 打出 "sz 0",
   这是驱动自己报告的, 不是推测。
3. trusty-log.c:67  size_t mask = log->sz - 1;  sz==0 时 mask 回绕成
   0xFFFFFFFFFFFFFFFF, 于是 trusty-log.c:70 的
       s->line_buffer[i++] = c = log->data[get++ & mask];
   下标完全失去约束, 一路读到未映射地址。
4. trusty-log.c:117 get = alloc - log->sz; 在 sz==0 时等于 get = alloc,
   而 alloc 同样来自未初始化的头部, 也是垃圾值。
5. TOS 侧从未填充这个头部: trusty_supports_logging() 返回了 true(日志里没有
   "trusty-log not supported on secure side." 也没有 "unsupported api version"),
   trusty_log_register_buf() 的 SMC_SC_SHARED_LOG_ADD 也返回了非负值(没有
   "Trusty std call SMC_SC_SHARED_LOG_ADD failed"), 但 roc1 的 TOS
   (Built: 10:49:50 Jul 14 2020, 只支持 api v2, 驱动请求 v3) 显然没有
   真正初始化 alloc/put/sz。
6. trusty-log.c:527 trusty_log_probe() 无条件写 s->dumpable = 1, 从不校验头部,
   于是第一次 std call 的通知回调就直接踩进上面的越界读。
   崩溃发生在 trusty_virtio_probe -> trusty_call32_mem_buf -> trusty_std_call32
   -> atomic_notifier_call_chain -> trusty_log_call_notify, PID 1 swapper/0。

为什么不直接把 CONFIG_TRUSTY_LOG 关掉:
关掉虽然也能消除 panic, 但 trusty-log 是排查 keymaster / TEE 问题时唯一的
安全侧日志通道, 而 keymaster 正是当前唯一挡住开机的东西。保住这个通道,
只把非法头部挡在越界读之前, 是代价更小的做法。驱动还留了 sysfs 的
trusty_logsize 节点(trusty_logsize_store 会重新分配并重新注册缓冲区),
万一以后需要让 TOS 重新初始化头部, 还有手动重试的入口。

校验条件: sz 必须是 2 的幂, 且不超过我们分配并注册给 TOS 的上限
TRUSTY_LOG_MAX_SIZE。两条都满足时, 即使 put / alloc 是垃圾值也仍然安全 ——
log_read_line() 的 max_to_read = min(put - get, 255) 限定了单次读取长度,
而 & mask 保证下标始终落在 sz 范围内; alloc - get > sz 分支里
get = alloc - sz 之后同样会被 & mask 拉回范围内。所以只需守住 sz。

用法: python3 fix_trusty_log_oob.py [linux]
"""
import pathlib
import sys

REL = "drivers/trusty/trusty-log.c"

OLD = "\tWARN_ON(!is_power_of_2(log->sz));\n"

NEW = """\t/*
\t * v32: this TOS (roc1, Built: 10:49:50 Jul 14 2020, api v2 while the
\t * driver asks for v3) returns success from SMC_SC_SHARED_LOG_VERSION
\t * and SMC_SC_SHARED_LOG_ADD but never populates the ring header, so
\t * sz stays 0. trusty_log_probe() sets dumpable unconditionally, and
\t * with sz == 0 log_read_line() computes mask = sz - 1 = SIZE_MAX,
\t * leaving log->data[get++ & mask] completely unbounded. The first
\t * std call from trusty_virtio_probe() therefore reads off into an
\t * unmapped address and panics swapper/0. Validate the header here
\t * and retire the log permanently instead of taking the machine down.
\t */
\tif (!is_power_of_2(log->sz) || log->sz > TRUSTY_LOG_MAX_SIZE) {
\t\tpr_err_once("trusty-log: bad ring buffer size %u, logging disabled\\n",
\t\t\t    log->sz);
\t\ts->dumpable = 0;
\t\treturn;
\t}
"""


def main(root):
    p = pathlib.Path(root) / REL
    if not p.exists():
        print("!! %s 不存在" % REL)
        return 1
    text = p.read_text()

    if "bad ring buffer size" in text:
        print("   %s: 补丁已存在, 跳过" % REL)
        return 0

    if text.count(OLD) != 1:
        print("!! %s 里 WARN_ON(!is_power_of_2(log->sz)); 出现 %d 次, 应为 1 次"
              % (REL, text.count(OLD)))
        return 1

    p.write_text(text.replace(OLD, NEW, 1))
    print("   %s: 已把 WARN_ON 换成头部合法性校验" % REL)

    # 自检
    t = p.read_text()
    checks = [
        ("旧的裸 WARN_ON 已移除", "WARN_ON(!is_power_of_2(log->sz));" not in t),
        ("新的 sz 校验已加入", "!is_power_of_2(log->sz) || log->sz > TRUSTY_LOG_MAX_SIZE" in t),
        ("失败时置 dumpable = 0", "s->dumpable = 0;" in t),
        ("失败时 return", "pr_err_once(\"trusty-log: bad ring buffer size" in t),
        ("TRUSTY_LOG_MAX_SIZE 宏仍在", "#define TRUSTY_LOG_MAX_SIZE" in t),
        ("缓冲区访问方式未动", "struct log_rb *log = s->log;" in t),
        ("log_read_line 未动", "size_t mask = log->sz - 1;" in t),
    ]
    bad = 0
    for name, ok in checks:
        print("  %s %s" % ("OK " if ok else "!! ", name))
        if not ok:
            bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "linux"))
