# skillmgr — 跨设备 AI Agent Skill 同步管理

**简体中文** | [English](README.en.md)

以 Git 仓库作为中心权威源，统一管理、审查并同步多个 AI Coding Agent 的 Skill（支持多设备协作、本地修改保护、左右分栏 Diff 对比与可选 Git 上游更新源）。


> 本仓库仅发布管理工具，采用 MIT 许可证，不附带作者个人的 Skill、设备报告或本地配置。
> `skills/` 与 `registry/devices/` 默认不提交个人数据；导入或扫描后也不会被普通 `git add` 收入。

## 多层同步架构

![skillmgr 多层 Skill 同步架构](docs/images/sync-architecture.zh.png)

每台客户端都有自己的 **本地中心 Skill 仓库** 和多个 **Agent 安装目录**。GitHub 私有数据仓库用于交换 Git 提交；各客户端通过它同步，再按需部署到本机 Agent。CLI 与 Web Dashboard 调用同一套同步引擎和 Agent 适配器。

| 操作 | 数据方向 | 实际行为 |
| --- | --- | --- |
| Scan & Import | 本机 Agent → 本地中心仓库 | Web 先预览、再勾选导入；CLI 可回写符合条件的单边本地修改，冲突进入待确认。 |
| Deploy / 安全更新 | 本地中心仓库 → 选定 Agent | 每个 Agent 独立部署；默认安全批量更新只处理 `outdated`，跳过本地修改、冲突和待确认项。显式部署及指定项更新按用户选择执行。 |
| Push | 本地 Git 工作副本 → GitHub | 先提交未被忽略的变更，再 `pull --rebase`，成功后推送；Git 冲突或其他失败会中止上传。 |
| Pull | GitHub → 本地 Git 工作副本 | 拉取并 rebase，只更新本地仓库，随后仍需选择部署或安全更新。`get <skill>` 则组合执行拉取与指定 Skill 部署。 |
| Report | 本机安装状态 → 本地设备报告 → GitHub | `report` 只生成 `registry/devices/<device-id>.yaml` 快照；启用跟踪并 Push 后，其他客户端 Pull 才能看到。它不会远程安装 Skill。 |

例如：在 **A 的 Claude** 里修改 Skill → A 扫描审核并写回本地中心仓库 → A Push → GitHub → B Pull → B 查看差异并部署 / 安全更新到 **B 的 Codex 或其他 Agent**。设备之间通过 GitHub 交换版本，每个 Agent 的安装集合由所在客户端选择。

本地的 `config.yaml` 保存设备身份和路径，`.skillmgr/` 保存部署基线、忽略状态、同步记录与缓存，均不参与跨设备同步。基线比较的是「上次部署版本 / 当前仓库版本 / 当前 Agent 版本」：仓库单边更新可安全下发，本地修改或双端冲突需要保留并审核；Git rebase 冲突则在 Git 层解决后重试。Agent 镜像同步以源 Agent 的安装集合选择目标项，实际内容仍来自本地中心仓库。

> 图中的 GitHub 是用户自己的**私有数据仓库**，与本项目的公共工具仓库用途不同。公共版本默认忽略个人 `skills/` 和设备报告；启用跨设备共享前，请按下文「私人数据与多设备同步」设置私有工作副本。可选的 Skill 上游 `source` 是另一条内容更新来源：预览后更新本地仓库，再部署和推送。

## 核心特性

- **Skill 卡片画廊**：用 3D 卡片浏览 Skill 元数据、部署状态和 `SKILL.md`，随时切换回经典列表。
- **多 Agent 统一管理**：内置支持 `claude`、`codex`、`antigravity`、`dsh`、`qoder`、`qoder-cn`、`trae`、`trae-cn`、`zcode`、`workbuddy`、`obsidian`、`openclaw`、`qwenpaw`、`hermes`、`mimocode` 等适配器，按 Skill 视角或 Agent 视角自由部署、卸载、镜像同步。
- **本地基线与安全更新**：
  - 在本机 `.skillmgr/deploy-state/` 记录每个 Agent 的部署基线，首次使用自动结合 Git 历史认领已有安装。
  - 精确区分 **已最新 / 有新版 / 本地已改 / 双端冲突 / 待确认 / 暂不管理 / 未安装** 7 种状态。
  - **一键更新**默认只更新「有新版」的项，自动跳过保护本地修改、冲突、待确认与暂不管理的 skill，绝不静默覆盖。
  - **待确认 & 副本**汇总「有新版」与需要审核的安装项，支持按 Skill 更新多个 Agent，也支持一次同步所有 Agent 上的新版。
- **私有文件与运行环境安全保护**：
  - 部署与清理自动保护目标端 `.env` / `.env.*`（不含 `.env.example` 等模板）、`skill.yaml` 中的 `preserve` 规则及 skill 内 `.gitignore`（支持前导 `/` 锚定根目录）。
  - 自动跳过并保护 `node_modules`、`.venv`、`__pycache__`、符号链接 / Windows Directory Junction 以及 Windows 保留设备名，不误删依赖也不污染仓库。
- **两步 Scan & Import 人工审核**：
  - Web 端点击 **Scan & Import** 先只读扫描预览，默认全部不勾选，可预览新 skill 的 `SKILL.md` 与文件清单，或打开 Diff 检查本地修改后再选择性导入。
  - 支持按 **具体 Agent + skill** 标记「忽略」，屏蔽 Agent 自带内置 skill 干扰。
- **左右两列对比 Diff & 副本清理**：
  - 宽屏左右分栏 Diff（支持自动换行、按文件折叠、大文件加载完整内容、一键切换统一视图），直接弹窗决策「以仓库为准」「以本地为准」或「暂不管理」。
  - 集中清理历史 `<skill>-<device_id>` 设备副本（对比 / 采纳为主版本 / 丢弃 / 一键清理与主版本一致的副本）。
- **可选 `source` 上游更新源**：
  - `skill.yaml` 支持可选 `source`（`git` / `clawhub` / `skillhub` / `manual`），未配置默认「本地维护」。
  - Git 上游支持按 `(url, ref)` 去重并发 `git ls-remote` 检查更新、monorepo sparse-checkout 浅克隆并按 `exclude` 自动裁剪、左右 Diff 预览后确认应用（保留 `skill.yaml` 分类与描述），或仅对齐 commit 号。
- **本地使用统计可视化 & 一键瘦身**：
  - 只读增量解析 10 家 Agent 本地会话日志（ZCode SQLite、Claude/Obsidian/Qoder/WorkBuddy JSONL、Codex `.zst`、DSH `.zstd`、QwenPaw 对话日志、Antigravity transcript），自动归并 frontmatter 别名，不上传任何隐私对话内容。
  - Dashboard 提供活跃度分布环形图、近 30 天调用趋势图、各 Agent 利用率对比、高频主力 Top 12 排行，并支持按 0 次使用 / 超过 30 天未用筛选后**一键勾选卸载瘦身**（中心仓库完好保留）。

## 界面预览

以下为实际运行截图。设备名称、本机路径、其他设备部署标记及侧栏同步摘要已遮盖，图片元数据已清除；可见的汇总统计和公开 Skill 信息仅用于功能展示，不代表仓库附带这些 Skill 或个人数据。点击图片可查看原尺寸。当前 Dashboard 界面以中文为主。

### 使用概览与统计

查看 Skill 活跃度、近 30 天调用趋势、各 Agent 利用率及高频 Skill，并筛选低频项进行卸载瘦身。

![使用概览与本地统计](docs/images/dashboard-overview.png)

### Skill 卡片画廊

进入 **Skill 仓库 → 卡片画廊**，在居中卡片查看 Skill 的说明、更新源和 Agent 部署状态，右栏按需加载 `SKILL.md`，支持复制全文和放大阅读。用滚轮、左右方向键或进度滑块切换卡片，按空格勾选。搜索、筛选和批量部署同样适用，也可以切回 **经典列表**。

![Skill 卡片画廊与 SKILL.md 阅读栏，使用演示数据](docs/images/skill-card-gallery.png)

### Skill 仓库

按分类和更新源筛选 Skill，查看部署状态，批量部署并检查 Git 上游更新。

![Skill 仓库与部署状态](docs/images/skill-library.png)

### 上游更新对比

应用更新前逐文件查看左右分栏 Diff，也可切换统一视图或仅对齐上游 commit。

![上游更新的左右分栏对比](docs/images/upstream-diff.png)

### Agent 管理

从单个 Agent 的视角管理已装和未装 Skill，安全更新，或从其他 Agent 镜像同步。

![按 Agent 管理已安装 Skill](docs/images/agent-management.png)

### 本地修改与冲突处理

对比仓库和本机的受管文件，选择以本地为准、以仓库为准，或暂不管理。

![本地修改的对比与处理](docs/images/local-diff.png)

## 目录结构

```
skill-management-repo/
├── skillmgr/            # 核心引擎、Agent 适配器、CLI 与 FastAPI Web Dashboard
├── skills/              # 中心仓库 Skill 池（每个目录含 SKILL.md 与 skill.yaml）
├── registry/devices/    # 各设备安装状态报告
├── tests/               # 单元测试套件
├── config.example.yaml  # 设备配置模板（本机 config.yaml 已被 .gitignore 忽略）
└── USAGE.md             # 完整使用手册与命令参考
```

## 快速开始

```bash
# 1. 克隆仓库并安装 CLI
git clone https://github.com/zebbkira/skill-management-repo.git
cd skill-management-repo
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux: source .venv/bin/activate
python -m pip install -e .

# 2. 复制并编辑本机配置（设置唯一 device.id，按需启用 Agent）
# Windows PowerShell 也可使用 Copy-Item config.example.yaml config.yaml
cp config.example.yaml config.yaml

# 3. 启动 Web Dashboard（默认 http://127.0.0.1:8765）
skillmgr web
```

常用命令行速览：

```bash
skillmgr status                          # 查看本机各 Agent 细粒度同步状态
skillmgr agent update claude             # 安全更新 claude 上「仓库有新版」的 skill
skillmgr upstream check                  # 并发检查所有已配置 Git 上游源的更新
skillmgr upstream update <skill>         # 浅克隆裁剪并预览上游差异，确认后写入仓库
# 先按下文配置自己的私有数据仓库，再使用 pull / push
skillmgr pull
skillmgr push
```

更多详细用法、多设备协作流程与完整命令参考，请参阅 **[USAGE.md](USAGE.md)**。

## 私人数据与多设备同步

只在本机使用时，直接导入 Skill 即可，无需 GitHub 数据仓库。示例配置默认禁用所有 Agent，请先启用需要管理的 Agent 并核对路径。

需要跨设备同步时，请创建**自己的空私有 GitHub 仓库**，在另一个工作目录克隆本项目后，将 `origin` 改成自己的私有仓库。`skillmgr push` / `pull` 操作的是当前安装目录的 Git `origin`；仅修改 `config.yaml` 中的 `repo.url` 不会自动切换远程地址。

```bash
git remote rename origin upstream
git remote add origin https://github.com/YOUR_USERNAME/YOUR_PRIVATE_SKILLS_REPO.git
```

在该**私有工作副本**中删除 `.gitignore` 最后的“个人数据”规则，让 `skills/` 与 `registry/devices/` 可以提交，同时把 `config.yaml` 的 `repo.url` 改为自己的私有仓库地址。随后再执行 `skillmgr push`。其他设备克隆你的私有仓库，安装工具并创建各自的 `config.yaml`。不要把私人工作副本推到公共仓库。

本工具按源码安装目录定位配置与数据。请在所需工作副本中使用独立虚拟环境运行 `python -m pip install -e .`，避免多个副本的命令入口混用。Web Dashboard 默认绑定 `127.0.0.1`，没有登录认证，适合本机使用。

## 开发与测试

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

完整操作说明见 [USAGE.md](USAGE.md)，个人数据隔离与发布检查见 [docs/PUBLISHING.md](docs/PUBLISHING.md)。
