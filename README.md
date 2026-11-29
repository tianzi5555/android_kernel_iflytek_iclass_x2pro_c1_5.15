# android_kernel_iflytek_iclass_x2pro_c1_5.15

**Android Kernel 5.15.178 for iFLYTEK iClass X2Pro C1（SPRD UD710-AB，C1 硅片）**

> 与 `android_kernel_iflytek_iclass_c8pro_5.15` 属同一系列，但**不是**同一颗芯片批次：
> C8Pro 是 **C2** CPU，X2Pro 是 **C1** CPU。两者架构细节、板级硬件（面板/触摸/充电/音频）都不同，
> **不能互相套用 DTB、defconfig 或 vendor 镜像**。

---

## 仓库内容

| 路径 | 内容 |
|---|---|
| 根目录 | Linux 5.15.178 内核源码树（76,781 文件） |
| `.github/workflows/ud710_kernel.yml` | GitHub Actions 编译流（ubuntu-22.04 + aarch64-linux-gnu-gcc 11.4） |
| `.github/kernel/` | 全部内核补丁脚本 `v40`~`v60`（含 dma-buf prime import 修复） |
| `ud710-docs/` | 说明文档、编译教程、协作说明、产物 SHA256 清单 |
| `ud710-artifacts/` | 可直接刷的 boot / dtb / vbmeta / misc / miscdata（**不含 system**） |
| `ud710-artifacts/userspace/` | 自研 HWC 源码与构建、原厂 HWC 原件、私有 DPU/GSP/gralloc、DRM 探针 |

**为什么没有 system.img**：单文件 3 GB，超过 GitHub 单文件 100 MB 硬上限。请自行从原厂镜像取用或另存网盘。

---

## 快速开始（编译）

```bash
# 1) fork / clone 本仓库
git clone https://github.com/tianzi5555/android_kernel_iflytek_iclass_x2pro_c1_5.15.git
cd android_kernel_iflytek_iclass_x2pro_c1_5.15

# 2) 推一次（改动 .github/** 会自动触发 Actions）
#    或在网页 Actions → UD710-5.15-Kernel → Run workflow
```

编译产物在 **Release**（tag `kbuild-<commit前12位>`）：
`Image`（≈30,617,608 B）+ `System.map`。

**硬约束**
- `Image` ≤ **36,300,000 B**（boot 分区 36,700,160 − header 2,048 − ramdisk 300,736 − AVB 4,096）
- **禁止** `Image.gz`：U-Boot 写死 `IH_COMP_NONE`，只认未压缩 `Image`
- defconfig 用 `iflytek_iclass-c8pro_defconfig` 的 SoC 部分，**不要**用 `sprd_udx710_defconfig`

打包成 boot.img（工具在 `ud710-artifacts/userspace/` 与 `ud710-docs/` 说明中）：

```bash
python pack_v19.py  --image Image --out "iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 boot.img"
python verify_ud710_boot.py "iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 boot.img" Image
```

---

## 当前状态（2026-12-13）

### 已解决
1. **内核 dma-buf 导入**：5.15 的 `sprd_gem_prime_import` 改为自定义实现（日志 + ION 兜底）。
   `DRM_IOCTL_PRIME_FD_TO_HANDLE` 由 `EINVAL` 变为成功；`could not create drm fb` 由 7 次降为 **0**。
   代码见 `.github/kernel/v60_fixes.py` 的 `fix_prime_import()`。
2. **自研 HWC 的 DRM 初始化**：`drm_ready=1`，可建 dumb buffer、`SETCRTC`、把 plane 挂到 CRTC。
3. **背光**：在 HWC `open()` 内设置成功，且不触发内核 panic。
4. **U-Boot 永不进 recovery**（`boot-recovery` 字面量改写 + Key B RSA2048-PSS 重签）。

### 未解决（唯一阻断点）
SurfaceFlinger 启动时存在互斥路径：

| hotplug 投递方式 | 结果 |
|---|---|
| 同步（`registerCallback` 内） | 满足 `LOG_ALWAYS_FATAL_IF(!mHwc->isConnected(0))`，但重入导致 `FramebufferSurface` 构造崩（`fault addr 0xc`） |
| 异步 | 不崩，但上述断言触发 abort（`SurfaceFlinger::init()+2088`） |

已定位的系统侧补丁（需改 `libsurfaceflinger.so`，属 system 分区，不在本仓库）：

```
虚拟地址 0xa6ce4 : tbz w0, #0, 0xa70e8  →  NOP (1f2003d5)
文件偏移         : 0x8ace4  （.text: vaddr 0x607b0 / file off 0x447b0）
```

---

## 硬件要点（X2Pro C1）

- SoC：UNISOC UD710-AB（C1 批次），8× Cortex-A55，PowerVR GM9446
- 面板：`tv105wum`，**1200×1920**，DSI 4 lane，`clock=153600`（DTB 节点见 `ud710-docs/` 与 `.github/kernel/lcd_tv105wum_mipi_hd.dtsi`）
- DRM 拓扑：`connector 94 (DSI-1) → encoder 93 → crtc 87`
- 触摸：elan（`elan_ts`），UART 调试口：CH340 / COM20 / 115200 8N1

---

## 致谢

- 上游内核树：[`Evarentha/android_kernel_iflytek_iclass_c8pro_5.15`](https://github.com/Evarentha/android_kernel_iflytek_iclass_c8pro_5.15)
- 移植、显示链路、编译流：[`@tianzi5555`](https://github.com/tianzi5555)
