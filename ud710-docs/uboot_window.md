# uboot.img — 启动标志 / 时间窗 定位报告（只读分析，未改镜像）

镜像 `C:\Users\Administrator\Desktop\Image\uboot.img`（1 MiB，**未修改**）
DHTB@0，头 0x200，`data_size=0x90D10`，payload = 0x200..0x90F10，SIMGHDR@0x90F10。
分析脚本：`work\audit_img\scan_refs.py`、`work\audit_img\a64dis.py`（capstone 5.0.7 可用）。

---

## 1. payload 是否压缩

**未压缩，就是裸 AArch64 代码。** 证据：

| 文件偏移 | 字节 | 解释 |
|---|---|---|
| 0x200 | `0a 00 00 14` | `b #0x228`（跳过 0x28 字节镜像头） |
| 0x204 | `1f 20 03 d5` | `nop` |
| 0x208 | `00 00 00 9f` `00000000` | 非指令，镜像头数据 |
| 0x210 | `f8 04 09 00 …` | u64 0x904F8（约等于 payload 内数据末尾） |
| 0x218 | `f8 d8 09 00 …` | u64 0x9D8F8 |
| 0x220 | `00 60 26 00 …` | u64 0x266000 |
| 0x228 | `c0 3e 00 10` `41 42 38 d5` | `adr x0,…` + `mrs x1,…` ← **真实代码入口** |

无 gzip(1f 8b)/LZMA(5d 00 00)/zstd 头；0x228 起立即是合法 A64 指令流。
**入口偏移 = 文件 0x228（payload +0x28）。**

地址约定（已用 5291 个 ADRP+ADD 对投票验证，一致率 53%）：
`VA = BASE + (fileoff − 0x200)`，BASE 页对齐；**字符串/字面量寻址与文件偏移严格线性 1:1**。
因此下表中"引用点"= payload 相对地址；**文件偏移 = 该值 + 0x200**。

---

## 2. 关键字符串 → 引用点

| 字符串 | 字符串文件偏移 | 引用点文件偏移 |
|---|---|---|
| `read_boot_flag`（__func__） | 0x67680 | 0x25E2C, 0x25E94, 0x25ECC |
| `miscdata_boot_flag`（__func__） | 0x67610 | 0x25E10 |
| `set_miscdata_boot_flag`（__func__） | 0x67640 | 0x25E78 |
| `…is not a magic number!` | 0x77B8F | 0x25EDC |
| `enter boot mode %d` | 0x6F0F2 | 0x6308 |
| `check_reboot_mode:get raw rst_mode…` | 0x796A7 | 0x2A614 |
| `is_7s_reset 0x%x, systemdump 0x%x` | 0x796E8 | 0x2A724 |
| `power on src = 0x%.8x` | 0x7970B | 0x2A91C |
| `powerdown wait key` | 0x7972C | （内联，无独立 ADRP 点；见 0x2A75C 轮询环） |
| `hw watchdog int raw status 0x%x` | 0x7A5A2 | 0x32224 |
| `Hit any key to stop autoboot: %2d` | 0x6E71C | **0x4C14** |

`Error!read_boot_flag(): … not a magic number!` 与 `enter boot mode 1`、`is_bat_low vbat_vol`、
`(sprd_dump)` **均不在 uboot.img 内**（`enter boot mode %d` 是格式化串，串口看到的是运行时展开；
`Error!…`/`is_bat_low`/`sprd_dump` 属于 SML/其他镜像，本镜像 no hit）。

**`read_boot_flag` 实体 = 文件 0x25DCC–0x25F44**：读 miscdata → `(w0 & 0xFFFFFF00) == 0x53464D00`
校验魔数 → 取低 8 位 `flag` → `flag-1 <= 0x15` 查表 `0x682E0`（stride 0xC：`{u32, mode, arg}`）
→ `mode==0x10` 走 `bl 0x1E6A4`，`mode==0x13` 走 `bl 0x1E6FC`。

---

## 3. 「7 秒窗口」/ 时间窗候选常量

### 关键结论（推翻假设）
**`is_7s_reset` 不是软件计时器，是硬件锁存状态位，无法"拉长"。**
`bl 0x2B52C` 实体（文件 0x2B52C–0x2B53C）只有 4 条：
```
adrp x0, #0x1EF000 ; add x0,x0,#0x724 ; ldr w0,[x0] ; and w0,w0,#0x1000 ; ret
```
即 `AON_rst_status & (1<<12)`。该缓存值取自 **PMIC/AON 寄存器 0x32121BB8**
（写缓存在文件 0x2B584–0x2B594，`ldr w0,[0x32121BB8]` → `str [0x1EF724]`）。
`systemdump`（0x2B540）= `(val & 0x1080) == 0x1000`。
→ 7 秒是**电源键长按 7s 由 PMIC 硬件复位并置位 bit12**，U-Boot 只是读它做重启原因分类。
软件侧改这个位没有意义（改 0x2B538 的 `and w0,#0x1000` 只会伪造"我是不是 7s 复位"）。

### 真正的、可拉长的"启动时间窗"= `abortboot()`（文件 0x4BE0–0x4C9C）
默认环境里 **`bootdelay=0`** → 窗口长度其实是 **0 秒**，所以平时根本不停、串口看不到提示。
这就是"启动标志时间窗"在软件里的落点。

**已核实：默认 env 就是实际生效值**，不会被运行时覆盖 —— 全文 `saveenv` 出现 0 次、
`Saving Environment` 0 次，只有 `Using default environment`(0x72CB6 附近，出自
`common/env_common.c`) 与 `env_import`(0x669CB 符号表)。即 saveenv 未编入，
env 恒为编译期默认串 → **改 0x687FE 一个字节即生效**。
（注：`work\audit_img\uboot-img.md` 曾判定"必被运行时覆盖"，那是针对 bootargs/mtdparts 的推测；
本报告以 `saveenv` 缺失为准。另 `work\audit_img\uboot_sign_report.md` 记录过一次
`bootdelay=5` 尝试，失败原因是当时签名未做对，而非 env 被覆盖。）

| # | 文件偏移 | 原始字节 | 含义 | 建议改为 | 理由 / 风险 |
|---|---|---|---|---|---|
| **P1** | **0x0687FE** | `30` (`'0'`) | 默认环境串 `bootdelay=0`（串在 0x687F4） | `37` (`'7'`) 或 `39`(`'9'`) | **首选**。单字节改默认 env → 变 7s 窗口，串口立刻出现 `Hit any key to stop autoboot: 7`，等于自带调试输出。**风险**：若 nv/misc 里存了已保存 env 会覆盖默认值；此改动只对 env 无效/首次启动生效。 |
| **P2** | **0x004C74** | `1F 9C 0F F1` (`0xF10F9C1F` = `cmp x0,#0x3e7`) | abortboot 里"1 个倒计时秒 = 1000 tick"的判定 | `1F 3C 1F F1`(`cmp x0,#0x7cf`→每格2s) 或 `1F FC 3F F1`(`cmp x0,#0xfff`→每格≈4.1s) | 不改 env 也能把墙钟窗口放大 2×/4×（有效总时长 = bootdelay × 该常量）。**风险**：屏幕/串口显示的秒数与实际不符；`#0xFFF` 是 12 位立即数上限，不能再大，要更大只能改 P1。 |
| **P3** | 0x004C64 | `00 E2 84 D2` (`0xD284E200`=`mov x0,#0x2710`) | 轮询按键间隔 10000 µs = 10 ms | `0x1388`(5 ms) → `00 71 82 D2` | 仅提高按键采样灵敏度，**不改变窗口长度**；缩短会略微增加功耗。 |
| — | 0x02B538 | `00 00 14 12` (`and w0,w0,#0x1000`) | is_7s_reset 判定位 | 不建议改 | 改了只是伪造重启原因，不产生时间窗。 |
| — | 0x004C7C | `73 06 00 51` (`sub w19,w19,#1`) | 倒计时递减 | 不建议改 | 改成 `#0` 会死循环（窗口无穷大但无法退出），仅调试级危险操作。 |

`abortboot` 反汇编要点（证明上述语义）：
```
0x4C00 ldr w19,[0x9E02C]        ; bootdelay（来自 env）
0x4C0C cbz x21, out             ; abort 指针为空直接返回
0x4C14 printf("Hit any key to stop autoboot: %2d", w19)
0x4C30 循环头: tbnz w20,#0 -> out ; cmp w19,wzr ; b.le out
0x4C3C get_timer(0) -> x23      ; 起点
0x4C64 udelay(0x2710)           ; 10 ms
0x4C6C get_timer(0)
0x4C74 cmp x0,#0x3e7 ; b.ls     ; 未满 ~1s 继续采样
0x4C7C sub w19,w19,#1           ; 满 1s，秒数 -1，重打提示
```

### 其它已排除的候选
- `msleep/udelay` 实体 = **文件 0x59868**（104 个调用点，常量集 {1,3,5,10,20,50,100,200,300,**1000,2000,3000,10000**} → 单位 ms）；配套 0x598B0 为 µs 版。全镜像扫描后**没有**任何"带超时上限"的等待环使用 7/7000。
- AON/PMIC 寄存器簇集中在 `0x32121000`(113 处)、`0x32120000`(97)、`0x32280000`(123)、`0x32240000`(33)、`0x32410000`、`0x32315000`；`0x4001/0x4002/0x4004/0x4005` 各 1–2 处（GPIO/eFuse）。**未发现 0x32xxxxxx 的 timer/RTC 差值比较**。
- 0x2A900（`power on src` 所在）有 `0x32121BD0` bit15 的无上限轮询环（0x2A75C），打印 `powerdown wait key`；**无超时，不需要拉长**。
- `check_reboot_mode` 里对 `0x32121BEC` 做 `cmp w0,#0x55`（0x2A5A4）、写 `0x32121BE8/0x32121BE4`、`0x32121BAC/0x32121BB0` —— 属 PMIC 复位原因清除，非时间窗。

---

## 4. 能否反汇编

**能。capstone 5.0.7 已安装**，`Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)` 全程可用，
`work\audit_img\a64dis.py` 可直接出任意区间的上下文反汇编。

### 调试代码注入点（若需要加 printf）
文件 **0x364–0x9FF = 1692 字节连续全零**，位于代码入口（0x228）之后、异常向量表（0xA00）之前，
**全镜像分支扫描确认无任何 b/bl/b.cond/cbz/tbz 跳入**，是可执行区内的安全 code cave。
示例：把 0x4C30 的 `tbnz w20,#0`(`0x37000214`) 换成 `bl 0x364` = 字 `0x97FFEDCD`（小端 `CD ED FF 97`），
桩内做 `stp/printf(...)/ldp/ret`，再回跳 0x4C34。
**风险**：该 cave 紧邻向量表，务必确认注入长度 < 0x69C 且不越过 0xA00；改动字节数多，重签前建议先算好 DHTB `data_hash`。

---

## 5. splash / logo 相关引用点（仅清单，未改）

| 字符串 | 字符串偏移 | 引用点文件偏移 |
|---|---|---|
| `splashimage` | 0x72600（命令表 `extract\|splashimage\|lcd`） | 0xD6F8, 0x10244, 0x2C534 |
| `splashimage addr is 0x%p, fb size is 0x%x` | 0x79ACF | 0x2C5A0 |
| `splashimage addr is NULL` / `failed to alloc bmp space` | 0x79AB5 | 0x2C560 |
| `logo` / `failed to read logo partition:%s` | 0x751ED | — |
| `lowbatterylogo` / `power key pressed show chg logo` / `splash lowbatterylogo failed!!!` | 0x7BA08…0x7BA4F | — |
| `bmp`（驱动/命令集） | 0x67568, 0x72610, 0x79A12, 0x79A1F | 0x2C214, 0x2C254, 0x2C294, 0x2C2DC, 0x2C31C, 0x2C358, 0xDB18, 0x2C340, 0x2C368 |

`0x9d000000` 作为**立即数不存在**（`b'\x00\x00\x00\x9d'` 仅 9 处，均为打包字符串/表数据，非 framebuffer 基址）。
`bootlogo` / `LOGO` 大写串 **不存在**。

---

## 6. 生效流程（必须）

1. 用 `work\audit_img\patch_window.py`（或手工 `edit`）只改上表字节。
2. **必须重签**：`python work\sign_uboot_dhtb.py`（RSA-2048 PSS），重新生成 DHTB `data_hash`(0x08) 与 SIMGHDR 签名。
3. 刷入后用串口验证 `Hit any key to stop autoboot:` 是否出现。

> 本次分析全程只读：`uboot.img` 未写入；仅新建 `work\audit_img\` 下的脚本与报告。
