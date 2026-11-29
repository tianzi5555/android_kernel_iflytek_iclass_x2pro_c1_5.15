#!/usr/bin/env python3
"""
v13: 重大认知修正
v12 日志证明:
  1. 20200000.clock-controller 已被正常 platform 匹配 probe 成功(时钟已注册, hw->init 已置 NULL)
  2. force probe 二次调用 → 二次注册 → 访问已置空的 hw->init → 崩溃
  3. 平台匹配没有坏! 问题在别处(i2c5/6 时钟在 AON 域控制器, 或 sdhci probe 环节)

v13 修复:
  1. force probe 跳过已绑定驱动的设备(dev->driver != NULL)
  2. 打印每个 clock-controller 的绑定状态 → 一轮看清全局
  3. 保留 of_iomap(对未绑定设备仍需要) 和 onecell 回退(hw_clks 为 NULL 时用)
"""
import sys

nl = chr(10)
bs = chr(92)
q = chr(34)

# ---------- 补丁 1: common.c of_iomap ----------
f1 = 'linux/drivers/clk/sprd/common.c'
src = open(f1).read()
old1 = 'base = devm_platform_get_and_ioremap_resource(pdev, 0, &res);'
if old1 in src:
    new1 = 'res = platform_get_resource(pdev, IORESOURCE_MEM, 0);' + nl + \
           '\t\tbase = of_iomap(node, 0);  /* map w/o request */'
    src = src.replace(old1, new1)
    open(f1, 'w').write(src)
    print("[OK] common.c: of_iomap")
elif 'of_iomap(node, 0)' in src:
    print("[SKIP] common.c: of_iomap present")
else:
    print("[WARN] common.c: pattern not found!")

# ---------- 补丁 2: roc1-clk.c ----------
f2 = 'linux/drivers/clk/sprd/roc1-clk.c'
src2 = open(f2).read()

# 2a. helper(保留 onecell 回退能力)
helper = nl + '/* build onecell from old-style clk_clks */' + nl + \
'static struct clk_hw_onecell_data *roc1_build_onecell(' + nl + \
'    struct device *dev, struct sprd_clk_common **clks, unsigned long num)' + nl + \
'{' + nl + \
'    struct clk_hw_onecell_data *onecell;' + nl + \
'    size_t size;' + nl + \
'    int i;' + nl + \
'    if (!clks || !num)' + nl + \
'        return NULL;' + nl + \
'    size = sizeof(*onecell) + num * sizeof(struct clk_hw *);' + nl + \
'    onecell = devm_kzalloc(dev, size, GFP_KERNEL);' + nl + \
'    if (!onecell)' + nl + \
'        return NULL;' + nl + \
'    onecell->num = num;' + nl + \
'    for (i = 0; i < num; i++)' + nl + \
'        onecell->hws[i] = &clks[i]->hw;' + nl + \
'    pr_info("CSTAT: onecell built num=%lu\\n", num);' + nl + \
'    return onecell;' + nl + \
'}' + nl + nl

probe_marker = 'static int roc1_clk_probe(struct platform_device *pdev)'
pidx = src2.find(probe_marker)
if pidx < 0:
    print("[ERROR] roc1_clk_probe not found")
    sys.exit(1)
if 'roc1_build_onecell' not in src2:
    src2 = src2[:pidx] + helper + src2[pidx:]
    print("[OK] roc1-clk.c: helper inserted")
else:
    print("[SKIP] roc1-clk.c: helper present")

# 2b. probe return 替换(hw_clks NULL 时用 onecell 回退)
old_return = 'return sprd_clk_probe(&pdev->dev, desc->hw_clks);'
new_return = ('if (desc->hw_clks)' + nl + '\t\treturn sprd_clk_probe(&pdev->dev, desc->hw_clks);' + nl +
              '\telse' + nl +
              '\t\treturn sprd_clk_probe(&pdev->dev, roc1_build_onecell(&pdev->dev, desc->clk_clks, desc->num_clk_clks));')
if old_return in src2:
    src2 = src2.replace(old_return, new_return)
    print("[OK] roc1-clk.c: probe return patched")
elif 'roc1_build_onecell(&pdev->dev' in src2:
    print("[SKIP] roc1-clk.c: probe return patched")
else:
    print("[WARN] roc1-clk.c: return line not found!")

# 2c. force probe v13: 跳过已绑定设备!
marker = 'module_platform_driver(roc1_clk_driver);'
midx = src2.find(marker)
if midx < 0:
    print("[ERROR] module_platform_driver not found")
    sys.exit(1)
if 'roc1_clk_force_probe_dev' not in src2:
    lines = []
    lines.append(nl)
    lines.append('/* force probe v13: skip already-bound devices, report status */')
    lines.append('#include <linux/of_platform.h>')
    lines.append(nl)
    lines.append('static int roc1_clk_force_probe_dev(struct device *dev, void *data)')
    lines.append('{')
    lines.append('    struct platform_device *pdev = to_platform_device(dev);')
    lines.append('    const char *name = dev_name(dev);')
    lines.append('    int *count = (int *)data;')
    lines.append('    int ret;')
    lines.append('    if (!dev->of_node)')
    lines.append('        return 0;')
    lines.append('    /* match ALL roc1 clk devices (clock-controller + gate + pll) */')
    lines.append('    if (!of_match_node(sprd_roc1_clk_ids, dev->of_node))')
    lines.append('        return 0;')
    lines.append('    if (dev->driver) {')
    lines.append('        pr_info("CSTAT: %s BOUND to [%s] - skip\\n",')
    lines.append('                name, dev->driver->name);')
    lines.append('        return 0;')
    lines.append('    }')
    lines.append('    pr_info("CSTAT: %s UNBOUND - force probing\\n", name);')
    lines.append('    (*count)++;')
    lines.append('    ret = roc1_clk_probe(pdev);')
    lines.append('    pr_info("CSTAT: %s probe -> %d\\n", name, ret);')
    lines.append('    return 0;')
    lines.append('}')
    lines.append(nl)
    lines.append('static int __init roc1_clk_force_init(void)')
    lines.append('{')
    lines.append('    int probed = 0;')
    lines.append('    bus_for_each_dev(&platform_bus_type, NULL, &probed, roc1_clk_force_probe_dev);')
    lines.append('    pr_info("CSTAT: force-probed %d unbound clock controllers\\n", probed);')
    lines.append('    return 0;')
    lines.append('}')
    lines.append('device_initcall_sync(roc1_clk_force_init);')
    lines.append(nl)
    src2 = src2[:midx] + nl.join(lines) + nl + src2[midx:]
    print("[OK] roc1-clk.c: force probe v13 inserted")
else:
    print("[SKIP] roc1-clk.c: force probe present")

open(f2, 'w').write(src2)
print("v13 patch complete")

# ---------- 补丁 3: spi-sprd-adi.c 加 roc1/sharkl5 匹配(v15) ----------
# 根因: DTB compatible = "sprd,sharkl5-adi","sprd,roc1-adi"
#       但 5.15 match table 只有 sc9860/sc9863/pike2/ums512/ums9620
#       → ADI 控制器不 probe → PMIC 不上 → regulator 没有 → eMMC defer 到天荒地老
# 4.14 原厂树用 sharkl5_data(15bit offset + SC2730 寄存器),
# 5.15 的 ums512_data 参数相同(SC2730_RST_STATUS=0x1bac 等),直接复用
f3 = 'linux/drivers/spi/spi-sprd-adi.c'
src3 = open(f3).read()
old3 = ('\t{' + nl +
        '\t\t.compatible = ' + q + 'sprd,ums512-adi' + q + ',' + nl +
        '\t\t.data = &ums512_data,' + nl +
        '\t},')
new3 = old3 + nl + \
       ('\t{' + nl +
        '\t\t.compatible = ' + q + 'sprd,sharkl5-adi' + q + ',' + nl +
        '\t\t.data = &ums512_data,' + nl +
        '\t},' + nl +
        '\t{' + nl +
        '\t\t.compatible = ' + q + 'sprd,roc1-adi' + q + ',' + nl +
        '\t\t.data = &ums512_data,' + nl +
        '\t},')
if 'roc1-adi' in src3:
    print("[SKIP] spi-sprd-adi.c: roc1-adi present")
elif old3 in src3:
    src3 = src3.replace(old3, new3)
    open(f3, 'w').write(src3)
    print("[OK] spi-sprd-adi.c: added sharkl5-adi + roc1-adi -> ums512_data")
else:
    print("[WARN] spi-sprd-adi.c: ums512 match block not found!")
print("v15 patch complete")