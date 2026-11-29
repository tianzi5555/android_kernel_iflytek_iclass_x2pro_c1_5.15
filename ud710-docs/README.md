# 紫光内核 4 升 5 项目（UD710 / iFLYTEK CB-X2）

设备：iFLYTEK CB-X2，UNISOC UD710-AB，Android 9，4 GB RAM，128 GB eMMC
目标：内核 4.14 → 5.15 移植
命名规则：产物统一为 `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 <分区名>.img`（不带批次/版本号）

---

## 目录结构

| 目录 / 文件 | 内容 | 大小 |
|---|---|---|
| `01_内核源码/linux-5.15` | 完整 5.15.178 内核源码树（76,781 文件） | 1,087 MB |
| `02_DTB源码` | `dts-sprd/`（73 个 dts/dtsi）、`lcd_tv105wum_mipi_hd.dtsi`、`dtb_v23.bin`、`dtb_factory.img` | 18.8 MB |
| `03_用户态二进制` | 自研 HWC 源码与各版本 .so、原厂 HWC 原件、私有 DPU/GSP/gralloc、DRM 探针 | 1.6 MB |
| `04_U-Boot二进制` | 原厂 `uboot.img`、`uboot_tianzi_anim_signed.img`、重签脚本、U-Boot 分析 | 3.0 MB |
| `05_源码与编译流` | `.github/`（完整 workflow + v40~v60 补丁脚本）、`tools/`（打包/验签/签名/解镜像） | 0.5 MB |
| `06_镜像产物` | 可直接刷的 boot / vendor / system / vbmeta / miscdata / misc | 4,799 MB |
| `教程-用GitHub编译这份5.15内核.md` | 建仓库 → 推补丁 → CI 编译 → 打包签名的完整教程 | — |
| `教程-GitHub协作与推送.md` | 如何被加为协作者/维护者、如何提交 PR、推什么不推什么 | — |
| `MANIFEST.txt` | 全部交付文件的 SHA256 | — |

> `05_源码与编译流` **不含**任何个人仓库的推送脚本或 token，只提供源码、补丁与编译流本身。
> U-Boot 目录只保留原厂与开机动画两版；测试用的 `uboot_norecovery_signed.img` 已移除。

---

## 03_用户态二进制 明细

| 文件 | 作用 |
|---|---|
| `hwcomposer_custom.c` | 自研 HWC2 实现（全客户端合成 + dumb-buffer 搬运送帧 + 异步 hotplug） |
| `ud710_drm.c` / `.h` | 已验证可上屏的裸 DRM/KMS 路径（`SET_MASTER`→`CREATE_DUMB`→`ADDFB`→`SETCRTC`/`PAGE_FLIP`） |
| `hwc_stock.so` | 原厂 `hwcomposer.ud710.so` 原件（md5 `ef2d7269…`），改坏时还原用 |
| `hwc_v3s.so` / `hwc_v8s.so` / `hwc_v61p.so` | 自研 HWC 三个构建（首版 / 加日志 / 等长填充后写入 vendor 镜像用） |
| `dpu.so` / `gsp.so` / `gralloc.so` | 从 vendor 镜像抽出的私有 HAL（分析用） |
| `ud710_probe6` / `ud710_hold` | 已知能点亮面板的 DRM 演示程序 |
| `probe9s` ~ `probe12s` | gralloc1 缓冲枚举探针 |
| `patch4` | 设备端 4 字节补丁工具（toybox `dd` 不支持 `conv`） |
| `drm_shim.c` | `libdrm` 拦截器（Android 9 linker namespace 限制，仅存档） |

---

## 关键结论（截至 2026-12-13）

### 已解决
1. **内核 dma-buf 导入**：`sprd_gem_prime_import` 改为自定义实现（日志 + ION 兜底），
   `DRM_IOCTL_PRIME_FD_TO_HANDLE` 由 `EINVAL` 变为成功；`could not create drm fb` 7 次 → 0 次。
   补丁在 `05_源码与编译流/.github/kernel/v60_fixes.py` 的 `fix_prime_import()`。
2. **自研 HWC 的 DRM 初始化**：`drm_ready=1`，可建 dumb buffer、`SETCRTC`、把 plane 挂到 CRTC。
3. **背光**：在 HWC `open()` 内设置成功（`BL=408`），不触发内核 panic。
4. **U-Boot 永不进 recovery**：`uboot.img` 中唯一的 `boot-recovery` 字面量改为 `boot-nowhere!` 并重签
   （Key B RSA2048-PSS SIMGHDR）。

### 未解决（唯一阻断点）
SurfaceFlinger 启动时的两条互斥路径：

| hotplug 投递方式 | 结果 |
|---|---|
| 同步（`registerCallback` 内） | 满足 `LOG_ALWAYS_FATAL_IF(!mHwc->isConnected(0))`，但重入导致 `FramebufferSurface::FramebufferSurface()+276` 崩（`fault addr 0xc`） |
| 异步（20/150/400 ms） | 不崩，但断言 abort：`SurfaceFlinger::init()+2088`，条件串 `!getBE().mHwc->isConnected(HWC_DISPLAY_PRIMARY)` |

**已定位并实现的系统侧补丁**（含在 `06_镜像产物/… system.img`）：

```
/system/lib64/libsurfaceflinger.so
  虚拟地址 0xa6ce4 : tbz w0, #0, 0xa70e8  →  NOP (1f2003d5)
  文件偏移         : 0x8ace4   （.text: vaddr 0x607b0 / file off 0x447b0）
```

NOP 掉后 SF 不再因该断言 abort，可安全用**异步 hotplug**：等 SF 完全初始化后 hotplug 才到，
`FramebufferSurface` 应在此时正常创建。

### 下一步验证
刷 `… system.img` + `… vendor.img` + `… boot.img`，然后看：
1. `logcat` 里 `hwc2custom: present: f=N drm_ready=1 ct=0x…` 的 `ct` 是否非空；
2. `/sys/kernel/debug/dri/0/framebuffer` 是否出现 `framebuffer[id]`、`plane-0` 是否 `crtc=crtc-0`；
3. 屏幕是否出画面（功耗应从 0.2–0.3 A 升到接近 1 A）。

---

## 06_镜像产物 对照表

| 文件 | 分区 | 说明 |
|---|---|---|
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 boot.img` | boot | 5.15.178 + dma-buf 导入修复（sha256 `2bf66b23…`） |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 boot (rollback).img` | boot | 已知稳定回滚基线 |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 vendor.img` | vendor | 自研 HWC（异步 hotplug + 详细日志，配 system 补丁用） |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 vendor (sync-hotplug).img` | vendor | 自研 HWC（同步 hotplug 版，备选） |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 vendor (stock).img` | vendor | 原厂 HWC + root 串口 shell（最安全回滚） |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 system.img` | system | 已 NOP 掉 SF 断言（`0xa6ce4`） |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 vbmeta.img` | vbmeta | 配套 AVB（unlocked 下非必需） |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 miscdata.img` | miscdata | 原厂；启动标志被污染时刷它 |
| `iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 misc.img` | misc | 卡 recovery 时清 BCB |

---

## 环境与流程备忘

- 编译不在本地：GitHub Actions（`ubuntu-22.04` + `aarch64-linux-gnu-gcc 11.4`），产物发布在 Release（`kbuild-<sha12>`）。
  详见 `教程-用GitHub编译这份5.15内核.md`。
- defconfig 用 `iflytek_iclass-c8pro_defconfig`；**不要**用 `sprd_udx710_defconfig`。
- 打包/验签：`pack_v19.py` + `verify_ud710_boot.py`（`info_image` 不等于验签）。
- 改 vendor/system 镜像：`embed_vendor_file.py`（等长替换），签名用 `v45_sign.py` / `v62_sign.py`。
- 设备串口：COM20，115200 8N1；进系统约 85 秒后出现 `ud710#`。
- 硬约束：`Image` ≤ 36,300,000 B；**禁止** `Image.gz`（U-Boot 写死 `IH_COMP_NONE`）。
