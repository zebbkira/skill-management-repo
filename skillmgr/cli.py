"""CLI 入口 - skillmgr 命令行工具"""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from skillmgr.adapters import ADAPTERS

# Windows GBK 控制台无法编码 ✓ 等 Unicode 字符，统一重配为 UTF-8
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")

console = Console()


@click.group()
@click.version_option(package_name="skillmgr")
def cli():
    """skillmgr - 跨设备 Agent Skill 管理工具"""
    pass


# ======================================================================
# init - 初始化
# ======================================================================

@cli.command()
@click.option("--repo", default="", help="Git 远程仓库 URL")
@click.option("--device-id", default="", help="设备 ID")
@click.option("--device-name", default="", help="设备显示名称")
@click.option("--device-type", type=click.Choice(["terminal", "server"]), default="terminal")
def init(repo: str, device_id: str, device_name: str, device_type: str):
    """初始化本设备配置"""
    from skillmgr.config import CONFIG_FILE, generate_device_id, load_config, save_config
    from skillmgr.git_ops import git_add_remote, git_init

    config = load_config()

    if device_id:
        config.device.id = device_id
    elif not config.device.id:
        config.device.id = generate_device_id()

    if device_name:
        config.device.name = device_name
    if device_type:
        config.device.type = device_type
    if repo:
        config.repo.url = repo

    # 交互式选择启用的 Agent
    if not any(a.enabled for a in config.agents.values()):
        console.print("\n[bold]请选择要启用的 Agent：[/bold]")
        for name in ADAPTERS:
            enable = click.confirm(f"  启用 {name}?", default=False)
            config.agents[name].enabled = enable

    save_config(config)
    console.print(f"\n[green]✓[/green] 配置已保存到 {CONFIG_FILE}")
    console.print(f"  设备 ID: {config.device.id}")
    console.print(f"  设备名称: {config.device.name or '(未设置)'}")

    # 初始化 git
    git_init()
    if config.repo.url:
        git_add_remote(config.repo.url)
        console.print(f"  远程仓库: {config.repo.url}")

    console.print("\n[dim]提示: 编辑 config.yaml 可修改 Agent 的 skill_path[/dim]")


# ======================================================================
# add - 添加新 skill
# ======================================================================

@cli.command()
@click.argument("name")
@click.option("-d", "--description", default="", help="Skill 描述")
@click.option("-c", "--category", default="", help="分类")
@click.option("-t", "--tag", "tags", multiple=True, help="标签（可多次指定）")
@click.option("-f", "--file", "filepath", default=None, type=click.Path(exists=True), help="从文件导入内容")
def add(name: str, description: str, category: str, tags: tuple, filepath: str | None):
    """添加新 skill 到中心仓库"""
    from skillmgr.registry import add_skill, import_skill_from_file

    try:
        if filepath:
            skill = import_skill_from_file(
                Path(filepath), name, description,
                tags=list(tags),
                category=category,
            )
        else:
            skill = add_skill(
                name, description, "",
                tags=list(tags),
                category=category,
            )
        console.print(f"[green]✓[/green] 已添加 skill: {skill.meta.name} (v{skill.meta.version})")
        console.print(f"[dim]提示: 编辑 skills/{name}/skill.md 添加内容[/dim]")
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")


# ======================================================================
# import - 从 Agent 目录导入已有 skill
# ======================================================================

@cli.command("import")
@click.argument("path", type=click.Path(exists=True))
@click.option("-n", "--name", required=True, help="Skill 名称")
@click.option("-d", "--description", default="", help="Skill 描述")
@click.option("-c", "--category", default="", help="分类")
@click.option("-t", "--tag", "tags", multiple=True, help="标签")
def import_cmd(path: str, name: str, description: str, category: str, tags: tuple):
    """从外部文件导入 skill 到中心仓库"""
    from skillmgr.registry import import_skill_from_file

    try:
        skill = import_skill_from_file(
            Path(path), name, description,
            tags=list(tags),
            category=category,
        )
        console.print(f"[green]✓[/green] 已导入 skill: {skill.meta.name}")
    except (ValueError, FileNotFoundError) as e:
        console.print(f"[red]✗[/red] {e}")


# ======================================================================
# list - 列出所有 skill
# ======================================================================

@cli.command("list")
@click.option("-q", "--query", default="", help="搜索关键词")
@click.option("-c", "--category", default="", help="按分类过滤")
def list_cmd(query: str, category: str):
    """列出中心仓库中的所有 skill"""
    from skillmgr.registry import list_skills, search_skills

    skills = search_skills(query) if query else list_skills()
    if category:
        skills = [m for m in skills if m.category == category]
    if not skills:
        console.print("[dim]暂无 skill[/dim]")
        return

    table = Table(title="Skill 列表")
    table.add_column("名称", style="cyan")
    table.add_column("版本", style="green")
    table.add_column("分类", style="yellow")
    table.add_column("描述")
    table.add_column("标签", style="magenta")

    for meta in skills:
        table.add_row(
            meta.name,
            meta.version,
            meta.category or "-",
            meta.description,
            ", ".join(meta.tags),
        )
    console.print(table)


# ======================================================================
# show - 查看 skill 详情
# ======================================================================

@cli.command()
@click.argument("name")
def show(name: str):
    """查看 skill 详细信息"""
    from skillmgr.registry import load_skill

    skill = load_skill(name)
    if skill is None:
        console.print(f"[red]✗[/red] Skill '{name}' 不存在")
        return

    console.print(f"\n[bold cyan]{skill.meta.name}[/bold cyan] v{skill.meta.version}")
    console.print(f"  描述: {skill.meta.description or '(无)'}")
    console.print(f"  分类: {skill.meta.category or '(未分类)'}")
    console.print(f"  标签: {', '.join(skill.meta.tags) or '(无)'}")
    console.print(f"  创建: {skill.meta.created}  更新: {skill.meta.updated}")
    if skill.content:
        console.print("\n[bold]内容预览:[/bold]")
        console.print(skill.content[:500])
        if len(skill.content) > 500:
            console.print(f"\n[dim]... (共 {len(skill.content)} 字符)[/dim]")


# ======================================================================
# set-category - 设置 skill 分类
# ======================================================================

@cli.command("set-category")
@click.argument("name")
@click.argument("category")
def set_category(name: str, category: str):
    """设置 skill 的分类（category 传空字符串可清除分类）"""
    from skillmgr.registry import update_skill

    try:
        skill = update_skill(name, category=category)
        console.print(f"[green]✓[/green] {skill.meta.name} 分类 → {skill.meta.category or '(未分类)'}")
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")


# ======================================================================
# deploy - 部署 skill 到 Agent
# ======================================================================

@cli.command()
@click.argument("skill_name", required=False)
@click.option("-a", "--agent", "agents", multiple=True, help="指定部署到哪些 Agent（可多次指定）")
@click.option("--all", "deploy_all_flag", is_flag=True, help="部署所有 skill 到所有已启用 Agent")
def deploy(skill_name: str | None, agents: tuple, deploy_all_flag: bool):
    """部署 skill 到本设备的 Agent"""
    from skillmgr.config import load_config
    from skillmgr.sync import deploy_batch, deploy_skill

    config = load_config()

    if deploy_all_flag:
        results = deploy_batch(config=config)
        changed_count = sum(1 for _, _, c, _ in results if c)
        for skill_n, agent_n, changed, msg in results:
            icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
            console.print(f"  {icon} {msg}")
        console.print(f"\n共处理 {len(results)} 项，{changed_count} 项有更新")
        return

    if not skill_name:
        console.print("[red]✗[/red] 请指定 skill 名称或使用 --all")
        return

    agent_list = list(agents) if agents else None
    if not agent_list:
        # 交互式选择 Agent
        from skillmgr.config import get_enabled_agents
        enabled = get_enabled_agents(config)
        if not enabled:
            console.print("[red]✗[/red] 没有已启用的 Agent")
            return
        console.print("\n[bold]请选择要部署到的 Agent：[/bold]")
        agent_list = []
        for name in enabled:
            if click.confirm(f"  部署到 {name}?", default=True):
                agent_list.append(name)
        if not agent_list:
            console.print("[dim]未选择任何 Agent，已取消[/dim]")
            return

    results = deploy_skill(skill_name, agent_list, config)
    for agent_name, changed, msg in results:
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {msg}")


# ======================================================================
# push / pull - Git 同步
# ======================================================================

@cli.command()
@click.option("-m", "--message", default="", help="提交信息")
def push(message: str):
    """推送本地变更到中心仓库"""
    from skillmgr.config import load_config
    from skillmgr.git_ops import commit_and_push

    config = load_config()
    if not message:
        message = f"[{config.device.id}] skill 更新"

    ok, msg = commit_and_push(message, config.repo.branch)
    if ok:
        console.print(f"[green]✓[/green] {msg}")
    else:
        console.print(f"[red]✗[/red] {msg}")


@cli.command()
def pull():
    """从中心仓库拉取最新 skill"""
    from skillmgr.config import load_config
    from skillmgr.git_ops import git_pull

    config = load_config()
    ok, msg = git_pull(config.repo.branch)
    if ok:
        console.print(f"[green]✓[/green] 拉取成功: {msg}")
    else:
        console.print(f"[red]✗[/red] 拉取失败: {msg}")


# ======================================================================
# get - 从 GitHub 拉取并部署指定 skill
# ======================================================================

@cli.command()
@click.argument("skill_name")
@click.option("-a", "--agent", "agents", multiple=True, help="只部署到指定 Agent（可多次指定）")
def get(skill_name: str, agents: tuple):
    """从 GitHub 拉取最新仓库，然后部署指定 skill 到本机 Agent"""
    from skillmgr.config import load_config
    from skillmgr.git_ops import git_pull
    from skillmgr.registry import load_skill, list_skills
    from skillmgr.sync import deploy_skill

    config = load_config()

    # Step 1: Pull
    console.print("[bold]1/2 从 GitHub 拉取最新...[/bold]")
    ok, msg = git_pull(config.repo.branch)
    if not ok:
        console.print(f"[red]✗[/red] 拉取失败: {msg}")
        return
    console.print(f"[green]✓[/green] {msg}")

    # Step 2: 检查 skill 是否存在
    skill = load_skill(skill_name)
    if skill is None:
        all_names = [m.name for m in list_skills()]
        similar = [n for n in all_names if skill_name.lower() in n.lower()]
        console.print(f"[red]✗[/red] Skill '{skill_name}' 不存在")
        if similar:
            console.print(f"  你是不是要找: {', '.join(similar[:5])}")
        return

    # Step 3: Deploy
    console.print(f"\n[bold]2/2 部署 {skill_name} ...[/bold]")
    agent_list = list(agents) if agents else None
    results = deploy_skill(skill_name, agent_list, config)
    for agent_name, changed, deploy_msg in results:
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {deploy_msg}")


# ======================================================================
# status - 查看同步状态
# ======================================================================

@cli.command()
def status():
    """查看本设备的 skill 同步状态"""
    from skillmgr.config import load_config
    from skillmgr.sync import get_sync_status

    config = load_config()
    statuses, _ = get_sync_status(config)

    if not statuses:
        console.print("[dim]暂无 skill 或未启用任何 Agent[/dim]")
        return

    table = Table(title=f"同步状态 - {config.device.name or config.device.id}")
    table.add_column("Skill", style="cyan")
    table.add_column("Agent", style="yellow")
    table.add_column("状态")
    table.add_column("版本", style="dim")

    status_styles = {
        "installed": "[green]已最新[/green]",
        "missing": "[dim]未安装[/dim]",
        "outdated": "[yellow]有新版[/yellow]",
        "modified": "[cyan]本地已改[/cyan]",
        "conflict": "[red]双端冲突[/red]",
        "unadopted": "[magenta]待确认[/magenta]",
        "ignored": "[dim]暂不管理[/dim]",
    }

    for s in statuses:
        table.add_row(
            s.skill_name,
            s.agent_name,
            status_styles.get(s.status, s.status),
            s.repo_version or "",
        )
    console.print(table)


# ======================================================================
# devices - 查看所有设备
# ======================================================================

@cli.command()
def devices():
    """查看所有已注册设备"""
    from skillmgr.sync import load_all_device_reports

    reports = load_all_device_reports()
    if not reports:
        console.print("[dim]暂无设备注册信息，请先运行 skillmgr report[/dim]")
        return

    for report in reports:
        console.print(f"\n[bold cyan]{report.device_name or report.device_id}[/bold cyan]"
                       f"  [dim]({report.device_type})[/dim]  上次上报: {report.last_report}")
        for agent_name, agent_status in report.agents.items():
            if agent_status.enabled:
                skills_str = ", ".join(agent_status.installed_skills) if agent_status.installed_skills else "(无)"
                console.print(f"  [green]●[/green] {agent_name}: {skills_str}")
            else:
                console.print(f"  [dim]○ {agent_name}: 未启用[/dim]")


# ======================================================================
# report - 上报设备状态
# ======================================================================

@cli.command()
def report():
    """上报本设备的 skill 安装状态到注册表"""
    from skillmgr.sync import generate_device_report, save_device_report

    report_data = generate_device_report()
    filepath = save_device_report(report_data)
    console.print(f"[green]✓[/green] 设备报告已保存: {filepath}")

    enabled_count = sum(1 for a in report_data.agents.values() if a.enabled)
    total_skills = sum(len(a.installed_skills) for a in report_data.agents.values() if a.enabled)
    console.print(f"  已启用 Agent: {enabled_count}  已安装 Skill: {total_skills}")
    console.print("[dim]提示: 运行 skillmgr push 将报告同步到中心仓库[/dim]")


# ======================================================================
# scan - 扫描所有 Agent 目录并导入
# ======================================================================

@cli.command()
@click.option("--push", "auto_push", is_flag=True, help="扫描后自动推送到 GitHub")
def scan(auto_push: bool):
    """扫描所有已启用 Agent 的 skill 目录，批量导入到中心仓库"""
    from skillmgr.config import load_config
    from skillmgr.registry import scan_and_import

    config = load_config()
    console.print("[bold]扫描所有已启用 Agent 的 skill 目录...[/bold]\n")

    results = scan_and_import(config)
    if not results:
        console.print("[dim]未发现任何 skill 文件[/dim]")
        return

    added = [r for r in results if r["action"] == "added"]
    updated = [r for r in results if r["action"] == "updated"]
    skipped = [r for r in results if r["action"] == "skipped"]
    forked = [r for r in results if r["action"] == "forked"]
    needs_review = [r for r in results if r["action"] == "needs_review"]

    table = Table(title="扫描结果")
    table.add_column("Skill", style="cyan")
    table.add_column("操作")
    table.add_column("来源 Agent", style="yellow")
    table.add_column("备注", style="magenta")

    action_styles = {
        "added": "[green]新增[/green]",
        "updated": "[yellow]更新[/yellow]",
        "skipped": "[dim]跳过[/dim]",
        "forked": "[magenta]副本[/magenta]",
        "needs_review": "[red]需确认[/red]",
    }
    for r in results:
        note = r.get("forked_as", "") or ""
        if note:
            note = f"→ {note}"
        elif r["action"] == "needs_review":
            agents_str = ", ".join(r.get("agents", []))
            reason = r.get("reason", "")
            note = f"{reason} ({agents_str})" if agents_str else reason
        table.add_row(r["name"], action_styles.get(r["action"], r["action"]), r["source_agent"], note)

    console.print(table)
    console.print(f"\n共扫描 {len(results)} 个 skill："
                  f"[green]{len(added)} 新增[/green]  "
                  f"[yellow]{len(updated)} 更新[/yellow]  "
                  f"[dim]{len(skipped)} 跳过[/dim]  "
                  f"[red]{len(needs_review)} 需确认[/red]  "
                  f"[magenta]{len(forked)} 副本[/magenta]")

    if needs_review:
        console.print("[yellow]提示: 存在待确认/冲突项，请在 Web Dashboard 的「待确认 & 副本」面板查看 diff 并处理[/yellow]")

    if auto_push and (added or updated or forked):
        from skillmgr.git_ops import commit_and_push
        console.print("\n[bold]正在推送到 GitHub...[/bold]")
        ok, msg = commit_and_push(
            f"[{config.device.id}] scan: {len(added)} added, {len(updated)} updated, {len(forked)} forked",
            config.repo.branch,
        )
        if ok:
            console.print(f"[green]✓[/green] {msg}")
        else:
            console.print(f"[red]✗[/red] {msg}")
    elif added or updated or forked:
        console.print("\n[dim]提示: 运行 skillmgr push 同步到 GitHub，或使用 --push 自动推送[/dim]")


# ======================================================================
# sync-meta - 补全缺失的 skill.yaml
# ======================================================================

@cli.command("sync-meta")
def sync_meta():
    """遍历 skills/ 所有目录，为缺失 skill.yaml 的 skill 自动生成元数据"""
    from skillmgr.registry import sync_all_meta

    console.print("[bold]扫描 skills/ 并补全缺失的 skill.yaml...[/bold]\n")
    summary = sync_all_meta()
    created = summary["created"]
    total = summary["total"]
    created_list = summary["created_list"]

    if created == 0:
        console.print(f"[dim]所有 skill 均已有 skill.yaml（共 {total} 个）[/dim]")
        return

    table = Table(title="补全结果")
    table.add_column("Skill", style="cyan")
    for name in created_list:
        table.add_row(name)
    console.print(table)
    console.print(f"\n共 {total} 个目录，[green]{created} 个新增 skill.yaml[/green]")


# ======================================================================
# uninstall - 从 Agent 卸载 skill
# ======================================================================

@cli.command()
@click.argument("skill_name")
@click.option("-a", "--agent", "agents", multiple=True, help="指定从哪些 Agent 卸载（可多次指定）")
def uninstall(skill_name: str, agents: tuple):
    """从本机 Agent 卸载指定 skill"""
    from skillmgr.config import get_enabled_agents, load_config
    from skillmgr.sync import get_sync_status, uninstall_skill_from_agent

    config = load_config()

    if agents:
        agent_list = list(agents)
    else:
        # 交互式：列出已安装该 skill 的 Agent
        from skillmgr.deploy_state import INSTALLED_STATUSES
        statuses, _ = get_sync_status(config)
        installed_agents = [
            s.agent_name for s in statuses
            if s.skill_name == skill_name and s.status in INSTALLED_STATUSES
        ]
        if not installed_agents:
            console.print(f"[dim]Skill '{skill_name}' 未安装在任何 Agent 上[/dim]")
            return
        console.print(f"\n[bold]Skill '{skill_name}' 已安装在以下 Agent：[/bold]")
        agent_list = []
        for name in installed_agents:
            if click.confirm(f"  从 {name} 卸载?", default=False):
                agent_list.append(name)
        if not agent_list:
            console.print("[dim]未选择任何 Agent，已取消[/dim]")
            return

    for agent_name in agent_list:
        changed, msg = uninstall_skill_from_agent(skill_name, agent_name, config)
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {msg}")


# ======================================================================
# agent - 以 Agent 为视角管理 skill
# ======================================================================

@cli.group()
def agent():
    """以 Agent 为视角管理 skill（针对某个 Agent 批量装/卸/更新）"""
    pass


def _agent_error(e: ValueError) -> None:
    console.print(f"[red]✗[/red] {e}")


@agent.command("list")
def agent_list():
    """列出所有 Agent：启用状态、skill 路径、已装 skill 数"""
    from skillmgr.config import load_config
    from skillmgr.sync import agent_installed_skills

    config = load_config()
    if not config.agents:
        console.print("[dim]暂无 Agent 配置，请先运行 skillmgr init[/dim]")
        return

    table = Table(title="Agent 列表")
    table.add_column("Agent", style="cyan")
    table.add_column("状态")
    table.add_column("Skill 路径", style="dim")
    table.add_column("已装", justify="right")

    for name, conf in config.agents.items():
        if conf.enabled:
            try:
                installed_count = len(agent_installed_skills(name, config))
            except ValueError as e:
                console.print(f"[red]✗[/red] {e}")
                continue
            table.add_row(name, "[green]已启用[/green]", conf.skill_path or "-", str(installed_count))
        else:
            table.add_row(name, "[dim]未启用[/dim]", conf.skill_path or "-", "-")
    console.print(table)


@agent.command("show")
@click.argument("agent_name")
def agent_show(agent_name: str):
    """查看某个 Agent 已安装的 skill 明细"""
    from skillmgr.registry import list_skills
    from skillmgr.config import load_config
    from skillmgr.sync import agent_installed_skills

    config = load_config()
    try:
        installed = agent_installed_skills(agent_name, config)
    except ValueError as e:
        return _agent_error(e)

    repo = {m.name: m for m in list_skills()}
    agent_conf = config.agents[agent_name]

    console.print(f"\n[bold cyan]{agent_name}[/bold cyan]  [dim]{agent_conf.skill_path}[/dim]\n")

    if not installed:
        console.print("[dim]未安装任何 skill[/dim]")
    else:
        table = Table(title=f"已安装 skill（{len(installed)}）")
        table.add_column("Skill", style="cyan")
        table.add_column("仓库版本", style="green")
        table.add_column("分类", style="yellow")
        table.add_column("来源")
        for name in installed:
            meta = repo.get(name)
            if meta:
                table.add_row(name, meta.version, meta.category or "-", "中心仓库")
            else:
                table.add_row(name, "-", "-", "[magenta]仓库外[/magenta]")
        console.print(table)

    repo_installed = [n for n in installed if n in repo]
    missing = len(repo) - len(repo_installed)
    if missing > 0:
        console.print(f"[dim]仓库中还有 {missing} 个 skill 未安装到 {agent_name}，"
                      f"可用 skillmgr agent install {agent_name} <skill> 安装[/dim]")


@agent.command("install")
@click.argument("agent_name")
@click.argument("skill_names", nargs=-1, required=True)
def agent_install(agent_name: str, skill_names: tuple):
    """批量部署 skill 到指定 Agent"""
    from skillmgr.config import load_config
    from skillmgr.sync import deploy_skill_to_agent, require_enabled_agent

    config = load_config()
    try:
        require_enabled_agent(agent_name, config)
    except ValueError as e:
        return _agent_error(e)

    for skill_name in skill_names:
        changed, msg = deploy_skill_to_agent(skill_name, agent_name, config)
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {msg}")


@agent.command("uninstall")
@click.argument("agent_name")
@click.argument("skill_names", nargs=-1, required=True)
@click.option("-y", "--yes", is_flag=True, help="跳过确认")
def agent_uninstall(agent_name: str, skill_names: tuple, yes: bool):
    """从指定 Agent 批量卸载 skill"""
    from skillmgr.config import load_config
    from skillmgr.sync import require_enabled_agent, uninstall_skill_from_agent

    config = load_config()
    try:
        require_enabled_agent(agent_name, config)
    except ValueError as e:
        return _agent_error(e)

    if not yes:
        console.print(f"\n[bold]将从 {agent_name} 卸载以下 skill：[/bold]")
        for name in skill_names:
            console.print(f"  - {name}")
        if not click.confirm("确认卸载?"):
            console.print("[dim]已取消[/dim]")
            return

    for skill_name in skill_names:
        changed, msg = uninstall_skill_from_agent(skill_name, agent_name, config)
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {msg}")


@agent.command("update")
@click.argument("agent_name")
@click.argument("skill_names", nargs=-1)
@click.option("--force", is_flag=True, help="强制覆盖（包括本地已修改/冲突/待确认/暂不管理）")
def agent_update(agent_name: str, skill_names: tuple, force: bool):
    """把该 Agent 已装的 skill 更新到仓库最新版（默认保护本地修改/冲突/待确认）"""
    from skillmgr.config import load_config
    from skillmgr.sync import update_agent_skills

    config = load_config()
    try:
        if force:
            results = update_agent_skills(agent_name, list(skill_names) or None, config, force=True)
        else:
            results = update_agent_skills(agent_name, list(skill_names) or None, config)
    except ValueError as e:
        return _agent_error(e)

    if not results:
        console.print(f"[dim]{agent_name} 没有可更新的 skill[/dim]")
        return

    changed_count = 0
    for skill_name, changed, msg in results:
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        if changed:
            changed_count += 1
        console.print(f"  {icon} {msg}")
    console.print(f"\n共处理 {len(results)} 项，{changed_count} 项有更新")


@agent.command("mirror")
@click.argument("agent_name")
@click.option("--from", "source_agent", required=True, help="来源 Agent（复制它的 skill 集合）")
@click.option("--prune", is_flag=True, help="同时卸载目标 Agent 中来源 Agent 没有的 skill")
@click.option("-y", "--yes", is_flag=True, help="跳过确认")
def agent_mirror(agent_name: str, source_agent: str, prune: bool, yes: bool):
    """把来源 Agent 的 skill 集合同步到目标 Agent（skillmgr agent mirror <目标> --from <来源>）"""
    from skillmgr.registry import list_skills
    from skillmgr.config import load_config
    from skillmgr.sync import require_enabled_agent, agent_installed_skills, mirror_agent

    config = load_config()
    try:
        require_enabled_agent(source_agent, config)
        require_enabled_agent(agent_name, config)
    except ValueError as e:
        return _agent_error(e)

    # 展示执行计划（不落盘）
    source_installed = set(agent_installed_skills(source_agent, config))
    target_installed = set(agent_installed_skills(agent_name, config))
    repo_names = {m.name for m in list_skills()}
    to_install = sorted(n for n in source_installed if n in repo_names)
    skipped = sorted(n for n in source_installed if n not in repo_names)
    to_remove = sorted(target_installed - source_installed) if prune else []

    console.print(f"\n[bold]计划：{source_agent} → {agent_name}[/bold]")
    console.print(f"  将部署 {len(to_install)} 个（来源已装且目标未装）")
    console.print(f"  将跳过 {len(skipped)} 个（不在中心仓库）")
    if prune:
        console.print(f"  [yellow]将卸载 {len(to_remove)} 个（目标有而来源没有）[/yellow]")
        if to_remove:
            for name in to_remove:
                console.print(f"    [yellow]- {name}[/yellow]")

    if not yes:
        if not click.confirm("确认执行?"):
            console.print("[dim]已取消[/dim]")
            return

    try:
        result = mirror_agent(source_agent, agent_name, prune=prune, config=config)
    except ValueError as e:
        return _agent_error(e)

    for name, changed, msg in result["installed"]:
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {msg}")
    for name in result["skipped"]:
        console.print(f"  [magenta]跳过 '{name}'：不在中心仓库[/magenta]")
    for name, changed, msg in result["uninstalled"]:
        icon = "[green]✓[/green]" if changed else "[dim]-[/dim]"
        console.print(f"  {icon} {msg}")

    total = len(result["installed"]) + len(result["uninstalled"]) + len(result["skipped"])
    console.print(f"\n共处理 {total} 项（部署 {len(result['installed'])}，"
                  f"卸载 {len(result['uninstalled'])}，跳过 {len(result['skipped'])}）")


# ======================================================================
# upstream - 上游更新源管理
# ======================================================================

@cli.group()
def upstream():
    """管理 skill 的可选上游更新源（检查/预览/拉取更新）"""
    pass


@upstream.command("check")
@click.argument("skill_names", nargs=-1)
def upstream_check(skill_names: tuple):
    """检查指定或全部 skill 的 Git 上游更新"""
    from skillmgr.upstream import check_upstreams

    console.print("[bold]正在并发检查上游更新源...[/bold]\n")
    try:
        report = check_upstreams(list(skill_names) or None)
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")
        return

    results = report["results"]
    summary = report["summary"]

    table = Table(title="上游检查结果")
    table.add_column("Skill", style="cyan")
    table.add_column("类型", style="dim")
    table.add_column("状态")
    table.add_column("详情")

    styles = {
        "update_available": "[yellow]有新版 ↑[/yellow]",
        "up_to_date": "[green]最新 ✓[/green]",
        "untracked_commit": "[magenta]未记基线[/magenta]",
        "hub_only": "[blue]平台来源[/blue]",
        "error": "[red]失败 ✗[/red]",
        "manual": "[dim]本地维护[/dim]",
    }

    shown = 0
    for name in sorted(results):
        item = results[name]
        if not skill_names and item["status"] == "manual":
            continue
        shown += 1
        table.add_row(name, item.get("type", ""), styles.get(item["status"], item["status"]), item.get("message", ""))

    if shown:
        console.print(table)
    console.print(
        f"\n共 {summary['total']} 个 skill："
        f"[yellow]{summary['update_available']} 有新版[/yellow]  "
        f"[green]{summary['up_to_date']} 最新[/green]  "
        f"[magenta]{summary['untracked_commit']} 未记基线[/magenta]  "
        f"[blue]{summary['hub_only']} 平台来源[/blue]  "
        f"[dim]{summary['manual']} 本地维护[/dim]  "
        f"[red]{summary['error']} 失败[/red]"
    )


@upstream.command("update")
@click.argument("skill_name")
@click.option("-y", "--yes", is_flag=True, help="跳过确认直接应用")
def upstream_update(skill_name: str, yes: bool):
    """拉取上游最新版本预览差异，确认后写入中心仓库"""
    from skillmgr.upstream import apply_upstream_update, pin_upstream_commit, preview_upstream_update

    try:
        prev = preview_upstream_update(skill_name)
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")
        return

    s = prev["summary"]
    console.print(f"\n[bold cyan]{skill_name}[/bold cyan]  [dim]{prev['url']} ({prev['ref']})[/dim]")
    console.print(f"  上游最新: [yellow]{(prev['remote_commit'] or '')[:8]}[/yellow]  {prev.get('commit_subject') or ''}")
    if prev["identical"]:
        console.print("[green]✓[/green] 裁剪后的受管文件与当前中心仓库完全一致")
        if yes or click.confirm("仅对齐记录上游 commit 号?", default=True):
            res = pin_upstream_commit(skill_name, prev["remote_commit"])
            console.print(f"[green]✓[/green] {res['message']}")
        return

    console.print(f"  文件差异: +{s['added']} 新增 · ~{s['modified']} 修改 · -{s['removed']} 删除（相同 {s['unchanged']}）")
    for f in prev["files"][:20]:
        console.print(f"    - [{f['change_type']}] {f['path']}")
    if len(prev["files"]) > 20:
        console.print(f"    ... 等共 {len(prev['files'])} 个变更文件")

    if not yes and not click.confirm("确认应用上游更新到中心仓库?", default=False):
        console.print("[dim]已取消[/dim]")
        return

    try:
        res = apply_upstream_update(skill_name)
        console.print(f"[green]✓[/green] {res['message']}")
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")


@upstream.command("set")
@click.argument("skill_name")
@click.option("--url", default="", help="Git 仓库地址（留空且配合 --clear 设为本地维护）")
@click.option("--ref", default="main", help="分支或 tag（默认 main）")
@click.option("--subdir", default="", help="仓库内子目录（monorepo 适用）")
@click.option("--exclude", "excludes", multiple=True, help="剔除模式，可多次指定")
@click.option("--clear", is_flag=True, help="清除上游源，改为本地维护")
def upstream_set(skill_name: str, url: str, ref: str, subdir: str, excludes: tuple, clear: bool):
    """为指定 skill 设置或清除上游更新源"""
    from skillmgr.models import SkillSource
    from skillmgr.upstream import update_skill_source

    try:
        if clear:
            res = update_skill_source(skill_name, None)
        else:
            if not url.strip():
                console.print("[red]✗[/red] 请提供 --url 或使用 --clear")
                return
            src = SkillSource(type="git", url=url.strip(), ref=ref.strip() or "main", subdir=subdir.strip(), exclude=list(excludes))
            res = update_skill_source(skill_name, src)
        console.print(f"[green]✓[/green] {res['message']}")
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")


# ======================================================================
# usage - 统计本地各 Agent 的 skill 使用情况
# ======================================================================

@cli.command()
@click.option("-a", "--agent", "agent_name", default=None, help="只统计指定 Agent")
@click.option("--unused", is_flag=True, help="只显示 0 次使用的已装 skill")
@click.option("--stale-days", default=None, type=int, help="只显示超过指定天数未使用的 skill（含 0 次使用）")
@click.option("--refresh", is_flag=True, help="忽略本地增量缓存，强制全量重扫日志")
def usage(agent_name: str | None, unused: bool, stale_days: int | None, refresh: bool):
    """只读分析本机各 Agent 会话日志，统计 skill 使用频率与僵尸/低频清单"""
    from skillmgr.config import load_config
    from skillmgr.usage import analyze_usage

    config = load_config()
    console.print("[bold]正在只读分析本机 Agent 会话日志...[/bold]\n")
    report = analyze_usage(config, force_refresh=refresh, agent_filter=agent_name)
    s = report["summary"]

    # 1. Agent 利用率总览表
    ag_table = Table(title="各 Agent Skill 利用率总览")
    ag_table.add_column("Agent", style="cyan")
    ag_table.add_column("数据源", style="dim")
    ag_table.add_column("已装", justify="right")
    ag_table.add_column("用过", justify="right", style="green")
    ag_table.add_column("0 次使用", justify="right", style="yellow")
    ag_table.add_column("利用率", justify="right")
    ag_table.add_column("总调用", justify="right")

    for a in report["agents"]:
        if not a["supported"]:
            ag_table.add_row(a["agent"], "[dim]无本地日志[/dim]", str(a["installed_count"]), "-", "-", "-", "-")
        else:
            ag_table.add_row(
                a["agent"],
                f"{a['log_files_count']} 日志",
                str(a["installed_count"]),
                str(a["used_count"]),
                str(a["unused_count"]),
                f"{a['utilization_rate']:.1f}%",
                str(a["total_calls"]),
            )
    console.print(ag_table)
    console.print(
        f"\n可观测 Agent {s['supported_agents']}/{s['total_agents']} 个，"
        f"总已装槽位 {s['total_installed_slots']}："
        f"[green]{s['used_slots']} 已用（{s['utilization_rate']:.1f}%）[/green] · "
        f"[yellow]{s['unused_slots']} 从未用过[/yellow] · "
        f"[magenta]{s['stale_30d_slots']} 超 30 天未用[/magenta]\n"
    )

    # 2. 明细清单
    if unused or stale_days is not None:
        entries = [e for e in report["entries"] if e["supported"]]
        if unused:
            entries = [e for e in entries if e["calls"] == 0]
        elif stale_days is not None:
            entries = [
                e for e in entries
                if e["calls"] == 0 or (e["days_since_used"] is not None and e["days_since_used"] >= stale_days)
            ]
        title = "0 次使用的 Skill" if unused else f"超过 {stale_days} 天未使用的 Skill"
        t = Table(title=f"{title}（共 {len(entries)} 项）")
        t.add_column("Agent", style="yellow")
        t.add_column("Skill", style="cyan")
        t.add_column("分类", style="dim")
        t.add_column("会话数", justify="right")
        t.add_column("最近使用", style="dim")
        for e in entries[:80]:
            t.add_row(
                e["agent"],
                e["skill_name"],
                e["category"] or "-",
                str(e["sessions"]),
                (e["last_used_at"] or "从未")[:16],
            )
        console.print(t)
        if len(entries) > 80:
            console.print(f"[dim]... 仅展示前 80 项（共 {len(entries)} 项），可在 Web Dashboard「使用统计」中筛选并一键瘦身[/dim]")
    else:
        top = [x for x in report["by_skill"] if x["total_calls"] > 0][:20]
        if top:
            t = Table(title="高频使用 Skill Top 20（跨 Agent 聚合）")
            t.add_column("Skill", style="cyan")
            t.add_column("会话数", justify="right", style="green")
            t.add_column("调用/读取", justify="right")
            t.add_column("活跃 Agent", style="yellow")
            t.add_column("最近使用", style="dim")
            for x in top:
                t.add_row(
                    x["skill_name"],
                    str(x["total_sessions"]),
                    str(x["total_calls"]),
                    ", ".join(x["used_agents"]),
                    (x["last_used_at"] or "-")[:16],
                )
            console.print(t)


# ======================================================================
# remove - 删除 skill
# ======================================================================

@cli.command()
@click.argument("names", nargs=-1, required=True)
@click.option("--uninstall", is_flag=True, help="同时从本机所有已安装的 Agent 目录中卸载")
@click.option("--yes", "-y", is_flag=True, help="跳过确认")
def remove(names: tuple[str, ...], uninstall: bool, yes: bool):
    """从中心仓库删除一个或多个 skill（可选联动卸载本机 Agent）"""
    from skillmgr.config import load_config
    from skillmgr.sync import delete_repo_skills

    config = load_config()
    name_list = list(names)
    action_desc = "从中心仓库删除并同时卸载本机 Agent 副本" if uninstall else "仅从中心仓库删除（保留本机 Agent 本地副本）"
    if not yes:
        console.print(f"[yellow]即将{action_desc}：[/yellow] {', '.join(name_list)}")
        if not click.confirm("确认继续吗?", default=False):
            console.print("[dim]已取消[/dim]")
            return

    try:
        res = delete_repo_skills(name_list, uninstall_from_agents=uninstall, config=config)
    except ValueError as e:
        console.print(f"[red]✗[/red] {e}")
        return

    for n in res["deleted"]:
        console.print(f"  [green]✓[/green] 已从中心仓库删除: {n}")
    for u in res["uninstalled"]:
        icon = "[green]✓[/green]" if u["changed"] else "[dim]-[/dim]"
        console.print(f"  {icon} {u['message']}")
    for n in res["not_found"]:
        console.print(f"  [yellow]![/yellow] 未找到: {n}")
    if res["deleted"]:
        console.print("[dim]提示: 运行 skillmgr push 可将删除同步到远端 Git 仓库[/dim]")


# ======================================================================
# web - 启动 Web Dashboard
# ======================================================================

@cli.command()
@click.option("-p", "--port", default=8765, help="端口号")
@click.option("-h", "--host", default="127.0.0.1", help="监听地址")
def web(port: int, host: str):
    """启动 Web Dashboard"""
    import uvicorn

    console.print(f"[bold]启动 Web Dashboard...[/bold]")
    console.print(f"  地址: http://{host}:{port}")
    console.print("[dim]Ctrl+C 停止[/dim]\n")
    uvicorn.run("skillmgr.web.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    cli()
