# 如何用 GitHub Actions 编译这份 5.15 内核

> 适用：iFLYTEK CB-X2 / UNISOC UD710-AB / Android 9
> 目标产物：`Image`（未压缩内核），再本地打包成 `boot.img`

本目录 `05_源码与编译流/.github/` 就是**完整可用的编译流**，不需要改代码即可跑通。

---

## 0. 目录里给了什么

```
05_源码与编译流/
├─ .github/
│  ├─ workflows/ud710_kernel.yml      ← 唯一的 workflow（编译全流程）
│  └─ kernel/                         ← 全部补丁脚本（v40 ~ v60，按顺序执行）
│     ├─ v40_diag.py … v60_fixes.py
│     ├─ diag_profile                 ← 单行文本：kfence / none / kasan
│     └─ lcd_tv105wum_mipi_hd.dtsi    ← CB-X2 面板节点
└─ tools/                             ← 本地打包/验签/签名工具（不在 CI 里跑）
   ├─ pack_v19.py                     ← Image → boot.img（含 AVB hash footer）
   ├─ verify_ud710_boot.py            ← 独立验签（必须跑）
   ├─ v45_sign.py / v62_sign.py       ← vendor / vbmeta 重签
   ├─ embed_vendor_file.py           ← 往镜像里等长替换文件
   └─ so_extract.py / ext4read.py    ← 从镜像里抽文件
```

> **注意**：本目录**不含**任何"往我们自己的仓库推送"的脚本或 token。
> `git push` 那一套属于个人环境，不要带给别人。

---

## 1. 建自己的仓库并上传

1. 在 GitHub 新建一个仓库（私有/公开都行，建议私有）。
2. 把 `05_源码与编译流/.github/` 整个目录放到仓库根目录
   （最终结构：`<repo>/.github/workflows/ud710_kernel.yml`）。
3. 提交并推送：

```bash
git init
git add .github
git commit -m "UD710 5.15 kernel build flow"
git remote add origin https://github.com/<你的账号>/<仓库>.git
git push -u origin main
```

**源码本身不用上传**：workflow 第 48 行会自己去 clone 上游

```
https://github.com/Evarentha/android_kernel_iflytek_iclass_c8pro_5.15.git
```

如果你想用本目录里那份已 patched 一致的树（`01_内核源码/linux-5.15`，76,781 文件，约 1.1 GB），
把它推到仓库里也可以，但需要把 workflow 里的 `git clone` 换成 `actions/checkout`，
并注意 GitHub 单文件 100 MB / 仓库建议 1 GB 的限制 —— **不推荐**，用上游 clone 最省事。

---

## 2. 触发编译

推送后自动触发（workflow 的 `on.push.paths` 命中 `.github/**`）。

也可以在网页上手动触发：**Actions → UD710-5.15-Kernel → Run workflow**。

编译机：`ubuntu-22.04`，工具链 `aarch64-linux-gnu-gcc 11.4`。

关键点（workflow 里已处理，改的时候别破坏）：

- **defconfig** 用 `iflytek_iclass-c8pro_defconfig`（18 KB / 715 行），
  **不要**用 `sprd_udx710_defconfig`（187 KB、调试项全开，会在本机上出问题）；
- 补丁脚本按顺序执行：`v40_diag → v43_boot_fixes → v49_quiet_logs → v51 → v52 → v53 → v55 → v57 → v60`，
  其中 **`v60_fixes.py` 里的 `fix_prime_import()` 就是 dma-buf 导入修复**（没有它屏幕不可能亮）；
- 每个补丁后面有 `grep -q` 闸门，补丁没生效会直接失败，不会产出坏镜像；
- **不要**加 `DEBUG_KERNEL` / `KGDB` / `DEBUG_INFO`（会打乱 probe 顺序，PMIC/eMMC 全挂）；
- **不要**关 `SPRD_SYSDUMP`（`sipc.c` 会引用不到，链接失败）；
- Android 9 阶段 `ANDROID_BINDERFS=n`。

---

## 3. 拿到产物

编译成功后，workflow 会建一个 **Release**（tag 形如 `kbuild-<commit前12位>`），
里面有两个文件：

| 文件 | 说明 |
|---|---|
| `Image` | 未压缩 ARM64 内核，约 30,617,608 B |
| `System.map` | 符号表 |

**硬约束：`Image` 必须 ≤ 36,300,000 B**（boot 分区 36,700,160 − 头 2,048 − ramdisk 300,736 − AVB 尾 4,096）。
超了就得裁配置。**绝对不能**用 `Image.gz`，U-Boot 里写死了 `IH_COMP_NONE`。

---

## 4. 本地打包成 boot.img

```bash
python tools/pack_v19.py  --image Image --out "iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 boot.img"
python tools/verify_ud710_boot.py "iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 boot.img" Image
```

`pack_v19.py` 用原厂 boot 头 + `avbtool add_hash_footer` 签名，末尾自检会打印
`=== boot_v19 校验全部通过, 可直刷 ===`。

`verify_ud710_boot.py` 是**独立**验签（分区大小、header、ramdisk、AVB 公钥/SHA-256/RSA4096），
期望输出：

```
OK: CB-X2 boot; exact kernel (...), factory header and sections, AVB SHA-256 (...) and RSA4096 signature
```

> `avbtool info_image` **不等于**验签，必须跑 `verify_ud710_boot.py`。

---

## 5. 刷机

只刷对应分区即可（设备已解锁，AVB 不强制）：

| 分区 | 用哪个文件 |
|---|---|
| boot | 上面打包出来的 `… 5.15 boot.img` |
| vendor | `06_镜像产物/iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 vendor.img` |
| system | `06_镜像产物/iFLYTEK-LEAKiNG 天子 X2P UD710 5.15 system.img` |
| miscdata | 出现 `read_boot_flag(): not a magic number` 时刷 `… miscdata.img` |
| misc | 卡 recovery 时刷 `… misc.img` |

---

## 6. 常见失败与判据

| 现象 | 原因 |
|---|---|
| 补丁步骤 `[FAIL] count(old)=…` | 上游树变了，脚本里的锚点对不上 → 手动改 `v60_fixes.py` 等脚本里的锚点 |
| `Image` 超过 36.3 MB | 配置里开了调试项（KASAN/KFENCE/DEBUG_INFO） |
| 编译通过但不开机 | 少了 `v60_fixes.py`（ION / prime import）或 defconfig 用错 |
| 开机 `enter boot mode 1` / `not a magic number` | miscdata 里启动标志被污染 → 刷 `… miscdata.img` |
| 能进系统但黑屏 | 那是 HWC/显示链路问题，不在内核编译流程里（见根目录 `README.md` 的结论） |

---

## 7. 补丁放在哪、怎么加自己的

- 新加一个补丁：在 `.github/kernel/` 下新建 `vNN_xxx.py`，
  写法照抄 `v60_fixes.py`（`replace_once(path, old, new, label)`，幂等：第二遍必须 `[SKIP]`）。
- 在 `ud710_kernel.yml` 里按顺序加一行 `python3 .github/kernel/vNN_xxx.py linux`。
- 建议同时把这次补丁留下的**标记字符串**（例如 `UD710v61:`）加进 workflow 的 `grep -q` 闸门，
  这样补丁没打上会直接失败，而不是悄悄产出一个坏内核。

**推送补丁**就是普通的 git 提交：

```bash
git add .github/kernel/vNN_xxx.py .github/workflows/ud710_kernel.yml
git commit -m "vNN: 说明"
git push
```

推送后 Actions 自动重新编译，流程同上第 2~4 步。
