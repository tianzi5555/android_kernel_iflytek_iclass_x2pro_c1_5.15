#!/usr/bin/env python3
"""v37 诊断补丁: 在 ext4 的 system-zone rbtree 遍历里加"受害者侧"取证。

背景(已实机确认):
  Oops 在 ext4_sb_block_valid+0x88, 指令 `ldr x2,[x0,#24]` 读 entry->start_blk,
  而 x0 是 ASCII 文本 0x3020303020303020, x2(上一轮的 start_blk)也是 ASCII。
  被走坏的是 `struct ext4_system_zone`(40B, 专用 cache ext4_system_zone_cachep),
  mount 期由 add_system_zone() 分配、存活整个挂载周期。

这个补丁做的事:
  1. 解引用之前先验证 rb_node 指针是合法内核地址(virt_addr_valid);
  2. 即使地址合法, 只要 start_blk 越界 / rb_left / rb_right 不是合法指针,
     就判定节点已被破坏;
  3. 打印该节点所属 slab cache 名 —— 这是关键:
       - cache 仍是 ext4_system_zone      => 对象还活着, 是"外部原地越界写"
       - cache 变成别的(如 kmalloc-64)  => 对象已被释放并复用, 是 UAF,
                                            新 cache 名直接指向复用者
     再打印节点原始 40 字节 + dump_stack();
  4. 报告后 break 并返回 ret=1(当作合法), 让系统继续跑, 便于一次启动抓到多条。
     最多报 8 次, 避免刷屏。

只在 kfence 诊断档下由 workflow 调用; 量产档不跑这个脚本。
"""
import re
import sys

PATH = "linux/fs/ext4/block_validity.c"

HELPER = r'''
/*
 * v37 UD710 diagnostic: catch a corrupted / freed ext4 system-zone node
 * before dereferencing it, and tell us whether the memory still belongs
 * to ext4_system_zone_cachep.
 *
 * NOTE: struct kmem_cache is an incomplete type outside mm/, so we must
 * not touch pg->slab_cache->name here.  Comparing the pointer against
 * ext4_system_zone_cachep is enough and is the decisive question:
 *   LIVE     -> the object is still owned by this cache => something wrote
 *               into a live 40-byte object (out-of-band write)
 *   RECYCLED -> the page now belongs to another slab cache => the node had
 *               been freed and reused (use-after-free)
 *   NOT SLAB -> the page went back to the buddy allocator / page cache =>
 *               use-after-free with the whole slab page released
 */
static atomic_t ext4sz_reports = ATOMIC_INIT(0);

static const char *ext4sz_kind(struct page *pg)
{
#ifdef CONFIG_SLUB
	if (!PageSlab(pg))
		return "NOT-A-SLAB-PAGE(buddy/pagecache)";
	if (pg->slab_cache == ext4_system_zone_cachep)
		return "LIVE(ext4_system_zone)";
	return "RECYCLED(other-slab-cache)";
#else
	return "(no-slub)";
#endif
}

static void ext4sz_report(struct super_block *sb, struct rb_node *n,
			  ext4_fsblk_t start_blk, unsigned int count)
{
	struct ext4_system_zone *entry;
	struct page *pg;
	const char *kind;
	void *cachep = NULL;

	if (atomic_inc_return(&ext4sz_reports) > 8)
		return;

	if (!virt_addr_valid(n)) {
		pr_err("EXT4SZ: BAD node pointer %px  sb=%s want_blk=%llu cnt=%u\n",
		       n, sb->s_id, (unsigned long long)start_blk, count);
		dump_stack();
		return;
	}

	entry = (struct ext4_system_zone *)n;
	pg = virt_to_page((void *)n);
	kind = ext4sz_kind(pg);
#ifdef CONFIG_SLUB
	if (PageSlab(pg))
		cachep = (void *)pg->slab_cache;
#endif
	pr_err("EXT4SZ: CORRUPT node %px sb=%s kind=%s slab_cache=%px mine=%px\n",
	       n, sb->s_id, kind, cachep, (void *)ext4_system_zone_cachep);
	pr_err("EXT4SZ:   start_blk=%llu count=%u ino=%u  want_blk=%llu want_cnt=%u\n",
	       (unsigned long long)entry->start_blk, entry->count, entry->ino,
	       (unsigned long long)start_blk, count);
	pr_err("EXT4SZ:   rb_left=%px rb_right=%px parent=%px\n",
	       n->rb_left, n->rb_right, n->__rb_parent_color);
	print_hex_dump(KERN_ERR, "EXT4SZ: raw ", DUMP_PREFIX_OFFSET, 16, 1,
		       n, sizeof(struct ext4_system_zone), true);
	dump_stack();
}
'''

ANCHOR_FN = "int ext4_sb_block_valid(struct super_block *sb, struct inode *inode,"

LOOP_OLD = """\tn = system_blks->root.rb_node;
\twhile (n) {
\t\tentry = rb_entry(n, struct ext4_system_zone, node);
\t\tif (start_blk + count - 1 < entry->start_blk)
"""

LOOP_NEW = """\tn = system_blks->root.rb_node;
\twhile (n) {
\t\tentry = rb_entry(n, struct ext4_system_zone, node);
\t\t/*
\t\t * v37 UD710 diagnostic: the node is walked without any validity
\t\t * check.  When its memory has been overwritten (or freed and
\t\t * reused) the very next line dereferences attacker-controlled
\t\t * bytes as an address and panics the box.  Validate first, report
\t\t * once, and keep the system alive so one boot can tell us more.
\t\t */
\t\tif (unlikely(!virt_addr_valid(n) ||
\t\t\t     (unsigned long long)entry->start_blk >=
\t\t\t\t(unsigned long long)ext4_blocks_count(sbi->s_es) ||
\t\t\t     (n->rb_left && !virt_addr_valid(n->rb_left)) ||
\t\t\t     (n->rb_right && !virt_addr_valid(n->rb_right)))) {
\t\t\text4sz_report(sb, n, start_blk, count);
\t\t\tret = 1;
\t\t\tbreak;
\t\t}
\t\tif (start_blk + count - 1 < entry->start_blk)
"""


def main():
    try:
        src = open(PATH, encoding="utf-8", errors="surrogateescape").read()
    except FileNotFoundError:
        raise SystemExit("!! %s not found (wrong cwd?)" % PATH)

    if "EXT4SZ:" in src:
        raise SystemExit("!! block_validity.c already patched")

    # 1. includes
    inc_anchor = '#include "ext4.h"\n'
    if inc_anchor not in src:
        raise SystemExit("!! include anchor not found")
    src = src.replace(
        inc_anchor,
        inc_anchor + "#include <linux/sched/debug.h>\n"
                     "#include <linux/mm.h>\n"
                     "#include <linux/printk.h>\n"
                     "#include <linux/atomic.h>\n",
        1,
    )

    # 2. helper right before ext4_sb_block_valid
    if ANCHOR_FN not in src:
        raise SystemExit("!! ext4_sb_block_valid anchor not found")
    src = src.replace(ANCHOR_FN, HELPER.strip("\n") + "\n\n" + ANCHOR_FN, 1)

    # 3. the loop check
    if LOOP_OLD not in src:
        raise SystemExit("!! rbtree loop anchor not found -- source drifted")
    src = src.replace(LOOP_OLD, LOOP_NEW, 1)

    open(PATH, "w", encoding="utf-8", errors="surrogateescape").write(src)

    out = open(PATH, encoding="utf-8", errors="surrogateescape").read()
    for must in ("ext4sz_report(sb, n, start_blk, count);",
                 "EXT4SZ: CORRUPT node",
                 "dump_stack();"):
        if must not in out:
            raise SystemExit("!! patch verification failed: %r" % must)
    print("ext4sz diagnostic patch applied to %s" % PATH)


if __name__ == "__main__":
    main()
