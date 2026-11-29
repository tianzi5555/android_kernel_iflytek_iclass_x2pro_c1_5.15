# GitHub 协作与推送说明（UD710 项目）

> 本文件写给团队协作使用：如何被加入仓库、如何提交 PR、应当推什么/不推什么。

---

## 0. 我的账号

| 项 | 值 |
|---|---|
| GitHub 用户名 | **`tianzi5555`** |
| 主页 | https://github.com/tianzi5555 |
| 用户 id | `281321452` |

对方添加我时只需要用户名 `tianzi5555`。

---

## 1. 把我加入仓库（对方操作，属"权限"）

### 1.1 仓库合作者（最常用，能推分支/开 PR）
1. 仓库 → `Settings`
2. 左侧 `Collaborators and teams` → `Add people`
3. 输入 `tianzi5555`，选择权限：
   - `Write` —— 可推分支、开 PR（**推荐**）
   - `Maintain` —— 可管理 PR/issue、合并
   - `Admin` —— 仓库管理者级（一般不给）
4. 发送邀请

**我需要做的**：接受邀请。入口：
- GitHub 右上角通知里的 `Accept invitation`，或
- 直接打开 `https://github.com/<org>/<repo>/invitations`

> 不点接受，权限不生效。

### 1.2 组织成员 / 团队（"维护者"身份，比 1.1 正式）
需要**组织 Owner**操作：
1. `Organization → People → Invite member` → 输入 `tianzi5555`
2. `Teams` → 选择团队 → `Add a member` → 加入 `tianzi5555`
3. 给该团队授予目标仓库的 `Write/Maintain`

加入团队后，team 被授权的仓库会自动获得权限。

### 1.3 鸣谢名单（Contributors / Thanks）——不是权限，是仓库内文件
让对方在 `README.md` 增加一段，或新建 `CONTRIBUTORS.md`：

```markdown
## Contributors

- [@tianzi5555](https://github.com/tianzi5555) — 内核 4.14→5.15 移植、显示链路（HWC/DRM）、GitHub Actions 编译流
```

**注意**：GitHub 页面上的 Contributors 图表是**自动按合并进默认分支的 commit 统计**的；
想立刻出现在"感谢名单"，只能由对方手写进 README / CONTRIBUTORS.md。

---

## 2. 推送到对方仓库

### 方案 A：已有写权限（推荐）
```bash
git clone https://github.com/<他们的组织>/<仓库>.git
cd <仓库>
git checkout -b feat/ud710-5.15-kernel

# 复制要提交的内容（示例）
mkdir -p .github
cp -r "<本地>/05_源码与编译流/.github/." .github/
cp "<本地>/教程-用GitHub编译这份5.15内核.md" .

git add .github "教程-用GitHub编译这份5.15内核.md"
git commit -m "feat(kernel): UD710 4.14->5.15 编译流与补丁链（含 dma-buf prime import 修复）"
git push -u origin feat/ud710-5.15-kernel
```
推送后在仓库页面点 `Compare & pull request` 提交 PR。

### 方案 B：没有写权限（标准 Fork 流程）
1. 打开对方仓库 → 右上 `Fork` → 得到 `https://github.com/tianzi5555/<仓库>`
2. `git clone https://github.com/tianzi5555/<仓库>.git`
3. 建分支 → 修改 → commit → `git push -u origin <分支>`
4. 回到**对方的**仓库页面 → `Compare & pull request` → 提交

### 方案 C：补丁形式（对方不允许直接推）
```bash
git format-patch -1 <commit> --stdout > 0001-ud710-5.15-kernel.patch
```
把 `.patch` 发给对方，或作为 PR 附件的 gist 链接。

---

## 3. 推什么 / 不推什么

### 建议提交
| 路径 | 内容 |
|---|---|
| `.github/workflows/ud710_kernel.yml` | 完整编译流 |
| `.github/kernel/v40_diag.py` … `v60_fixes.py` | 内核补丁链（**`v60_fixes.py` 含 dma-buf prime import 修复**） |
| `.github/kernel/diag_profile`、`lcd_tv105wum_mipi_hd.dtsi` | 诊断档位开关、CB-X2 面板节点 |
| `教程-用GitHub编译这份5.15内核.md` | 从建仓库到产出 boot.img 的完整教程 |
| `MANIFEST.txt` | 产物 SHA256 清单 |

### 不要提交
| 内容 | 原因 |
|---|---|
| `06_镜像产物/`（约 4.8 GB，`system.img` 3 GB） | GitHub 单文件上限 100 MB；Release 单文件上限 2 GB |
| `01_内核源码/`（1.1 GB、7.6 万文件） | 体积过大；workflow 会自动 `git clone` 上游 |
| 任何 token / 私钥 / `ghtok.txt` | 安全 |

`.gitignore` 建议：
```gitignore
06_镜像产物/
01_内核源码/
*.img
*.bin
*.log
ghtok.txt
```

镜像分发方式：网盘 / 对象存储 / 分卷压缩；或让对方按教程自己编译。

---

## 4. 提交时的注意事项（代码层面）

1. **不要**把 `DEBUG_KERNEL` / `KGDB` / `DEBUG_INFO` 加进 workflow（会打乱 probe 顺序，PMIC/eMMC 全挂）。
2. **不要**关 `SPRD_SYSDUMP`（`sipc.c` 引用不到，链接失败）。
3. Android 9 阶段保持 `ANDROID_BINDERFS=n`。
4. defconfig 必须是 `iflytek_iclass-c8pro_defconfig`，不要用 `sprd_udx710_defconfig`。
5. 新增补丁要幂等（第二遍执行应输出 `[SKIP]`），并在 workflow 里加对应的 `grep -q` 闸门。
6. `Image` 必须 ≤ 36,300,000 B；**禁止** `Image.gz`（U-Boot 写死 `IH_COMP_NONE`）。

---

## 5. 可直接发给团队的说明（复制粘贴）

```
你好，我这边完成了 iFLYTEK CB-X2（UNISOC UD710-AB, Android 9）内核从 4.14 到 5.15 的移植，
包含完整的 GitHub Actions 编译流与补丁链。

我的 GitHub 账号：tianzi5555  (https://github.com/tianzi5555)

需要帮忙三件事：
1) 把我加为该仓库的 Collaborator（Write 或 Maintain），
   路径：Settings → Collaborators and teams → Add people → 输入 tianzi5555
   我会点接受邀请。
2) 如果可以，把我加入对应 Team（开发者/维护者），方便长期维护。
3) 在 README 或 CONTRIBUTORS.md 的鸣谢名单里加上：
   - @tianzi5555 — 内核 4.14→5.15 移植、显示链路（HWC/DRM）、CI 编译流

我将以 PR 形式提交（镜像文件太大不放进仓库）：
- .github/workflows/ud710_kernel.yml      完整编译流（ubuntu-22.04 + aarch64-linux-gnu-gcc 11.4）
- .github/kernel/v40~v60_*.py             内核补丁链（含 dma-buf prime import 修复）
- 教程-用GitHub编译这份5.15内核.md         建仓库→推补丁→CI 编译→打包签名的完整步骤

产物：Image ≈ 30,617,608 B（硬上限 36,300,000 B），
本地 pack_v19.py 打包 + verify_ud710_boot.py 独立验签，得到 boot.img。
```
