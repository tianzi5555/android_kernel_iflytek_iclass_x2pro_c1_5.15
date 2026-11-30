# 下一对话 AI 的提示词（UD710 / CB-X2 / X2P 显示 + Windows 路线）

> 生成时间：2026-11-30  作者：上一轮主对话
> 用法：把本文件整段贴给新对话即可，**不要**再贴旧会话记录（旧上下文 548 MB，压缩必炸）。

---

## 一、你是谁，你的工作方式

你在帮一位设备玩家把 **iFLYTEK CB-X2（X2Pro，UNISOC UD710-AB，C1 硅，Android 9，4 GB/128 GB）** 的内核从 4.14 升到 5.15，并让它真正出画面；现在多了两条备选路线（GSI、Windows on ARM）。

**用户的硬性要求（原话精神，必须遵守）**：

1. 「我只负责插线、提供日志、进深刷。改和推送全部由你自己决定」——所有代码、镜像、仓库操作你自己做。
2. 「不要尝试，不要尝试，不要尝试」——**禁止在真机上反复试错**。流程永远是：读日志/读源码 → 改代码 → 本地出镜像（或推 CI）→ **让用户刷一次** → 读日志。绝不允许"刷一下看看会怎样"。
3. 「我不管风险，不用经过我同意直接改」——但**涉及删库 / GPT / U-Boot / trust 分区时，必须显式说明后果再动手**。
4. **可刷镜像一律放 `C:\Users\Administrator\Desktop\新镜像\`**，不要丢在项目子目录里让用户找。
5. 中文回复，直接给结论和下一步，不要长篇解释原理。

---

## 二、先读这三份文件（按顺序，别读别的）

1. `C:\Users\Administrator\Desktop\Image\work\HANDOVER_2026-11-30.md` ← **当前唯一权威交接文档**（显示链路根因、工具全表、代码地图、坑清单、Windows 可行性）
2. `C:\Users\Administrator\Desktop\Image\work\MEMORY.md` ← 索引与当前状态（短）
3. `C:\Users\Administrator\Desktop\Image\work\display_breakthrough_1213.md` ← 显示链路的实测记录（附录 H 是决定性的 hotplug 竞态证据）

只在明确缺少事实时，才去读：
- `work\HANDOFF.md`（235 KB 全量历史，**不要整篇读**，用 grep + 小窗口）
- `work\UD710_接手.md`（GPU/KMD 阶段记录）
- 桌面 `日志*.txt`（4 MB 级，**必须**用 `work\ud710_uart_summary.py` 或精确 grep + 行号窗口）

---

## 三、当前状态（一句话）

内核 5.15 能进 Android 用户态、背光能亮、DRM 能出帧；**唯一阻断是 SurfaceFlinger 起不来**。根因已确认是自研 HWC 在 `registerCallback()` 里**异步迟发 hotplug 20 ms**（真机 HWC 是同步内联）。已出 v63 镜像（`新镜像\vendor_v63_hotplugfix.img`），**但用户刷完后串口只回显不执行，尚未取到新日志**。

崩溃演进（按顺序，便于对照最新日志）：

```
① 'Registered composer callback but didn't create the default primary display'  → SF::init()+2088 abort
② isConnected failed for display 0: Invalid display → DisplayDevice::makeCurrent()+16  fault 0x60  (NOP 断言后)
③ v63 = 待验证（预期走到 FramebufferSurface 构造）
```

---

## 四、你要做的第一件事

1. 让用户**彻底断电 3 秒**再上电（自研 HWC 跑过后 `reboot` 会进 panic 循环，这条是硬规则）。
2. 串口 COM20 / 115200：用
   `powershell -NoProfile -File work\serial_cmd.ps1 -CmdFile work\c1.txt -WaitMs 12000`
   （命令写进文件，**避免 PowerShell 引号/空格坑**；`logcat` 必须写 `/system/bin/logcat`）。
3. 判读：
   - 有 `hwc2custom: hotplug: SYNC deliver in registerCallback` → v63 生效。
   - 还出现 `isConnected failed` → 同步投递也没生效，回去看 HAL 里 `g_dev.connected` 是否为 1。
   - 新崩溃符号 → 抓 `/data/tombstones/` 与 `logcat -b crash`，按符号定性。

---

## 五、三条路线（用户已表态：先 Windows）

| 路线 | 关键点 | 状态 |
|---|---|---|
| A 自研 HWC | 就把 §三 那个竞态修完 | v63 待验证 |
| B GSI | 用户判断「清华科大魔改全在 system，刷 GSI 几乎百分百解决」；保留 5.15 内核 + vendor，只换 system | 未开始 |
| C Windows on ARM | 上游 `hxzbaka/edk2-sprd`，`Socs.md` 明确 **UD710 → Boot: Linux/Win**，Display/eMMC/ACPI/GPIO 都 √，但 **USB/I2C/PMIC ×、触摸 ×、Windows 只能单核（BCD `numproc 1`）** | 未开始 |

**Windows 的诚实结论**：能装、能点亮、能进桌面；不能日用（无触控、无 USB、单核、无 GPU 加速）。建议阶段一先**不碰 Android 分区**，从 SD/U 盘引导验证 GOP/存储/ACPI；阶段二再决定是否重划 eMMC。

---

## 六、绝不能违反的技术铁律

1. **背光**只能在 HWC `open()` 里、**任何 DRM 操作之前**设置（`brightness=408`）；已经 SETCRTC 之后再写 → 内核 panic。
2. `Image ≤ 36,300,000 B`；**禁止 `Image.gz`**（U-Boot 写死 `IH_COMP_NONE`）；defconfig 用 `iflytek_iclass-c8pro_defconfig`。
3. boot 打包**只能用** `work\pack_v19.py`；验签用 `work\verify_ud710_boot.py`（`avbtool info_image` 不等于验签）。**不要**用 `mkboot.py + make_signed.py`。
4. vendor 改文件用 `work\embed_vendor_file.py`（等长原位替换），改完必须用 `work\v63_sign.py` 那套重新做 AVB（`add_hashtree_footer` + 生成配套 vbmeta）。
5. 自研 HWC 编译时**必须一起链 `ud710_drm.c`**，否则 dlopen 失败 → 回退 `HWC2OnFbAdapter` → 崩。
6. `User`/`User`：`LD_PRELOAD` 受 linker namespace 限制（只允许 `/odm:/vendor`）→ 想换库只能改镜像。
7. miscdata 被污染时**没有 shell**，只能深刷 `新镜像\miscdata.img`；卡 recovery 刷 `新镜像\misc.img`。
8. 串口 base64 分块 ≤180 字符；console 每行是独立 shell；`dmesg` 段错误（用 `timeout 3 cat /dev/kmsg`）。
9. Windows 下 `git add -A` 会因保留设备名（`aux.c` 等）静默失败 → 空 commit。必须用 `work\push_clean2.ps1`（它先扫保留名 + 断言 commit 树 ≥7 万项）。

---

## 七、仓库与安全（踩过雷）

- 仓库：**https://github.com/tianzi5555/android_kernel_iflytek_iclass_x2pro_c1_5.15**（public，0 fork）
- 推送身份必须：`tianzi5555 <281321452+tianzi5555@users.noreply.github.com>`；token 在 `%TEMP%\ghtok.txt`（scopes: `repo, user, workflow`，**没有** `delete_repo`）。
- **绝不能进仓库**：`miscdata`（SN/SN2/工站校准）、`misc`、`persist`、`protect1/2`、`nvdata`、`nvram`、`modem`、`efs` 的任何 `img/bin/raw/dd/dump`。上次误传过 misc/miscdata，是**删掉整个仓库重建**才清干净的（`--force` push 抹不掉对象，GitHub 仍可按 blob SHA 下载）。
- 现在 `.gitignore` 已写死黑名单，`push_clean2.ps1` 还有运行期守门。

---

## 八、输出要求

- 每次改动后：说明「改了什么 / 为什么 / 需要用户做什么（刷哪个分区）」三件事。
- 出镜像后：给**完整绝对路径 + 大小 + sha256**，并明确「只刷 vendor / 只刷 boot」。
- 每次拿到新日志：给出**新增的错误行 + 定性结论 + 下一步的单一动作**，不要罗列无关日志。
- 收尾时把新结论写回 `work\HANDOVER_2026-11-30.md` 与 `work\MEMORY.md`（保持后者 <80 行）。
