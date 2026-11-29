# skillmgr — AI Agent Skill Management Across Devices

[简体中文](README.md) | **English**

Use a Git repository as the source of truth to organize, review, and sync skills across AI coding agents and devices. Manage deployments through a CLI or a local Web Dashboard, protect local changes, review side-by-side diffs, and optionally track Git upstream sources.

> This repository contains the management tool under the MIT license. It does not include the author's personal skills, device reports, or local configuration.
> Personal data in `skills/` and `registry/devices/` is ignored by default, including after scanning or importing skills.

## Multi-layer sync architecture

![skillmgr multi-layer Skill sync architecture](docs/images/sync-architecture.en.png)

Each client has its own **local central skill repository** and multiple **agent installation directories**. A private GitHub data repository exchanges Git commits between clients; each client then deploys to its own agents as needed. The CLI and Web Dashboard use the same sync engine and agent adapters.

| Operation | Data direction | Behavior |
| --- | --- | --- |
| Scan & Import | Local agents → local central repository | The Web flow previews changes before selected imports. The CLI can write back eligible local-only edits; conflicting changes require review. |
| Deploy / Safe update | Local central repository → selected agents | Deployments are independent per agent. Default safe bulk updates apply only to `outdated` skills and skip local edits, conflicts, and unadopted installs. Explicit deployments and named updates follow the user's selection. |
| Push | Local Git working copy → GitHub | Commit non-ignored changes, run `pull --rebase`, then push only if successful. Git conflicts or other failures stop the upload. |
| Pull | GitHub → local Git working copy | Pull and rebase update the local repository only; deployment or a safe update is a separate step. `get <skill>` combines a pull with deployment of that skill. |
| Report | Installed state → local device report → GitHub | `report` writes a snapshot to `registry/devices/<device-id>.yaml`. Other clients see it after tracking is enabled, it is pushed, and they pull. Reports do not remotely install skills. |

Example: edit a skill in **Claude on A** → scan, review, and import it into A's local repository → A pushes → GitHub → B pulls → B reviews and deploys / safely updates **Codex or other agents on B**. Clients exchange versions through GitHub while independently choosing the skills installed in each agent.

`config.yaml` stores device identity and paths. `.skillmgr/` stores deployment baselines, ignore state, sync records, and caches. Both stay local. Baseline comparison uses the last deployed version, the current repository version, and the current agent version: repository-only updates can be safely deployed, while local edits and skill conflicts are preserved for review. Git rebase conflicts are resolved at the Git layer before retrying. Agent mirroring selects skills from the source agent's installed set; actual deployed content still comes from the local central repository.

> The diagram's GitHub repository is the user's own **private data repository**, with a different purpose from this public tool repository. Personal `skills/` and device reports are ignored in the public version. Follow “Personal data and multi-device sync” below to configure a private working copy. Optional per-skill upstream `source` repositories provide another content input: preview an upstream update, apply it to the local repository, then deploy and push.

## Features

- **Skill card gallery:** Browse skill metadata, deployment status, and `SKILL.md` in a 3D card view. Switch back to the classic list at any time.
- **Manage multiple agents:** Built-in adapters for `claude`, `codex`, `antigravity`, `dsh`, `qoder`, `qoder-cn`, `trae`, `trae-cn`, `zcode`, `workbuddy`, `obsidian`, `openclaw`, `qwenpaw`, `hermes`, and `mimocode`. Deploy, uninstall, or mirror skills from either the skill view or the agent view.
- **Deployment baselines and safe updates:** Local baselines in `.skillmgr/deploy-state/` distinguish up-to-date, update available, locally modified, conflicting, review required, unmanaged, and not installed states. Bulk updates skip protected states rather than silently overwriting local changes. Existing installations can be adopted using Git history.
- **Review and sync across agents.** The dashboard groups available updates and items that need review by skill. Sync available updates for one skill across multiple agents or sync all available updates in one action.
- **Protect private files and dependencies:** Deployment and cleanup respect `.env` / `.env.*` files (except example templates), `preserve` rules in `skill.yaml`, and skill-level `.gitignore` rules. Runtime directories such as `node_modules`, `.venv`, and `__pycache__`, symbolic links, Windows junctions, and reserved device names are protected or skipped.
- **Review before importing:** Web **Scan & Import** first shows a read-only preview with nothing selected. Inspect skill content, file lists, or diffs before importing. Ignore individual agent/skill pairs to exclude bundled skills.
- **Side-by-side diffs and duplicate cleanup:** Compare files with wrapping, folding, full-content loading, and a unified view. Choose the repository version, the local version, or leave a skill unmanaged. Review and resolve historical `<skill>-<device_id>` copies.
- **Optional upstream sources:** `skill.yaml` supports `git`, `clawhub`, `skillhub`, and `manual` source metadata; skills without a source are maintained locally. Git sources support concurrent update checks, shallow sparse checkouts, exclusion rules, diff previews, and commit alignment. Applying an upstream update preserves skill classification and description metadata.
- **Local usage analytics:** Incrementally read local session logs from 10 agent integrations, including SQLite, JSONL, compressed logs, and transcripts. Conversation contents are not uploaded. The dashboard shows activity distribution, 30-day trends, per-agent utilization, and frequently used skills. Filter unused or inactive skills and uninstall selected deployments while retaining the central copies.

## Screenshots

These screenshots show the running application. Device names, local paths, other-device deployment labels, and sidebar sync summaries have been covered, and image metadata has been removed. Visible aggregate statistics and public skill information illustrate features; the repository does not ship the displayed skills or personal data. Open an image to view it at full size. The current Dashboard interface is primarily in Chinese; this English README does not change the UI language.

### Usage overview and analytics

Inspect activity, 30-day usage trends, per-agent utilization, and frequently used skills. Filter inactive deployments for cleanup.

![Usage overview and local analytics](docs/images/dashboard-overview.png)

### Skill card gallery

Open **Skill Library → Card Gallery** to browse descriptions, update sources, and agent deployment status. The side pane loads `SKILL.md` on demand and lets you copy the full text or open a larger reader. Navigate with the mouse wheel, arrow keys, or slider, and press Space to select the current card. Search, filters, and batch deployment also work in this view. Use **Classic List** to switch back.

![Skill card gallery and SKILL.md reader with demo data](docs/images/skill-card-gallery.png)

### Skill library

Filter by category and source, inspect deployment states, deploy selected skills, and check Git upstream sources.

![Skill library and deployment states](docs/images/skill-library.png)

### Upstream update preview

Review changes file by file before applying an update. Switch between side-by-side and unified views, or align the upstream commit without replacing content.

![Side-by-side upstream update preview](docs/images/upstream-diff.png)

### Agent management

Manage installed and available skills for each agent, apply safe updates, or mirror deployments from another agent.

![Installed skills managed by agent](docs/images/agent-management.png)

### Local changes and conflict resolution

Compare managed files in the repository and a local installation. Keep the local version, use the repository version, or leave the skill unmanaged.

![Local change comparison and resolution](docs/images/local-diff.png)

## Project layout

```text
skill-management-repo/
├── skillmgr/            # Engine, adapters, CLI, and FastAPI Web Dashboard
├── skills/              # Central skill pool; personal contents ignored by default
├── registry/devices/    # Device reports; personal contents ignored by default
├── tests/               # Automated tests
├── docs/images/         # Redacted screenshots
├── config.example.yaml  # Local configuration template
├── README.md            # Chinese README
└── USAGE.md             # Detailed usage guide in Chinese
```

## Quick start

Requires Python 3.10 or newer and Git.

```bash
# 1. Clone and create an isolated environment
git clone https://github.com/zebbkira/skill-management-repo.git
cd skill-management-repo
python -m venv .venv
```

Activate the environment on Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Or on macOS / Linux:

```bash
source .venv/bin/activate
```

Install the tool and copy the configuration template:

```bash
python -m pip install -e .
cp config.example.yaml config.yaml
# Windows PowerShell also supports: Copy-Item config.example.yaml config.yaml
```

Edit `config.yaml`: choose a unique `device.id`, enable the agents you want to manage, and verify their skill paths. All agents are disabled in the template by default.

Start the Dashboard:

```bash
skillmgr web
```

Open **http://127.0.0.1:8765**. For existing skills, use **Scan & Import**, review the preview, and import only the selected items.

Common commands:

```bash
skillmgr status                    # Inspect per-agent sync states
skillmgr agent update claude       # Safely update eligible Claude deployments
skillmgr upstream check            # Check configured Git upstream sources
skillmgr upstream update <skill>   # Preview upstream differences before applying
# Configure your private data repository below before using pull / push
skillmgr pull
skillmgr push
```

See [USAGE.md](USAGE.md) for the detailed Chinese usage guide and command reference.

## Personal data and multi-device sync

For local-only use, import skills directly; no GitHub data repository is needed.

For multi-device sync, create **your own empty private GitHub repository**. Clone this tool into a separate working directory and point that working copy's `origin` to your private repository. `skillmgr push` and `skillmgr pull` operate on the Git `origin` in the installed source directory. Changing only `repo.url` in `config.yaml` does not switch the Git remote automatically.

```bash
git remote rename origin upstream
git remote add origin https://github.com/YOUR_USERNAME/YOUR_PRIVATE_SKILLS_REPO.git
```

In that **private working copy**, remove the final personal-data section of `.gitignore` so that `skills/` and `registry/devices/` can be committed. Also set `repo.url` in `config.yaml` to your private repository URL. You can then use `skillmgr push`. On other devices, clone your private repository, install the tool, and create a separate local `config.yaml`. Keep the private working copy pointed at your private remote.

Configuration and data are located relative to the installed source directory. Use a separate virtual environment and `python -m pip install -e .` for each working copy so command entry points do not get mixed up. Local `config.yaml`, deployment baselines, caches, and private environment files remain ignored.

The Dashboard binds to `127.0.0.1` by default and has no login authentication. It is intended for local use.

## Development and tests

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

See [docs/PUBLISHING.md](docs/PUBLISHING.md) for the Chinese guide to personal-data isolation and publication checks.

## License

[MIT](LICENSE).
