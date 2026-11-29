"""Web Dashboard - API 路由"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from skillmgr.config import get_enabled_agents, load_config
from skillmgr.deploy_state import set_scan_ignored
from skillmgr.forks import diff_skill_fork, list_skill_forks, resolve_skill_fork
from skillmgr.models import SkillMeta, SkillSource
from skillmgr.registry import (
    apply_scan_selection,
    list_skills,
    load_skill,
    preview_agent_skill_content,
    preview_scan,
    scan_and_import,
    sync_all_meta,
    update_skill,
)
from skillmgr.upstream import (
    apply_upstream_update,
    check_upstreams,
    load_upstream_cache,
    pin_upstream_commit,
    preview_upstream_update,
    update_skill_source,
)
from skillmgr.usage import analyze_usage
from skillmgr.sync import (
    agent_installed_skills,
    delete_repo_skills,
    deploy_batch,
    deploy_skill,
    deploy_skill_to_agent,
    diff_agent_skill,
    generate_device_report,
    get_sync_status,
    load_all_device_reports,
    load_device_report,
    mirror_agent,
    resolve_agent_skill,
    save_device_report,
    uninstall_skill_from_agent,
    update_agent_skills,
)
from skillmgr.git_ops import commit_and_push_detailed, git_pull, git_pull_detailed
from skillmgr.skill_history import get_skill_last_updates
from skillmgr.sync_history import (
    SyncRecord,
    append_sync_record,
    load_sync_history,
)

router = APIRouter()


def _serialize_skills(skills: list[SkillMeta]) -> list[dict]:
    """为 Skill 元数据附加 Git 最后提交时间。"""

    updates = get_skill_last_updates([skill.name for skill in skills])
    return [
        {**skill.model_dump(), "last_updated_at": updates.get(skill.name)}
        for skill in skills
    ]


# ------------------------------------------------------------------
# Skills
# ------------------------------------------------------------------

@router.get("/skills")
async def api_list_skills():
    """列出所有 skill"""
    skills = list_skills()
    return _serialize_skills(skills)


@router.get("/skills/{name}")
async def api_get_skill(name: str):
    """获取 skill 详情"""
    skill = load_skill(name)
    if skill is None:
        raise HTTPException(status_code=404, detail=f"Skill '{name}' not found")
    return {
        "meta": skill.meta.model_dump(),
        "content": skill.content,
    }


class SkillMetaPatch(BaseModel):
    category: str | None = None
    description: str | None = None
    tags: list[str] | None = None


@router.patch("/skills/{name}/meta")
async def api_patch_skill_meta(name: str, req: SkillMetaPatch):
    """更新 skill 元数据（分类/描述/标签）"""
    try:
        skill = update_skill(
            name,
            description=req.description,
            tags=req.tags,
            category=req.category,
        )
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Skill '{name}' not found")
    return {"success": True, "meta": skill.meta.model_dump()}


class DeleteRepoSkillsRequest(BaseModel):
    skill_names: list[str]
    uninstall_from_agents: bool = False


@router.post("/skills/delete")
async def api_delete_skills(req: DeleteRepoSkillsRequest):
    """批量从中心仓库删除 skill（可选同时从本机已安装 Agent 卸载）"""
    if not req.skill_names:
        raise HTTPException(status_code=400, detail="请至少选择一个要删除的 skill")
    config = load_config()
    try:
        return delete_repo_skills(
            req.skill_names,
            uninstall_from_agents=req.uninstall_from_agents,
            config=config,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/skills/{name}")
async def api_delete_skill(name: str, uninstall_from_agents: bool = False):
    """从中心仓库删除单个 skill（可选同时从本机已安装 Agent 卸载）"""
    config = load_config()
    try:
        result = delete_repo_skills(
            [name],
            uninstall_from_agents=uninstall_from_agents,
            config=config,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not result["deleted"]:
        raise HTTPException(status_code=404, detail=f"Skill '{name}' not found")
    return result


# ------------------------------------------------------------------
# Devices
# ------------------------------------------------------------------

@router.get("/devices")
async def api_list_devices():
    """列出所有注册设备"""
    reports = load_all_device_reports()
    return [r.model_dump() for r in reports]


@router.get("/devices/{device_id}")
async def api_get_device(device_id: str):
    """获取单个设备详情"""
    report = load_device_report(device_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")
    return report.model_dump()


# ------------------------------------------------------------------
# Status
# ------------------------------------------------------------------

@router.get("/status")
async def api_sync_status():
    """获取当前设备的同步状态"""
    config = load_config()
    statuses, enabled_agents = get_sync_status(config)
    return {
        "device": config.device.model_dump(),
        "statuses": [s.model_dump() for s in statuses],
        "enabled_agents": enabled_agents,
    }


@router.get("/overview")
async def api_overview():
    """获取全局概览：所有 skill + 所有设备 + 当前设备状态"""
    config = load_config()
    skills = list_skills()
    devices = load_all_device_reports()
    # 当前设备用实时扫描结果覆盖旧报告，避免配置变更后侧边栏数据过期
    current_report = generate_device_report(config)
    devices = [current_report if d.device_id == config.device.id else d for d in devices]
    if all(d.device_id != config.device.id for d in devices):
        devices.append(current_report)
    statuses, enabled_agents = get_sync_status(config)
    agent_paths = {name: conf.skill_path for name, conf in get_enabled_agents(config).items()}
    return {
        "current_device": config.device.model_dump(),
        "skills": _serialize_skills(skills),
        "devices": [d.model_dump() for d in devices],
        "local_status": [s.model_dump() for s in statuses],
        "enabled_agents": enabled_agents,
        "agent_paths": agent_paths,
    }


# ------------------------------------------------------------------
# Actions
# ------------------------------------------------------------------

class DeployRequest(BaseModel):
    skill_name: str | None = None
    skill_names: list[str] | None = None
    agent_name: str | None = None
    agent_names: list[str] | None = None
    deploy_all: bool = False


@router.post("/deploy")
async def api_deploy(req: DeployRequest):
    """部署 skill"""
    config = load_config()

    try:
        if req.deploy_all:
            results = deploy_batch(config=config)
            return {
                "results": [
                    {"skill": s, "agent": a, "changed": c, "message": m}
                    for s, a, c, m in results
                ]
            }

        # 批量部署：多个 skill + 多个 agent
        if req.skill_names:
            results = deploy_batch(req.skill_names, req.agent_names, config)
            return {
                "results": [
                    {"skill": s, "agent": a, "changed": c, "message": m}
                    for s, a, c, m in results
                ]
            }

        if not req.skill_name:
            raise HTTPException(status_code=400, detail="请指定 skill_name / skill_names 或设置 deploy_all=true")

        # 单个 skill 部署
        agent_list = [req.agent_name] if req.agent_name else (req.agent_names or None)
        results = deploy_skill(req.skill_name, agent_list, config)
        return {
            "results": [
                {"agent": a, "changed": c, "message": m}
                for a, c, m in results
            ]
        }
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"部署文件操作失败: {e}")


@router.post("/sync/push")
async def api_push():
    """推送到远程仓库"""
    config = load_config()
    record = commit_and_push_detailed(
        f"[{config.device.id}] dashboard sync",
        config.repo.branch,
        device_id=config.device.id,
    )
    record = _persist_record(record)
    return {
        "success": record.status == "success",
        "message": record.message,
        "record": record.model_dump(),
    }


@router.post("/sync/pull")
async def api_pull():
    """从远程仓库拉取"""
    config = load_config()
    record = git_pull_detailed(
        config.repo.branch,
        device_id=config.device.id,
    )
    record = _persist_record(record)
    return {
        "success": record.status == "success",
        "message": record.message,
        "record": record.model_dump(),
    }


def _persist_record(record: SyncRecord) -> SyncRecord:
    warning = append_sync_record(record)
    if warning:
        record.warning = warning
    return record


def _validate_history_limit(limit: int) -> int:
    if not 1 <= limit <= 50:
        raise HTTPException(
            status_code=422,
            detail="limit must be between 1 and 50",
        )
    return limit


@router.get("/sync/history")
async def api_sync_history(limit: int = 50):
    """读取最近的 Web Pull/Push 记录。"""

    records, warning = load_sync_history(_validate_history_limit(limit))
    return {
        "records": [record.model_dump() for record in records],
        "warning": warning,
    }


@router.post("/report")
async def api_report():
    """上报本设备状态"""
    report = generate_device_report()
    filepath = save_device_report(report)
    return {"success": True, "message": f"报告已保存: {filepath}", "report": report.model_dump()}


@router.post("/scan")
async def api_scan():
    """扫描所有 Agent 目录，批量导入 skill 到中心仓库"""
    config = load_config()
    results = scan_and_import(config)
    added = sum(1 for r in results if r["action"] == "added")
    updated = sum(1 for r in results if r["action"] == "updated")
    skipped = sum(1 for r in results if r["action"] == "skipped")
    forked_items = [r for r in results if r["action"] == "forked"]
    review_items = [r for r in results if r["action"] == "needs_review"]
    return {
        "success": True,
        "results": results,
        "summary": {
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "forked": len(forked_items),
            "forked_list": [{"name": r["name"], "forked_as": r.get("forked_as")} for r in forked_items],
            "needs_review": len(review_items),
            "needs_review_list": [
                {"name": r["name"], "agents": r.get("agents", []), "reason": r.get("reason", "")}
                for r in review_items
            ],
            "total": len(results),
        },
    }


@router.post("/scan/preview")
async def api_scan_preview():
    """只读扫描所有 Agent 目录，返回待人工审核的导入与回写预览（不修改仓库）"""
    config = load_config()
    try:
        return {"success": True, **preview_scan(config)}
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"扫描读取失败: {e}")


@router.get("/scan/inspect")
async def api_scan_inspect(skill_name: str, agent_name: str):
    """预览尚未入库的新 skill 内容与受管文件清单"""
    config = load_config()
    try:
        return preview_agent_skill_content(skill_name, agent_name, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"读取失败: {e}")


class ScanApplyItem(BaseModel):
    name: str
    action: str  # add | update
    source_agent: str


class ScanApplyRequest(BaseModel):
    items: list[ScanApplyItem]


@router.post("/scan/apply")
async def api_scan_apply(req: ScanApplyRequest):
    """仅对用户审核勾选的扫描项执行导入或回写中心仓库"""
    if not req.items:
        raise HTTPException(status_code=400, detail="请至少选择一项要导入或回写的 skill")
    config = load_config()
    try:
        results = apply_scan_selection([i.model_dump() for i in req.items], config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"写入失败: {e}")

    added = sum(1 for r in results if r["action"] == "added")
    updated = sum(1 for r in results if r["action"] == "updated")
    return {
        "success": True,
        "message": f"导入完成: 新增 {added} 个，回写更新 {updated} 个",
        "results": results,
        "summary": {"added": added, "updated": updated, "total": len(results)},
    }


class ScanIgnoreRequest(BaseModel):
    agent_name: str
    skill_name: str
    ignored: bool = True


@router.post("/scan/ignore")
async def api_scan_ignore(req: ScanIgnoreRequest):
    """按具体 Agent + skill 标记或取消扫描忽略"""
    set_scan_ignored(req.agent_name, req.skill_name, ignored=req.ignored)
    msg = (
        f"已忽略 {req.agent_name}/{req.skill_name}（后续扫描不再提示导入）"
        if req.ignored
        else f"已恢复 {req.agent_name}/{req.skill_name} 的扫描提示"
    )
    return {"success": True, "message": msg}


@router.post("/sync-meta")
async def api_sync_meta():
    """遍历 skills/ 所有目录，补全缺失的 skill.yaml"""
    summary = sync_all_meta()
    return {"success": True, "summary": summary}


class GetSkillRequest(BaseModel):
    skill_name: str
    agent_name: str | None = None


@router.post("/get")
async def api_get_skill_action(req: GetSkillRequest):
    """从 GitHub 拉取最新，再部署指定 skill 到本机 Agent"""
    from skillmgr.registry import load_skill as _load_skill, list_skills as _list_skills

    config = load_config()

    # Step 1: Pull
    ok, pull_msg = git_pull(config.repo.branch)
    if not ok:
        return {"success": False, "message": f"Pull failed: {pull_msg}"}

    # Step 2: Check skill exists
    skill = _load_skill(req.skill_name)
    if skill is None:
        all_names = [m.name for m in _list_skills()]
        similar = [n for n in all_names if req.skill_name.lower() in n.lower()][:5]
        return {"success": False, "message": f"Skill '{req.skill_name}' not found", "suggestions": similar}

    # Step 3: Deploy
    agent_list = [req.agent_name] if req.agent_name else None
    results = deploy_skill(req.skill_name, agent_list, config)
    changed_count = sum(1 for _, c, _ in results if c)
    return {
        "success": True,
        "message": f"Deployed '{req.skill_name}': {changed_count} agents updated",
        "results": [{"agent": a, "changed": c, "message": m} for a, c, m in results],
    }


class UninstallRequest(BaseModel):
    skill_name: str | None = None
    skill_names: list[str] | None = None  # 批量卸载（与 skill_name 二选一）
    agent_name: str


@router.post("/uninstall")
async def api_uninstall(req: UninstallRequest):
    """从指定 Agent 卸载 skill（skill_names 支持批量）"""
    config = load_config()
    names = req.skill_names if req.skill_names else ([req.skill_name] if req.skill_name else None)
    if not names:
        raise HTTPException(status_code=400, detail="请指定 skill_name 或 skill_names")

    results = []
    for skill_name in names:
        changed, msg = uninstall_skill_from_agent(skill_name, req.agent_name, config)
        results.append({"skill": skill_name, "changed": changed, "message": msg})
    changed_count = sum(1 for r in results if r["changed"])
    return {
        "success": changed_count > 0,
        "message": f"已从 {req.agent_name} 卸载 {changed_count}/{len(results)} 个 skill",
        "results": results,
    }


# ------------------------------------------------------------------
# Agent 视角操作
# ------------------------------------------------------------------

class AgentUpdateRequest(BaseModel):
    skill_names: list[str] | None = None  # None = 更新该 Agent 全部已装 skill
    force: bool = False
    outdated_only: bool = False


@router.post("/agents/{agent_name}/update")
async def api_agent_update(agent_name: str, req: AgentUpdateRequest):
    """把指定 Agent 已装的 skill 更新到仓库最新版（默认保护本地修改/冲突/待确认/暂不管理）"""
    config = load_config()
    try:
        if req.outdated_only:
            results = update_agent_skills(
                agent_name, req.skill_names, config, force=req.force, outdated_only=True
            )
        elif req.force:
            results = update_agent_skills(agent_name, req.skill_names, config, force=True)
        else:
            results = update_agent_skills(agent_name, req.skill_names, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    changed_count = sum(1 for _, c, _ in results if c)
    protected_count = sum(
        1 for _, c, m in results
        if not c and ("已跳过保护" in m or "暂不管理" in m)
    )
    msg = f"{agent_name} 更新完成: {changed_count} 项有更新 / {len(results)} 项处理"
    if protected_count > 0:
        msg += f"（{protected_count} 项受保护跳过，请在「待确认 & 副本」查看）"
    return {
        "success": True,
        "message": msg,
        "protected_skipped": protected_count,
        "results": [{"skill": s, "changed": c, "message": m} for s, c, m in results],
    }


class AgentMirrorRequest(BaseModel):
    source_agent: str
    prune: bool = False


@router.post("/agents/{agent_name}/mirror")
async def api_agent_mirror(agent_name: str, req: AgentMirrorRequest):
    """把来源 Agent 的 skill 集合同步到指定 Agent"""
    config = load_config()
    try:
        result = mirror_agent(req.source_agent, agent_name, prune=req.prune, config=config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return {
        "success": True,
        "message": (
            f"{req.source_agent} → {agent_name}: 部署 {len(result['installed'])}，"
            f"卸载 {len(result['uninstalled'])}，跳过 {len(result['skipped'])}"
        ),
        "installed": [{"skill": s, "changed": c, "message": m} for s, c, m in result["installed"]],
        "uninstalled": [{"skill": s, "changed": c, "message": m} for s, c, m in result["uninstalled"]],
        "skipped": result["skipped"],
    }


@router.get("/agents/{agent_name}/skills")
async def api_agent_skills(agent_name: str):
    """列出指定 Agent 已安装的 skill（实时扫描）"""
    config = load_config()
    try:
        installed = agent_installed_skills(agent_name, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"agent": agent_name, "installed_skills": installed}


# ------------------------------------------------------------------
# Diff 与待确认 / 冲突解决
# ------------------------------------------------------------------

@router.get("/diff")
async def api_diff(skill_name: str, agent_name: str, full: bool = False):
    """查看中心仓库与指定 Agent 本地 skill 的文件差异"""
    config = load_config()
    try:
        if full:
            return diff_agent_skill(skill_name, agent_name, config, full=True)
        return diff_agent_skill(skill_name, agent_name, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"文件读取失败: {e}")


class ResolveSkillRequest(BaseModel):
    skill_name: str
    agent_name: str
    action: str  # use_repo | use_local | ignore | unignore


@router.post("/resolve")
async def api_resolve(req: ResolveSkillRequest):
    """解决待确认 / 本地已修改 / 双端冲突 / 暂不管理状态"""
    config = load_config()
    try:
        return resolve_agent_skill(req.skill_name, req.agent_name, req.action, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"文件操作失败: {e}")


# ------------------------------------------------------------------
# 设备副本（<skill>-<device_id>）清理
# ------------------------------------------------------------------

@router.get("/forks")
async def api_list_forks():
    """列出中心仓库中所有设备副本及其与主版本的差异摘要"""
    config = load_config()
    return {"forks": list_skill_forks(config)}


@router.get("/forks/{fork_name}/diff")
async def api_fork_diff(fork_name: str, full: bool = False):
    """查看指定设备副本与主版本的完整文件 diff"""
    config = load_config()
    try:
        if full:
            return diff_skill_fork(fork_name, config, full=True)
        return diff_skill_fork(fork_name, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"文件读取失败: {e}")


class ResolveForkRequest(BaseModel):
    action: str  # adopt | discard


@router.post("/forks/{fork_name}/resolve")
async def api_resolve_fork(fork_name: str, req: ResolveForkRequest):
    """采纳设备副本覆盖主版本并删除副本，或直接丢弃副本"""
    config = load_config()
    try:
        return resolve_skill_fork(fork_name, req.action, config)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"文件操作失败: {e}")


# ------------------------------------------------------------------
# 上游更新源（可选 source）检查、预览、应用与配置
# ------------------------------------------------------------------

@router.get("/upstream/cache")
async def api_upstream_cache():
    """读取本机缓存的上游检查结果（秒返回，不发网络请求）"""
    return {"skills": load_upstream_cache()}


class UpstreamCheckRequest(BaseModel):
    skill_names: list[str] | None = None


@router.post("/upstream/check")
async def api_upstream_check(req: UpstreamCheckRequest):
    """实时并发检查指定或全部 skill 的 Git 上游更新"""
    try:
        report = check_upstreams(req.skill_names)
        return {"success": True, **report}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/upstream/{name}/preview")
async def api_upstream_preview(name: str, full: bool = False):
    """浅克隆上游仓库并按 exclude 裁剪，返回与中心仓库的左右对比 Diff"""
    try:
        return preview_upstream_update(name, full=full)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"上游预览失败: {e}")


@router.post("/upstream/{name}/apply")
async def api_upstream_apply(name: str):
    """确认应用上游最新版本到中心仓库（保留原有 skill.yaml 元数据）"""
    try:
        return apply_upstream_update(name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"上游写入失败: {e}")


class UpstreamPinRequest(BaseModel):
    commit: str | None = None


@router.post("/upstream/{name}/pin")
async def api_upstream_pin(name: str, req: UpstreamPinRequest):
    """仅对齐记录上游最新 commit（不改文件，适用于 monorepo 无关变动）"""
    try:
        return pin_upstream_commit(name, req.commit)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class SkillSourcePatch(BaseModel):
    type: str = "manual"  # git | clawhub | skillhub | manual
    url: str = ""
    ref: str = "main"
    subdir: str = ""
    commit: str = ""
    slug: str = ""
    version: str = ""
    exclude: list[str] = []
    note: str = ""


@router.patch("/skills/{name}/source")
async def api_patch_skill_source(name: str, req: SkillSourcePatch):
    """设置、修改或清除某个 skill 的上游更新源"""
    try:
        if req.type == "manual":
            return update_skill_source(name, None)
        if req.type == "git" and not req.url.strip():
            raise ValueError("Git 更新源必须提供仓库 URL")
        src = SkillSource(**req.model_dump())
        return update_skill_source(name, src)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ------------------------------------------------------------------
# 本地各 Agent Skill 使用情况统计与一键瘦身
# ------------------------------------------------------------------

@router.get("/usage")
async def api_usage(agent: str | None = None, refresh: bool = False):
    """只读统计本地各 Agent 的 skill 使用情况（默认走增量缓存，refresh=true 强制重扫）"""
    config = load_config()
    try:
        return analyze_usage(config, force_refresh=refresh, agent_filter=agent)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"读取日志失败: {e}")


class BulkCleanupItem(BaseModel):
    agent_name: str
    skill_name: str


class BulkCleanupRequest(BaseModel):
    items: list[BulkCleanupItem]


@router.post("/usage/cleanup")
async def api_usage_cleanup(req: BulkCleanupRequest):
    """一键瘦身：按勾选的 (agent, skill) 批量从对应 Agent 卸载（中心仓库保留不动）"""
    if not req.items:
        raise HTTPException(status_code=400, detail="请至少选择一项要卸载的 skill")
    config = load_config()
    results = []
    for item in req.items:
        changed, msg = uninstall_skill_from_agent(item.skill_name, item.agent_name, config)
        results.append({
            "agent": item.agent_name,
            "skill": item.skill_name,
            "changed": changed,
            "message": msg,
        })
    removed = sum(1 for r in results if r["changed"])
    return {
        "success": removed > 0,
        "message": f"一键瘦身完成：已从本机 Agent 卸载 {removed}/{len(results)} 项（中心仓库完好保留）",
        "results": results,
    }
