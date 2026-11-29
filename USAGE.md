# skillmgr 使用说明

跨设备 Agent Skill 管理工具 — 一次编写，多端同步。

> 此手册中的 push / pull / report 流程适用于你自己的私有数据仓库。公共工具仓库默认忽略 `skills/` 和设备报告；私有同步副本需按 README 调整忽略规则。首次本机安装请从 [README](README.md#快速开始) 开始。

---

## 目录

- [核心概念](#核心概念)
- [初始安装](#初始安装)
- [首次同步与上报](#首次同步与上报)
- [日常操作](#日常操作)
  - [新增 Skill](#新增-skill)
  - [更新 Skill](#更新-skill)
  - [上游更新源（可选 source）](#上游更新源可选-source)
  - [删除 Skill](#删除-skill)
  - [从 GitHub 获取指定 Skill](#从-github-获取指定-skill)
  - [部署 Skill 到 Agent](#部署-skill-到-agent)
  - [以 Agent 为视角管理](#以-agent-为视角管理)
  - [待确认、冲突与设备副本处理](#待确认冲突与设备副本处理)
  - [查看状态](#查看状态)
- [Web Dashboard 操作](#web-dashboard-操作)
- [多设备协作流程](#多设备协作流程)
- [完整命令参考](#完整命令参考)

---

## 核心概念

```
GitHub 仓库（中心仓库）
    │
    │  push / pull
    │
本地 skills/ 目录（skill 存储）
    │
    │  deploy
    │
各 Agent 的 skill 目录（qoder / claude / trae / zcode / dsh / antigravity ...）
```

| 概念 | 说明 |
|------|------|
| **中心仓库** | 本地 `skills/` 目录，通过 Git 与 GitHub 同步，所有设备共享 |
| **Agent** | 你电脑上安装的 AI 助手（qoder、claude、trae、zcode、dsh、antigravity 等） |
| **Skill** | 一个 markdown 文件，教 Agent 如何完成某个任务 |
| **Deploy** | 把 skill 从本地池复制到指定 Agent 的目录里（用户自由选择） |
| **Report** | 上报本设备各 Agent 装了哪些 skill，让其他设备能看到 |
| **Scan** | 扫描本机所有 Agent 目录，把已有 skill（含附加文件）导入中心仓库 |

> **数据流向与安全保护说明**：skill 同步以 `skills/` 中心仓库为权威源，并在本机 `.skillmgr/deploy-state/<agent>.json`（已 gitignore）记录部署基线。
>
> - **Deploy（部署）**：`skills/` → Agent 目录。复制 `SKILL.md` 及受管附加文件，**自动保护目标端私有文件与运行依赖**（`.env` / `.env.*`、`skill.yaml` 中的 `preserve` 规则、skill 目录内 `.gitignore`、`node_modules`、`.venv`、符号链接 / Windows Directory Junction），绝不覆盖或误删。
> - **Scan（扫描导入）**：Agent 目录 → `skills/`。
>   - **Web 端（推荐）**：采用「只读预览 → 人工勾选 → 确认导入」两步审核，默认全部不勾选；支持预览新 skill 内容与文件清单，并可按 **具体 Agent + skill** 标记「忽略」，屏蔽 Agent 自带内置 skill。
>   - **CLI 端**：新增 skill 整目录导入（自动过滤 `.env`、`node_modules`、`__pycache__` 等）；基于基线的单边本地修改（`modified`）自动回写仓库并保留 `skill.yaml`；双端冲突、待确认或多 Agent 有不同改法时标为 `needs_review` 提示看 Diff 处理，不再静默堆积 `<name>-<device_id>` 副本。
> - **Sync Meta（补全元数据）**：手动丢入 `skills/<name>/` 的 skill 如果缺少 `skill.yaml`，系统会从 `SKILL.md` frontmatter 或目录名自动生成，也可通过 `skillmgr sync-meta` / Dashboard 的 **Sync Meta** 按钮主动触发。

---

## 初始安装

### 第一台设备与新设备

本工具不包含预装 Skill。首次本机使用请按以下步骤安装；跨设备同步请先按 [README](README.md#私人数据与多设备同步) 配置自己的私有数据仓库。

**第 1 步：克隆仓库**

```bash
git clone https://github.com/YOUR_USERNAME/YOUR_PRIVATE_SKILLS_REPO.git
cd YOUR_PRIVATE_SKILLS_REPO
```

**第 2 步：安装工具**

```bash
pip install -e .
```

**第 3 步：配置本设备**

复制示例配置并修改：

```bash
cp config.example.yaml config.yaml
```

编辑 `config.yaml`，填写本设备的信息：

```yaml
# 设备标识 — 每台设备必须唯一
device:
  id: "office-laptop"          # 唯一 ID，不能和其他设备重复
  name: "公司笔记本"            # 显示名称
  type: "terminal"              # terminal（终端）或 server（云服务器）

# 你自己的私有 GitHub 仓库（应与 git remote get-url origin 一致）
repo:
  url: "https://github.com/YOUR_USERNAME/YOUR_PRIVATE_SKILLS_REPO.git"
  branch: "main"

# 本设备的 Agent 配置
# enabled: true 表示启用，skill_path 填该 Agent 在这台电脑上的实际路径
agents:
  qoder:
    enabled: true
    skill_path: "C:\\Users\\你的用户名\\.qoder\\skills"
  claude:
    enabled: true
    skill_path: "C:\\Users\\你的用户名\\.claude\\skills"
  zcode:
    enabled: true
    skill_path: "C:\\Users\\你的用户名\\.zcode\\skills"
  dsh:                          # DeepSeek Harness
    enabled: true
    skill_path: "C:\\Users\\你的用户名\\.dsh\\skills"
  antigravity:                  # Google Antigravity（App/CLI/IDE 共用的全局目录）
    enabled: true
    skill_path: "C:\\Users\\你的用户名\\.gemini\\config\\skills"
  # ... 不用的 Agent 设 enabled: false
```

> **重要**: `config.yaml` 不会被推送到 GitHub（已在 .gitignore 中），每台设备独立配置。

---

## 首次同步与上报

新设备配置好 `config.yaml` 后，执行以下步骤：

> **顺序很重要！** 如果本机 Agent 目录里已经有 skill 文件，必须 **先 scan 再 pull**，
> 否则 pull 下来的远程 skill 可能覆盖本地还没导入的内容。

### 命令行方式

```bash
# 1. 先扫描本机已有的 Agent skill，导入到中心仓库（保护本地已有内容）
skillmgr scan

# 2. 拉取 GitHub 上其他设备推送的 skill（与本地合并）
skillmgr pull

# 3. 部署所有 skill 到本机所有已启用 Agent
skillmgr deploy --all

# 4. 上报本设备安装状态（让其他设备能看到你）
skillmgr report

# 5. 推送到 GitHub（包含新导入的 skill + 设备报告）
skillmgr push
```

### Web Dashboard 方式

```bash
# 启动 Dashboard
skillmgr web --port 8765
# 浏览器打开 http://127.0.0.1:8765
```

然后依次点击：**Scan & Import** → **Pull** → 勾选 Skill + **Deploy Selected** → **Report** → **Push**

---

## 日常操作

### 新增 Skill

#### 方法 1：手动创建（命令行）

```bash
# 创建一个新 skill
skillmgr add my-new-skill

# 会生成：
# skills/my-new-skill/skill.yaml  ← 元数据
# skills/my-new-skill/skill.md    ← 内容（需要你编辑）
```

然后编辑 skill.yaml：

**skill.yaml** — 元数据（`preserve` 与 `source` 均为可选）：
```yaml
name: my-new-skill
description: "这个 skill 的功能描述"
version: 1.0.0
category: 效率工具
tags:
  - coding
preserve:             # 可选：部署清理时保护目标端私有文件（.env* 默认已受保护）
  - config.json
source:               # 可选：绑定 Git 上游更新源；不填则视为本地维护
  type: git
  url: https://github.com/owner/repo
  ref: main
  subdir: skills/my-new-skill
  exclude:
    - /README*
    - /.github/
```

**skill.md** — 写入 skill 内容（markdown 格式）

最后部署 + 推送：
```bash
skillmgr deploy my-new-skill -a qoder -a claude   # 部署到指定 Agent
skillmgr push                                      # 推送到 GitHub
```

#### 方法 2：扫描导入（推荐）

> **Web 端采用两步人工审核**：点 **Scan & Import** 先只读扫描并弹出审核清单（默认不勾选），预览内容或 Diff 后只导入你勾选的项目；不想要的本地/内置 skill 可按 **具体 Agent + skill** 点「忽略 ×」，以后扫描不再提示（折叠区随时可恢复）。
>
> **CLI 端**：`skillmgr scan` 同样会过滤 `.env`、`node_modules`、`__pycache__` 及已忽略的 `(Agent, skill)`，单边修改直接回写仓库，冲突/待确认项提示在 Web Dashboard 查看 Diff 处理。

如果你已经在某个 Agent 里放了一个 skill（含或不含附加文件均可）：

```bash
skillmgr scan          # 自动扫描所有 Agent 目录，发现新 skill 并导入
skillmgr push          # 推送到 GitHub
```

或一步完成：
```bash
skillmgr scan --push   # 扫描 + 自动推送
```

#### 方法 3：手动丢入 `skills/` 目录

从网上下载或手动构造了一个 skill（含完整的 SKILL.md / assets / scripts），直接放到 `skills/<name>/` 下。

- 即使缺少 `skill.yaml`，系统也会自动从 SKILL.md frontmatter 或目录名生成。
- 想立即生成元数据，可运行：

```bash
skillmgr sync-meta       # CLI
# 等价于 Dashboard 顶部的 Sync Meta 按钮
```

#### 方法 4：从文件导入

```bash
skillmgr import ./path/to/skill.md --name my-skill --description "描述"
skillmgr push
```

#### Web Dashboard 方式

点击 **Scan & Import** → **Push**

---

### 更新 Skill

#### 命令行

```bash
# 直接编辑 skill 内容文件
# 打开 skills/my-skill/skill.md 进行修改

# 修改后重新部署 + 推送
skillmgr deploy my-skill -a qoder -a claude    # 部署到指定 Agent
skillmgr push                                   # 同步到 GitHub
```

如果是在 Agent 目录里直接改了 skill 文件：

```bash
skillmgr scan     # 扫描会检测到内容变化，自动更新中心仓库
skillmgr push     # 推送到 GitHub
```

#### Web Dashboard

点 **Scan & Import**（检测变更并更新） → **Push**

#### 其他设备同步更新

```bash
skillmgr pull                # 拉取最新
skillmgr deploy --all        # 部署到所有 Agent
# 或只更新特定 skill 到特定 Agent：
skillmgr deploy my-skill -a qoder
```

Web Dashboard：**Pull** → 在 Agent 视图点 **一键更新**（仅安全更新「有新版」项，自动跳过本地修改/冲突/待确认/暂不管理），或勾选 Skill + **Deploy Selected**

---

### 上游更新源（可选 source）

手动自建的 skill 无需配置 `source`，默认标记为**本地维护**；来源于 GitHub 官方仓库的 skill 可在 `skill.yaml` 中配置可选 `source` 字段，用于检查和拉取上游新版。

#### 命令行

```bash
# 并发检查所有已配置 Git 上游源的 skill（按仓库+分支自动去重）
skillmgr upstream check
skillmgr upstream check video-shotcraft-main baoyu-article-illustrator

# 浅克隆上游、按 exclude 裁剪并展示文件差异，确认后写入中心仓库（保留原有分类与描述）
skillmgr upstream update baoyu-article-illustrator

# 为指定 skill 绑定或清除上游源
skillmgr upstream set my-skill --url https://github.com/owner/repo --ref main --subdir skills/my-skill --exclude /README*
skillmgr upstream set my-skill --clear
```

#### Web Dashboard

- Skill 视图的 **更新源** 列显示每个 skill 的来源（`本地维护` / `owner/repo` / `clawhub` / `skillhub`），点击可在线编辑或解绑。
- 点击筛选栏的 **检查全部上游** 并发检查所有 Git 上游源；发现 `上游有新版 ↑` 或 `对比 / 对齐` 时，点击直接打开**左右两列对比 Diff 弹窗**预览改动：
  - **应用上游更新到仓库**：按 `exclude` 裁剪后写入中心仓库并更新 `source.commit`（保留原有 `skill.yaml` 分类与描述）；
  - **仅对齐 commit 号**：当 monorepo 其他无关目录变动、当前 skill 无实际差异时，仅对齐记录最新 commit 号。
- 上游更新只写入中心仓库，确认无误后再通过 Agent 视图的 **一键更新** 分发到各 Agent。

---

### 删除 Skill

#### 命令行

```bash
# 从中心仓库删除（会要求确认）
skillmgr remove my-skill

# 跳过确认直接删除
skillmgr remove my-skill -y

# 推送到 GitHub
skillmgr push
```

> **注意**：`remove` 只删除中心仓库里的 skill 文件。
> 如需同时从 Agent 目录中移除，先执行 `skillmgr uninstall my-skill`。

---

### 从 GitHub 获取指定 Skill

当你知道 GitHub 仓库里有某个 skill，想快速拉取并部署：

#### 命令行

```bash
# 拉取 + 部署到所有已启用 Agent
skillmgr get brand-guidelines

# 只部署到指定 Agent
skillmgr get brand-guidelines -a qoder -a claude

# 名字记不清？输错会给提示
skillmgr get brand
# → ✗ Skill 'brand' 不存在
#   你是不是要找: brand-guidelines
```

#### Web Dashboard

在顶部 **Get 输入框** 中输入 skill 名称，点击 **Get** 按钮或按回车。

---

### 部署 Skill 到 Agent

#### 命令行

```bash
# 部署单个 skill 到指定 Agent
skillmgr deploy brand-guidelines -a qoder -a claude -a zcode

# 部署单个 skill（不指定 -a 则交互式选择 Agent）
skillmgr deploy brand-guidelines

# 部署所有 skill 到所有已启用 Agent
skillmgr deploy --all
```

#### 从 Agent 卸载 Skill

```bash
# 从指定 Agent 卸载
skillmgr uninstall brand-guidelines -a qoder

# 不指定 -a 则交互式选择要卸载的 Agent
skillmgr uninstall brand-guidelines
```

#### Web Dashboard

- 勾选 Skill + 点击 **Deploy Selected** → 选择 Agent → 确认部署
- 本机状态列中，点击绿色 Agent 标签可卸载，点击灰色标签可安装

---

### 以 Agent 为视角管理

除了上面的「以 skill 为视角」，也可以反过来**以 Agent 为视角**，直接针对某个 Agent 做批量管理：

#### 命令行

```bash
# 列出所有 Agent：启用状态、skill 路径、已装 skill 数
skillmgr agent list

# 查看某个 Agent 已安装的 skill 明细（含仓库外 skill 标记）
skillmgr agent show zcode

# 批量部署 skill 到某个 Agent
skillmgr agent install zcode brand-guidelines grilling

# 从某个 Agent 批量卸载 skill（-y 跳过确认）
skillmgr agent uninstall zcode brand-guidelines grilling

# 把该 Agent 已装的 skill 更新到仓库最新版（默认仅安全更新「有新版」，保护本地修改/冲突/待确认/暂不管理）
skillmgr agent update zcode
skillmgr agent update zcode brand-guidelines
skillmgr agent update zcode --force   # 强制覆盖所有已装 skill

# 跨 Agent 复制：把 codex 的 skill 集合同步到 zcode（缺的装上）
skillmgr agent mirror zcode --from codex

# 加 --prune 连 zcode 里多余的 skill 也一并卸载（精确镜像）
skillmgr agent mirror zcode --from codex --prune
```

说明：

- 所有操作只针对本机已启用的 Agent；未启用的会提示先编辑 config.yaml
- Agent 目录里手动装的、仓库中不存在的 skill 会标记为「仓库外」并跳过，可先运行 `skillmgr scan` 导入
- `mirror` 执行前会展示计划（将部署/卸载/跳过多少个），确认后才执行

#### Web Dashboard

Dashboard 顶部可切换 **Skill 视图 / Agent 视图 / 待确认 & 副本**，Agent 视图下：

- 点击 Agent 标签切换目标 Agent，查看它的已装/有新版/需处理/未装统计与 skill 路径
- 勾选 skill 后**部署选中 / 卸载选中**，批量装卸一步完成
- **一键更新**：仅安全更新状态为「有新版」的 skill，自动跳过本地已修改/双端冲突/待确认/暂不管理的项并在提示中注明
- **从其他 Agent 同步…**：图形化 mirror，弹窗中选择来源 Agent、勾选 prune，并预览将安装/将卸载的清单后执行
- 状态列显示精确同步状态，点击可安装/卸载或打开左右对比 Diff；仓库外已装的 skill 显示在顶部提示区

---

### 待确认、冲突与设备副本处理

系统为每个 Agent 维护本机基线（`.skillmgr/deploy-state/<agent>.json`），并在首次检查时结合 Git 提交历史自动认领已有安装：

| 状态 | 含义 | 一键更新行为 |
|------|------|------------|
| `已最新` (`installed`) | 本地与中心仓库受管文件完全一致 | 跳过 |
| `有新版` (`outdated`) | 本地未改动，中心仓库有更新 | **安全更新** |
| `本地已改` (`modified`) | 仓库未改动，本地有就地修改 | 跳过保护 |
| `双端冲突` (`conflict`) | 相对基线，仓库与本地都有改动 | 跳过保护 |
| `待确认` (`unadopted`) | 历史遗留且无法匹配当前或历史提交 | 跳过保护 |
| `暂不管理` (`ignored`) | 已手动标记跳过管理 | 永久跳过 |

在 Dashboard 的 **待确认 & 副本** 视图中：
- **有新版**筛选显示本地未改动且中心仓库已更新的安装项。顶部 **一键同步全部有新版** 可同步所有本机 Agent，分组的 **一键更新全部新版** 仅处理当前 Skill。单行可 **查看 Diff**、**更新到最新版** 或 **暂不管理**。更新时服务端会重新核对状态，并跳过受保护的本地副本。
- **待确认 / 本地修改 / 双端冲突** 按 Skill 分组展示，点击 **查看 Diff** 打开宽屏**左右两列对比弹窗**（支持自动换行、按文件折叠、加载完整内容与统一视图切换），可直接选择：
  - **以仓库为准**：覆盖本地并写入最新基线（保留本地 `.env` 与 `preserve` 文件）；
  - **以本地为准**：回写中心仓库（保留 `skill.yaml` 分类与描述，不生成副本）并更新该 Agent 基线；
  - **暂不管理 / 恢复管理**：标记或取消永久跳过一键更新。
- **仓库设备副本（`-<device>`）** 集中列出历史 scan 产生的副本，支持左右对比 Diff、**采纳为主版本并删副本**、**丢弃副本**，以及**一键丢弃与主版本完全一致的副本**。

---

### 查看状态

#### 命令行

```bash
# 查看本机各 Agent 的 skill 安装状态
skillmgr status

# 列出中心仓库所有 skill
skillmgr list

# 查看某个 skill 详情
skillmgr show brand-guidelines

# 查看所有已注册设备
skillmgr devices
```

#### Web Dashboard

打开 Dashboard 即可看到：
- **顶部统计卡片**：skill 总数、设备数、本机 Agent 数、已安装数
- **Skill Repository 表格**：每个 skill 在本机和其他设备的部署状态，以及对应目录的 Git 最后提交时间；可点击 Agent 标签安装/卸载
- **最近同步与同步记录**：常驻显示最近一次 Web Pull/Push 结果，可展开查看最近 50 次操作的提交、文件清单和失败原因
- **未安装面板**：本机 Agent 中尚未安装的 Skill
- **左侧设备列表**：点击可查看该设备的详细安装情况

---

## Web Dashboard 操作

```bash
# 启动（默认 8765 端口）
skillmgr web

# 指定端口
skillmgr web --port 9000
```

### 按钮功能对照表

| 按钮 | 功能 | 等价命令 |
|------|------|--------|
| Get 输入框 | 从 GitHub 拉取并部署指定 skill | `skillmgr get <name>` |
| Pull | 从 GitHub 拉取最新 | `skillmgr pull` |
| Push | 推送变更到 GitHub | `skillmgr push` |
| 同步记录 | 查看最近 50 次 Web Pull/Push 的提交、文件变化和错误 | — |
| Scan & Import | 只读扫描本地 Agent 目录并弹出人工审核弹窗（支持预览与按 Agent+skill 忽略） | `skillmgr scan` |
| 检查全部上游 | 并发检查所有已配置 Git 上游源的 skill 是否有新提交 | `skillmgr upstream check` |
| 更新源列 | 查看/配置上游源，点击可预览上游左右 Diff 并应用更新或对齐 commit | `skillmgr upstream update/set` |
| Sync Meta | 补全 skills/ 下缺失的 skill.yaml | `skillmgr sync-meta` |
| Report | 上报本设备安装状态 | `skillmgr report` |
| Deploy Selected | 勾选 Skill 后部署到指定 Agent | `skillmgr deploy <name> -a <agent>` |
| 本机状态标签 | 查看精确同步状态；已最新/未安装点击装卸，其余状态点击打开左右对比 Diff | `skillmgr deploy/uninstall` |
| 视图切换 | 切换 **Skill 视图 / Agent 视图 / 待确认 & 副本** | — |

Agent 视图下的操作：

| 操作 | 功能 | 等价命令 |
|------|------|--------|
| Agent 标签 | 切换当前管理的 Agent | `skillmgr agent show <agent>` |
| 部署选中 / 卸载选中 | 勾选 skill 后批量装卸到该 Agent | `skillmgr agent install/uninstall <agent> <names...>` |
| 一键更新 | 该 Agent 已装 skill 全部刷到仓库最新版 | `skillmgr agent update <agent>` |
| 从其他 Agent 同步… | 图形化 mirror（可选 prune，执行前有预览） | `skillmgr agent mirror <agent> --from <src> [--prune]` |
| 状态标签 / 仓库外标签 | 点击安装/卸载单个 skill | `skillmgr deploy/uninstall` |

> Skill 的“最后更新”取 `skills/<name>` 目录最后一次 Git commit 的时间，不使用本地文件修改时间。Web 同步记录保存在本机 `.skillmgr/sync-history.json`，该目录已被 Git 忽略，不会推送到远端。失败记录保留具体阶段和已脱敏的 Git 错误，但不保存完整 diff 或文件内容。

### 过滤与搜索

- **搜索框**：按名称、描述或分类搜索 skill
- **分类 Chips**：搜索框下方一排分类标签（含数量统计），点击按分类筛选，再次点击取消；可与搜索叠加
- **修改分类**：点击表格中 skill 名称下方的分类徽标，在下拉框中选择已有分类或新建分类，修改直接写回 skill.yaml
- **全选**：勾选/取消所有可见 skill

---

## 多设备协作流程

### 场景 1：在家里台式机新增了一个 skill

```
家里台式机                          公司笔记本
─────────                          ──────────
1. skillmgr add new-skill
2. 编辑 skill.md
3. skillmgr deploy new-skill
4. skillmgr push
                    ─── GitHub ───
                                    5. skillmgr pull
                                    6. skillmgr deploy new-skill
                                    （或 skillmgr get new-skill 一步搞定）
```

### 场景 2：在公司笔记本上直接在 Agent 里改了一个 skill

```
公司笔记本                          家里台式机
──────────                          ─────────
1. （在 Agent 目录里直接改了文件）
2. skillmgr scan
3. skillmgr push
                    ─── GitHub ───
                                    4. skillmgr pull
                                    5. skillmgr deploy --all
```

### 场景 3：新配置一台云服务器

```bash
# 在云服务器上：
git clone https://github.com/YOUR_USERNAME/YOUR_PRIVATE_SKILLS_REPO.git
cd YOUR_PRIVATE_SKILLS_REPO
pip install -e .
cp config.example.yaml config.yaml
# 编辑 config.yaml（设置 device.id, type: server, agents 路径）

skillmgr pull
skillmgr deploy --all
skillmgr report
skillmgr push
```

---

## 完整命令参考

| 命令 | 说明 | 示例 |
|------|------|------|
| `skillmgr init` | 初始化配置 | `skillmgr init --device-id my-pc` |
| `skillmgr add <name>` | 创建新 skill（`-c` 指定分类） | `skillmgr add my-skill -c 效率工具` |
| `skillmgr import <file> --name <name>` | 从文件导入 skill | `skillmgr import ./foo.md --name foo` |
| `skillmgr scan` | 扫描 Agent 目录整目录导入 | `skillmgr scan --push` |
| `skillmgr sync-meta` | 补全 skills/ 下缺失的 skill.yaml | `skillmgr sync-meta` |
| `skillmgr list` | 列出所有 skill（含分类列，`-c` 按分类过滤） | `skillmgr list -c 文档办公` |
| `skillmgr show <name>` | 查看 skill 详情 | `skillmgr show brand-guidelines` |
| `skillmgr set-category <name> <cat>` | 设置 skill 分类 | `skillmgr set-category pdf 文档办公` |
| `skillmgr deploy <name>` | 部署单个 skill | `skillmgr deploy foo -a qoder -a claude` |
| `skillmgr deploy --all` | 部署所有 skill | `skillmgr deploy --all` |
| `skillmgr get <name>` | 拉取 + 部署指定 skill | `skillmgr get foo -a claude` |
| `skillmgr uninstall <name>` | 从 Agent 卸载 skill | `skillmgr uninstall foo -a qoder` |
| `skillmgr agent list` | 列出所有 Agent 及已装 skill 数 | `skillmgr agent list` |
| `skillmgr agent show <agent>` | 查看某 Agent 已装 skill 明细 | `skillmgr agent show zcode` |
| `skillmgr agent install <agent> <names...>` | 批量部署 skill 到某 Agent | `skillmgr agent install zcode foo bar` |
| `skillmgr agent uninstall <agent> <names...>` | 从某 Agent 批量卸载 | `skillmgr agent uninstall zcode foo bar -y` |
| `skillmgr agent update <agent>` | 安全更新某 Agent「有新版」skill（`--force` 强刷） | `skillmgr agent update zcode` |
| `skillmgr agent mirror <agent> --from <src>` | 跨 Agent 复制 skill 集合 | `skillmgr agent mirror zcode --from codex --prune` |
| `skillmgr upstream check [names...]` | 并发检查 Git 上游更新源 | `skillmgr upstream check` |
| `skillmgr upstream update <name>` | 预览上游差异并确认更新到中心仓库 | `skillmgr upstream update baoyu-article-illustrator` |
| `skillmgr upstream set <name>` | 绑定或清除（`--clear`）上游更新源 | `skillmgr upstream set foo --url https://github.com/o/r` |
| `skillmgr usage` | 统计本地各 Agent skill 使用频率与 0 次/久未用清单 | `skillmgr usage -a zcode --unused` |
| `skillmgr remove <name>` | 从仓库删除 skill | `skillmgr remove foo -y` |
| `skillmgr pull` | 从 GitHub 拉取 | `skillmgr pull` |
| `skillmgr push` | 推送到 GitHub | `skillmgr push -m "更新说明"` |
| `skillmgr status` | 查看本机同步状态 | `skillmgr status` |
| `skillmgr devices` | 查看所有设备 | `skillmgr devices` |
| `skillmgr report` | 上报本设备状态 | `skillmgr report` |
| `skillmgr web` | 启动 Dashboard | `skillmgr web --port 8765` |
