# UD710-Kernel-CBX2

为 **科大讯飞 CB-X2（iFLYTEK AIPad）** 编译 Linux 5.15.178 内核。

## 为什么需要这个

设备原厂内核是 **4.14.98**，实测 `/proc/config.gz` 中：

```
# CONFIG_ANDROID_BINDERFS    ← 缺失
# CONFIG_PSI                 ← 缺失
```

这两个是 Android 10 起**必需**的编译期内核选项，缺失导致系统天花板被锁死在 **Android 9**。

本仓库使用社区维护的 `Evarentha/android_kernel_iflytek_iclass_c8pro_5.15`
（面向同为 **UD710-AB** 的 iFLYTEK iClass C8Pro），其 `sprd_udx710_defconfig` 已开启：

```
CONFIG_ANDROID_BINDERFS=y
CONFIG_PSI=y
CONFIG_CGROUP_BPF=y
CONFIG_BPF_SYSCALL=y
```

内核树中已有本机板级文件 `arch/arm64/boot/dts/sprd/ud710-2h10.dts`，
`compatible = "sprd,ud710_2h10"` 与本机 `androidboot.hardware=ud710_2h10` 完全一致。

## 设备信息

| 项目 | 值 |
|---|---|
| 型号 | CB-X2 / AIPad |
| SoC | UNISOC UD710-AB（4×A55 + 4×A75） |
| GPU | Imagination PowerVR Rogue |
| 内存/存储 | 4 GB / 128 GB |
| 屏幕 | 10.5" 1200×1920 MIPI-DSI，4-lane，RGB888，153.6 MHz |
| 触摸 | ELAN（i2c3 @0x10） |
| 原厂系统 | Android 9（API 28） |
| 原厂内核 | 4.14.98 非 GKI |
| Bootloader | 已解锁（verifiedbootstate=orange） |

## 面板还原

原厂 `dtb.img` 是 SPRD 容器格式（magic `SPRD`），内含 1 个 DTB。
用 `Evarentha/unpack-sprd-dtb-python3` 解包后反编译，得到面板节点：

```
lcds {
    lcd_tv105wum_mipi_hd {
        sprd,dsi-work-mode = <1>;
        sprd,dsi-lane-number = <4>;
        sprd,dsi-color-format = "rgb888";
        display-timings {
            timing0 {
                clock-frequency = <153600000>;
                hactive  = <1200>;
                vactive  = <1920>;
                hback-porch  = <80>;
                hfront-porch = <60>;
                hsync-len    = <24>;
                vback-porch  = <20>;
                vfront-porch = <30>;
                vsync-len    = <4>;
            };
        };
    };
};
```

`.github/kernel/lcd_tv105wum_mipi_hd.dtsi` 即由该节点还原，
参数与本机 cmdline `lcd_size=1920x1200 pixel_clock=153600000` 完全吻合。

## 构建

推送到 `main` 或手动触发 `UD710-5.15-Kernel` workflow 即可。

产物（artifact `ud710-5.15-cbx2`）：

- `Image` / `Image.gz` — 内核
- `ud710-2h10.dtb` — 设备树（含 CB-X2 面板）
- `ud710-2h10-overlay.dtbo` — 板级 overlay
- `.config`、`System.map`

## 后续

1. **M1**：把 `Image` 换进原厂 `boot.img`，刷 boot + dtb，用 ADB 探活验证能否启动
2. **M2**：重建 `vendor.img`（补齐 5.15 的外部模块：摄像头/WiFi/NPU，需匹配 CRC）
3. **M3**：Android 15（LineageOS 22.1 参照 `lineageos-on-jingpad`）或澎湃

## 风险与回滚

- 设备已有**完整分区级备份**（45 个镜像，含 SHA256 校验清单）
- 深刷工具齐全：`spd_dump.exe` + FDL1(`0x5500_ud710`) + FDL2(`0x9efffe00_ud710`) + `pgpt.bin` + 分区表 XML
- Bootloader 已解锁，AVB 为 orange 放行状态，boot 分区可直接刷入，**不需要展讯签名**
