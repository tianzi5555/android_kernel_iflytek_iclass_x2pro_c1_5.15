#!/usr/bin/env python3
"""Lower selected normal SC2730, ROC1 clock and IRQ monitor messages."""
import sys
from pathlib import Path


def replace_once(path, source, old, new):
    if b"\r\n" in source:
        old, new = (block.replace(b"\n", b"\r\n") for block in (old, new))
    counts = source.count(old), source.count(new)
    if counts == (1, 0):
        return source.replace(old, new, 1)
    if counts == (0, 1):
        return source
    raise SystemExit(f"{path}: expected one boot-log patch site, got {counts}")


root = Path(sys.argv[1])
regulator = root / "drivers/regulator/sc2730-regulator.c"
clock = root / "drivers/clk/sprd/roc1-clk.c"
irq = root / "drivers/unisoc_platform/irq_monitor/irq_monitor.c"
reg_src, clk_src, irq_src = regulator.read_bytes(), clock.read_bytes(), irq.read_bytes()

old_reg = br'dev_err(&pdev->dev, "regulator debugfs is disabled\n");'
new_reg = old_reg.replace(b"dev_err", b"dev_dbg", 1)
reg_patched = replace_once(regulator, reg_src, old_reg, new_reg)

old_header = b"#include <linux/slab.h>\n\n"
new_header = b"#include <linux/slab.h>\n#include <linux/string.h>\n\n"
clk_patched = replace_once(clock, clk_src, old_header, new_header)
old_bound = br'''    if (dev->driver) {
        pr_info("CSTAT: %s BOUND to [%s] - skip\n",
                name, dev->driver->name);
        return 0;
    }'''
new_bound = br'''    if (dev->driver) {
        if (!strcmp(name, "soc:gpu-clk"))
            pr_info("CSTAT: %s BOUND to [%s] - skip\n",
                    name, dev->driver->name);
        else
            pr_debug("CSTAT: %s BOUND to [%s] - skip\n",
                     name, dev->driver->name);
        return 0;
    }'''
clk_patched = replace_once(clock, clk_patched, old_bound, new_bound)

old_irq = br'pr_info("Add monitor for hwirq:%d\n", hwirq);'
new_irq = old_irq.replace(b"pr_info", b"pr_debug", 1)
irq_patched = replace_once(irq, irq_src, old_irq, new_irq)

for path, before, after in ((regulator, reg_src, reg_patched),
                            (clock, clk_src, clk_patched),
                            (irq, irq_src, irq_patched)):
    if before != after:
        path.write_bytes(after)
        print(f"[OK] {path}: lowered normal boot logs")
    else:
        print(f"[SKIP] {path}: already patched")
