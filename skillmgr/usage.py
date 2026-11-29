"""多 Agent 本地 Skill 使用情况只读统计引擎。

特点：
- 完全只读，绝不修改任何 Agent 的会话日志或数据库。
- 支持 10 个 Agent：zcode / claude / obsidian / codex / qoder / qoder-cn / workbuddy / dsh / qwenpaw / antigravity。
- 文件级增量缓存于 `.skillmgr/usage-cache.json`（已被 .gitignore 忽略），只存聚合计数与时间戳，不存任何对话正文。
- 自动建立 `SKILL.md` frontmatter `name` → 目录名 别名映射，确保 `Skill` 工具调用与目录名准确归并。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from skillmgr.config import ROOT_DIR, SKILLS_DIR, get_enabled_agents, load_config
from skillmgr.models import AppConfig
from skillmgr.registry import _find_skill_md, _parse_frontmatter, list_skills
from skillmgr.sync import agent_installed_skills

USAGE_CACHE_FILE = ROOT_DIR / ".skillmgr" / "usage-cache.json"
_CACHE_LOCK = threading.RLock()
_CACHE_VERSION = 2

# 显式调用 skill 的工具名（小写）
_EXPLICIT_SKILL_TOOLS = frozenset({
    "skill",
    "load_skill",
    "use_skill",
    "invoke_skill",
    "run_skill",
})


# ---------------------------------------------------------------------------
# Zstd 解压辅助（优先 zstandard，其次 Python 3.14+ compression.zstd）
# ---------------------------------------------------------------------------

def _decompress_zstd_text(file_path: Path) -> str:
    try:
        import zstandard
        dctx = zstandard.ZstdDecompressor()
        with open(file_path, "rb") as fh:
            with dctx.stream_reader(fh) as reader:
                return reader.read().decode("utf-8", errors="ignore")
    except ImportError:
        pass
    try:
        from compression import zstd  # type: ignore[import-not-found]
        return zstd.decompress(file_path.read_bytes()).decode("utf-8", errors="ignore")
    except Exception:
        return ""
    except Exception:
        return ""


def _read_text_auto(file_path: Path) -> str:
    suf = file_path.suffix.lower()
    if suf in (".zst", ".zstd"):
        try:
            return _decompress_zstd_text(file_path)
        except Exception:
            return ""
    try:
        return file_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# 时间戳解析与规范化
# ---------------------------------------------------------------------------

def _parse_timestamp_sec(val: Any, fallback_sec: float = 0.0) -> float:
    if val is None or val == "":
        return fallback_sec
    if isinstance(val, (int, float)):
        num = float(val)
        if num <= 0:
            return fallback_sec
        if num > 1e14:  # 微秒
            return num / 1e6
        if num > 1e11:  # 毫秒
            return num / 1e3
        return num
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return fallback_sec
        if s.isdigit():
            return _parse_timestamp_sec(int(s), fallback_sec)
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt.timestamp()
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(s[:19], fmt).timestamp()
            except ValueError:
                continue
    return fallback_sec


def _sec_to_iso(ts: float | None) -> str | None:
    if not ts or ts <= 0:
        return None
    try:
        return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError):
        return None


def _sec_to_day(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        return ""


# ---------------------------------------------------------------------------
# 增量文件缓存
# ---------------------------------------------------------------------------

def _load_usage_cache(cache_file: Path | None = None) -> dict[str, dict]:
    path = cache_file or USAGE_CACHE_FILE
    with _CACHE_LOCK:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == _CACHE_VERSION and isinstance(data.get("files"), dict):
                return dict(data["files"])
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
        return {}


def _save_usage_cache(files_cache: dict[str, dict], cache_file: Path | None = None) -> None:
    path = cache_file or USAGE_CACHE_FILE
    temp_path: Path | None = None
    with _CACHE_LOCK:
        payload = {
            "version": _CACHE_VERSION,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "files": files_cache,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix="usage-cache-", suffix=".tmp")
            temp_path = Path(temp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            temp_path = None
        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Frontmatter 别名归并（Skill 工具常传 frontmatter name，而非目录名）
# ---------------------------------------------------------------------------

def _build_alias_map(installed_by_agent: dict[str, list[str]], config: AppConfig) -> dict[str, str]:
    """构建 alias_lower -> canonical_dir_name 映射表。"""
    aliases: dict[str, str] = {}

    def _register_dir(skill_dir: Path, dir_name: str) -> None:
        aliases.setdefault(dir_name.lower(), dir_name)
        md = _find_skill_md(skill_dir)
        if md is not None:
            try:
                head = md.read_text(encoding="utf-8", errors="ignore")[:2000]
                fm = _parse_frontmatter(head)
                fm_name = fm.get("name")
                if isinstance(fm_name, str) and fm_name.strip():
                    aliases.setdefault(fm_name.strip().lower(), dir_name)
            except OSError:
                pass

    # 1. 优先索引中心仓库
    if SKILLS_DIR.is_dir():
        for d in sorted(SKILLS_DIR.iterdir(), key=lambda p: p.name):
            if d.is_dir():
                _register_dir(d, d.name)

    # 2. 补充各已启用 Agent 上的仓库外 skill
    enabled = get_enabled_agents(config)
    for agent_name, skill_names in installed_by_agent.items():
        conf = enabled.get(agent_name)
        if not conf:
            continue
        root = conf.resolved_path()
        for name in skill_names:
            d = root / name
            if d.is_dir():
                _register_dir(d, name)

    return aliases


def _canonicalize_skill(raw_name: str, aliases: dict[str, str], installed_set: set[str]) -> str:
    cleaned = raw_name.strip().strip("/\\")
    if not cleaned:
        return ""
    if cleaned in installed_set:
        return cleaned
    low = cleaned.lower()
    if low in aliases:
        return aliases[low]
    # 处理带命名空间前缀的调用（如 "plugin:skill-name"）
    if ":" in cleaned:
        tail = cleaned.rsplit(":", 1)[-1].strip()
        if tail in installed_set:
            return tail
        if tail.lower() in aliases:
            return aliases[tail.lower()]
    return cleaned


# ---------------------------------------------------------------------------
# 通用事件记录器
# ---------------------------------------------------------------------------

def _new_bucket() -> dict[str, Any]:
    return {"calls": 0, "sessions": set(), "last_ts": 0.0, "daily": defaultdict(int)}


def _record_hit(
    acc: dict[str, dict[str, Any]],
    skill_name: str,
    session_id: str,
    ts_sec: float,
) -> None:
    if not skill_name:
        return
    b = acc[skill_name]
    b["calls"] += 1
    if session_id:
        b["sessions"].add(session_id)
    if ts_sec > b["last_ts"]:
        b["last_ts"] = ts_sec
    if ts_sec > 0:
        day = _sec_to_day(ts_sec)
        if day:
            b["daily"][day] += 1


def _serialize_file_acc(acc: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        sk: {
            "calls": b["calls"],
            "sessions": sorted(b["sessions"]),
            "last_ts": b["last_ts"],
            "daily": dict(b["daily"]),
        }
        for sk, b in acc.items()
    }


def _extract_from_tool_call(
    tool_name: str,
    args_obj: Any,
    path_regex: re.Pattern[str],
    session_id: str,
    ts_sec: float,
    acc: dict[str, dict[str, Any]],
) -> None:
    """统一解析单次工具调用，同时支持显式 Skill 工具调用和路径访问。"""
    tlow = (tool_name or "").strip().lower()
    args_dict: dict[str, Any] | None = None
    args_str = ""

    if isinstance(args_obj, dict):
        args_dict = args_obj
        args_str = json.dumps(args_obj, ensure_ascii=False)
    elif isinstance(args_obj, str):
        args_str = args_obj
        if args_obj.lstrip().startswith("{"):
            try:
                parsed = json.loads(args_obj)
                if isinstance(parsed, dict):
                    args_dict = parsed
            except Exception:
                pass

    # 信号 1：显式 Skill 工具调用
    if tlow in _EXPLICIT_SKILL_TOOLS or tlow.endswith(":skill"):
        if args_dict:
            for key in ("skill", "name", "skill_name", "skillName"):
                val = args_dict.get(key)
                if isinstance(val, str) and val.strip():
                    _record_hit(acc, val.strip(), session_id, ts_sec)
                    return
        m = re.search(r'"(?:skill|name|skill_name|skillName)"\s*:\s*"([^"]+)"', args_str)
        if m:
            _record_hit(acc, m.group(1).strip(), session_id, ts_sec)
        return

    # 信号 2：读取或执行该 Agent 对应 skills/<name>/ 下的文件（单次调用超过 3 个视为批量目录扫描，跳过）
    if not args_str or "skill" not in args_str.lower():
        return
    matched = {m.strip() for m in path_regex.findall(args_str) if m.strip()}
    if 0 < len(matched) <= 3:
        for sk in matched:
            _record_hit(acc, sk, session_id, ts_sec)


# ---------------------------------------------------------------------------
# 各 Agent 专用只读解析器
# ---------------------------------------------------------------------------

def _parse_claude_style_jsonl(file_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """解析 Claude Code / Obsidian(Claude) / Qoder / Qoder-CN 的标准 JSONL 会话文件。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    fallback_ts = file_path.stat().st_mtime
    default_sid = file_path.stem
    text = _read_text_auto(file_path)

    for line in text.splitlines():
        if not line or line[0] != "{":
            continue
        if "tool_use" not in line and '"Skill"' not in line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        sid = str(obj.get("sessionId") or obj.get("session_id") or default_sid)
        ts = _parse_timestamp_sec(obj.get("timestamp") or obj.get("created_at"), fallback_ts)
        msg = obj.get("message")
        content = msg.get("content") if isinstance(msg, dict) else obj.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            _extract_from_tool_call(
                str(block.get("name") or ""),
                block.get("input"),
                path_regex,
                sid,
                ts,
                acc,
            )
    return _serialize_file_acc(acc)


def _parse_codex_session_file(file_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """解析 Codex 的 .zst / .jsonl 会话文件。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    fallback_ts = file_path.stat().st_mtime
    sid = file_path.stem
    text = _read_text_auto(file_path)

    for line in text.splitlines():
        if not line or line[0] != "{":
            continue
        if "function_call" not in line and "custom_tool_call" not in line and "session_meta" not in line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        t = obj.get("type")
        payload = obj.get("payload")
        if t == "session_meta" and isinstance(payload, dict) and payload.get("id"):
            sid = str(payload["id"])
            continue
        if t == "response_item" and isinstance(payload, dict):
            ptype = payload.get("type")
            if ptype in ("function_call", "custom_tool_call"):
                ts = _parse_timestamp_sec(obj.get("timestamp"), fallback_ts)
                _extract_from_tool_call(
                    str(payload.get("name") or ""),
                    payload.get("arguments") or payload.get("input"),
                    path_regex,
                    sid,
                    ts,
                    acc,
                )
    return _serialize_file_acc(acc)


def _parse_workbuddy_jsonl(file_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """解析 WorkBuddy 的 projects/*.jsonl（type == 'function_call'）。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    fallback_ts = file_path.stat().st_mtime
    default_sid = file_path.stem
    text = _read_text_auto(file_path)

    for line in text.splitlines():
        if not line or line[0] != "{":
            continue
        if '"function_call"' not in line and '"tool_use"' not in line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        sid = str(obj.get("sessionId") or default_sid)
        ts = _parse_timestamp_sec(obj.get("timestamp"), fallback_ts)
        if obj.get("type") == "function_call":
            _extract_from_tool_call(
                str(obj.get("name") or ""),
                obj.get("arguments"),
                path_regex,
                sid,
                ts,
                acc,
            )
    return _serialize_file_acc(acc)


def _parse_dsh_zstd(file_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """解析 DeepSeek Harness (dsh) 的 sessions/**/*.zstd 会话文件。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    fallback_ts = file_path.stat().st_mtime
    sid = file_path.stem
    text = _read_text_auto(file_path)

    for line in text.splitlines():
        if not line or line[0] != "{":
            continue
        if "tool/call" not in line and "tool/ptc-dispatch" not in line and '"session"' not in line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        t = obj.get("type")
        if t == "session" and obj.get("id"):
            sid = str(obj["id"])
            continue
        if t in ("tool/call", "tool/ptc-dispatch"):
            data = obj.get("data")
            if not isinstance(data, dict):
                continue
            ts = _parse_timestamp_sec(obj.get("time"), fallback_ts)
            _extract_from_tool_call(
                str(data.get("name") or data.get("tool") or ""),
                data.get("arguments") or data.get("input") or data,
                path_regex,
                sid,
                ts,
                acc,
            )
    return _serialize_file_acc(acc)


def _parse_qwenpaw_jsonl(file_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """解析 QwenPaw (CoPaw) 的 workspaces/*/dialog/*.jsonl 文件。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    fallback_ts = file_path.stat().st_mtime
    # 以 workspace + 日期文件作为会话粒度
    sid = f"{file_path.parent.parent.name}:{file_path.stem}"
    text = _read_text_auto(file_path)

    for line in text.splitlines():
        if not line or line[0] != "{":
            continue
        if "tool_use" not in line and "tool_call" not in line and "skill" not in line.lower():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        ts = _parse_timestamp_sec(obj.get("timestamp"), fallback_ts)
        content = obj.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") in ("tool_use", "tool_call"):
                    _extract_from_tool_call(
                        str(block.get("name") or ""),
                        block.get("input") or block.get("arguments"),
                        path_regex,
                        sid,
                        ts,
                        acc,
                    )
        tool_calls = obj.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if isinstance(tc, dict):
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                    _extract_from_tool_call(
                        str(fn.get("name") or ""),
                        fn.get("arguments") or fn.get("input"),
                        path_regex,
                        sid,
                        ts,
                        acc,
                    )
    return _serialize_file_acc(acc)


def _parse_antigravity_transcript(file_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """解析 Google Antigravity 的 brain/*/.system_generated/logs/transcript.jsonl。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    fallback_ts = file_path.stat().st_mtime
    # brain/<conversation-id>/.system_generated/logs/transcript.jsonl
    sid = file_path.parents[2].name if len(file_path.parents) >= 3 else file_path.stem
    text = _read_text_auto(file_path)

    for line in text.splitlines():
        if not line or line[0] != "{":
            continue
        if "skill" not in line.lower():
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        ts = _parse_timestamp_sec(obj.get("created_at") or obj.get("timestamp"), fallback_ts)

        # Antigravity 标准格式：PLANNER_RESPONSE 顶层 tool_calls: [{name, args}]
        tool_calls = obj.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                t_name = str(tc.get("name") or tc.get("tool_name") or "")
                t_args = tc.get("args") or tc.get("arguments") or tc.get("input") or tc
                _extract_from_tool_call(t_name, t_args, path_regex, sid, ts, acc)
            continue

        # 兼容历史/备选 content 嵌套结构
        content = obj.get("content")
        if isinstance(content, dict):
            tool_name = str(content.get("tool_name") or content.get("name") or obj.get("type") or "")
            if any(k in tool_name.lower() for k in ("read", "view", "tool", "call", "command", "skill")):
                _extract_from_tool_call(tool_name, content, path_regex, sid, ts, acc)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and any(k in str(block.get("type", "")).lower() for k in ("tool", "call")):
                    _extract_from_tool_call(
                        str(block.get("name") or block.get("tool_name") or ""),
                        block.get("input") or block.get("arguments") or block,
                        path_regex,
                        sid,
                        ts,
                        acc,
                    )
    return _serialize_file_acc(acc)


def _parse_zcode_sqlite(db_path: Path, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    """只读解析 ZCode 的 ~/.zcode/cli/db/db.sqlite 中的 part 表（type == 'tool'）。"""
    acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return {}
    try:
        cur = conn.execute("SELECT session_id, time_created, data FROM part")
        for session_id, ts_raw, raw in cur:
            if not raw or raw[0] != "{":
                continue
            if '"tool"' not in raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if obj.get("type") != "tool":
                continue
            tool = str(obj.get("tool") or obj.get("name") or "")
            state = obj.get("state") or {}
            inp = state.get("input") or obj.get("input")
            ts = _parse_timestamp_sec(ts_raw, 0.0)
            _extract_from_tool_call(tool, inp, path_regex, str(session_id or ""), ts, acc)
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return _serialize_file_acc(acc)


# ---------------------------------------------------------------------------
# Agent 日志源发现
# ---------------------------------------------------------------------------

def _alnum_slug(text: str) -> str:
    """将路径或编码后的目录名归一为纯字母数字串，忽略单/双横杠差异（如 E--ObsidianVault-MyVault）。"""
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _encode_claude_project_slug(path: Path) -> str:
    """将本地目录路径编码为可稳定匹配 `~/.claude/projects/<slug>` 的特征串。"""
    return _alnum_slug(str(path.resolve()))


def _discover_agent_log_sources(
    agent_name: str,
    skill_path: Path,
    config: AppConfig,
) -> tuple[bool, str, list[tuple[Path, str, re.Pattern[str]]]]:
    """返回 `(supported, source_desc, [(file_path, parser_kind, path_regex), ...])`。"""
    home = Path.home()
    parent = skill_path.parent

    if agent_name == "zcode":
        zcode_root = parent if (parent / "cli").exists() else (home / ".zcode")
        items: list[tuple[Path, str, re.Pattern[str]]] = []
        pat = re.compile(r"\.zcode[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        db = zcode_root / "cli" / "db" / "db.sqlite"
        if db.is_file():
            items.append((db, "zcode_sqlite", pat))
        roll = zcode_root / "cli" / "rollout"
        if roll.is_dir():
            for f in sorted(roll.rglob("*.jsonl")):
                items.append((f, "codex_jsonl", pat))
        return True, f"{zcode_root / 'cli' / 'db' / 'db.sqlite'}", items

    if agent_name == "claude":
        proj_dir = (parent / "projects") if (parent / "projects").is_dir() else (home / ".claude" / "projects")
        # 若配置了 obsidian（基于 Claude Code 的 Vault），排除该 Vault 项目目录以免重复统计
        obsidian_slug = ""
        obs_conf = config.agents.get("obsidian")
        if obs_conf and obs_conf.enabled and obs_conf.skill_path:
            obsidian_slug = _encode_claude_project_slug(obs_conf.resolved_path().parent.parent)
        pat = re.compile(r"\.claude[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        if proj_dir.is_dir():
            for sub in sorted(proj_dir.iterdir()):
                if not sub.is_dir():
                    continue
                if obsidian_slug and obsidian_slug in _alnum_slug(sub.name):
                    continue
                for f in sorted(sub.glob("*.jsonl")):
                    items.append((f, "claude_jsonl", pat))
        return True, str(proj_dir), items

    if agent_name == "obsidian":
        vault_root = skill_path.parent.parent  # <Vault>/.claude/skills -> <Vault>
        vault_slug = _encode_claude_project_slug(vault_root)
        proj_dir = home / ".claude" / "projects"
        pat = re.compile(r"\.claude[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        if proj_dir.is_dir():
            for sub in sorted(proj_dir.iterdir()):
                if sub.is_dir() and vault_slug and vault_slug in _alnum_slug(sub.name):
                    for f in sorted(sub.glob("*.jsonl")):
                        items.append((f, "claude_jsonl", pat))
        return True, f"{proj_dir} (Vault)", items

    if agent_name == "codex":
        codex_root = parent if (parent / "sessions").exists() else (home / ".codex")
        pat = re.compile(r"\.codex[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        for sub in ("sessions", "archived_sessions"):
            p = codex_root / sub
            if p.is_dir():
                for f in sorted(p.rglob("*")):
                    if f.is_file() and f.suffix.lower() in (".jsonl", ".zst"):
                        items.append((f, "codex_jsonl", pat))
        return True, f"{codex_root / 'sessions'}", items

    if agent_name in ("qoder", "qoder-cn"):
        folder = ".qoder-cn" if agent_name == "qoder-cn" else ".qoder"
        proj_dir = (parent / "projects") if (parent / "projects").is_dir() else (home / folder / "projects")
        pat = re.compile(rf"{re.escape(folder)}[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        if proj_dir.is_dir():
            for f in sorted(proj_dir.rglob("*.jsonl")):
                items.append((f, "claude_jsonl", pat))
        return True, str(proj_dir), items

    if agent_name == "workbuddy":
        proj_dir = (parent / "projects") if (parent / "projects").is_dir() else (home / ".workbuddy" / "projects")
        pat = re.compile(r"\.workbuddy[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        if proj_dir.is_dir():
            for f in sorted(proj_dir.rglob("*.jsonl")):
                items.append((f, "workbuddy_jsonl", pat))
        return True, str(proj_dir), items

    if agent_name == "dsh":
        sess_dir = (parent / "sessions") if (parent / "sessions").is_dir() else (home / ".dsh" / "sessions")
        pat = re.compile(r"\.dsh[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        if sess_dir.is_dir():
            for f in sorted(sess_dir.rglob("*.zstd")):
                items.append((f, "dsh_zstd", pat))
        return True, str(sess_dir), items

    if agent_name == "qwenpaw":
        ws_dir = parent / "workspaces"
        pat = re.compile(r"(?:active_skills|customized_skills|skills)[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)", re.I)
        items = []
        if ws_dir.is_dir():
            for f in sorted(ws_dir.rglob("*.jsonl")):
                items.append((f, "qwenpaw_jsonl", pat))
        return True, str(ws_dir), items

    if agent_name == "antigravity":
        brain_dir = home / ".gemini" / "antigravity" / "brain"
        # Match the configured root as a whole so unrelated directories with the same suffix do not count.
        configured_prefix = r"[/\\]+".join(re.escape(part) for part in re.split(r"[/\\]+", str(skill_path)))
        pat = re.compile(
            rf"(?:(?<![\w./\\:-]){configured_prefix}|(?<![\w.-])\.gemini[/\\]+(?:config|antigravity)[/\\]+skills)"
            r"[/\\]+([A-Za-z0-9_.-]+)(?:[/\\]+|$)",
            re.I,
        )
        items = []
        if brain_dir.is_dir():
            for f in sorted(brain_dir.glob("*/.system_generated/logs/transcript.jsonl")):
                items.append((f, "antigravity_jsonl", pat))
        return True, str(brain_dir), items

    return False, "暂无本地会话日志数据源", []


def _parse_file_by_kind(file_path: Path, kind: str, path_regex: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    if kind == "claude_jsonl":
        return _parse_claude_style_jsonl(file_path, path_regex)
    if kind == "codex_jsonl":
        return _parse_codex_session_file(file_path, path_regex)
    if kind == "workbuddy_jsonl":
        return _parse_workbuddy_jsonl(file_path, path_regex)
    if kind == "dsh_zstd":
        return _parse_dsh_zstd(file_path, path_regex)
    if kind == "qwenpaw_jsonl":
        return _parse_qwenpaw_jsonl(file_path, path_regex)
    if kind == "antigravity_jsonl":
        return _parse_antigravity_transcript(file_path, path_regex)
    if kind == "zcode_sqlite":
        return _parse_zcode_sqlite(file_path, path_regex)
    return {}


# ---------------------------------------------------------------------------
# 公开分析入口
# ---------------------------------------------------------------------------

def analyze_usage(
    config: AppConfig | None = None,
    *,
    force_refresh: bool = False,
    agent_filter: str | None = None,
    cache_file: Path | None = None,
) -> dict[str, Any]:
    """统计本机所有已启用 Agent 的 skill 使用情况（只读 + 文件级增量缓存）。"""
    config = config or load_config()
    enabled = get_enabled_agents(config)
    repo_metas = {m.name: m for m in list_skills()}

    installed_by_agent: dict[str, list[str]] = {}
    for ag in sorted(enabled):
        if agent_filter and ag != agent_filter:
            continue
        try:
            installed_by_agent[ag] = agent_installed_skills(ag, config)
        except ValueError:
            installed_by_agent[ag] = []

    aliases = _build_alias_map(installed_by_agent, config)
    files_cache = {} if force_refresh else _load_usage_cache(cache_file)
    cache_dirty = force_refresh

    now_dt = datetime.now().astimezone()
    now_ts = now_dt.timestamp()

    # 全局按天活跃度趋势（所有已扫描 Agent 合计）
    global_daily_calls: dict[str, int] = defaultdict(int)
    # 跨 Agent 按 skill 聚合
    skill_agg: dict[str, dict[str, Any]] = {}

    agent_summaries: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []

    for ag in sorted(installed_by_agent):
        conf = enabled[ag]
        inst_list = installed_by_agent[ag]
        inst_set = set(inst_list)

        supported, source_desc, log_items = _discover_agent_log_sources(ag, conf.resolved_path(), config)

        # 合并该 Agent 下所有日志文件的事件
        ag_acc: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
        for file_path, kind, path_regex in log_items:
            try:
                st = file_path.stat()
            except OSError:
                continue
            fkey = f"{ag}::{file_path}"
            cached = files_cache.get(fkey)
            if (
                cached is not None
                and cached.get("mtime_ns") == st.st_mtime_ns
                and cached.get("size") == st.st_size
            ):
                parsed = cached.get("events") or {}
            else:
                parsed = _parse_file_by_kind(file_path, kind, path_regex)
                files_cache[fkey] = {
                    "agent": ag,
                    "mtime_ns": st.st_mtime_ns,
                    "size": st.st_size,
                    "events": parsed,
                }
                cache_dirty = True

            for raw_sk, info in parsed.items():
                canon = _canonicalize_skill(raw_sk, aliases, inst_set)
                if not canon:
                    continue
                b = ag_acc[canon]
                b["calls"] += int(info.get("calls", 0))
                for sid in info.get("sessions") or ():
                    b["sessions"].add(sid)
                lts = float(info.get("last_ts") or 0.0)
                if lts > b["last_ts"]:
                    b["last_ts"] = lts
                for day, cnt in (info.get("daily") or {}).items():
                    b["daily"][day] += int(cnt)
                    global_daily_calls[day] += int(cnt)

        used_installed = 0
        ag_total_sessions: set[str] = set()
        ag_total_calls = 0
        ag_last_ts = 0.0

        for sk in sorted(inst_list):
            b = ag_acc.get(sk)
            calls = b["calls"] if b else 0
            sess_set = b["sessions"] if b else set()
            sessions = len(sess_set)
            last_ts = b["last_ts"] if b else 0.0
            days_since = int((now_ts - last_ts) // 86400) if last_ts > 0 else None

            if not supported:
                bucket = "unknown"
            elif sessions == 0 and calls == 0:
                bucket = "unused"
            elif days_since is not None and days_since <= 14:
                bucket = "active"
            elif days_since is not None and days_since <= 45:
                bucket = "cool"
            else:
                bucket = "stale"

            if calls > 0:
                used_installed += 1
                ag_total_calls += calls
                ag_total_sessions.update(sess_set)
                if last_ts > ag_last_ts:
                    ag_last_ts = last_ts

            meta = repo_metas.get(sk)
            category = (meta.category or "").strip() if meta else ""

            entries.append({
                "agent": ag,
                "skill_name": sk,
                "category": category,
                "in_repo": meta is not None,
                "supported": supported,
                "sessions": sessions,
                "calls": calls,
                "last_used_at": _sec_to_iso(last_ts),
                "days_since_used": days_since,
                "bucket": bucket,
            })

            # 汇总到跨 Agent skill 视图
            sa = skill_agg.setdefault(sk, {
                "skill_name": sk,
                "category": category,
                "in_repo": meta is not None,
                "installed_agents": [],
                "used_agents": [],
                "total_sessions": 0,
                "total_calls": 0,
                "last_ts": 0.0,
                "per_agent": {},
            })
            sa["installed_agents"].append(ag)
            if calls > 0:
                sa["used_agents"].append(ag)
                sa["total_sessions"] += sessions
                sa["total_calls"] += calls
                if last_ts > sa["last_ts"]:
                    sa["last_ts"] = last_ts
                sa["per_agent"][ag] = {
                    "sessions": sessions,
                    "calls": calls,
                    "last_used_at": _sec_to_iso(last_ts),
                }

        inst_cnt = len(inst_list)
        unused_cnt = (inst_cnt - used_installed) if supported else 0
        util_rate = round(used_installed * 100.0 / inst_cnt, 1) if (supported and inst_cnt > 0) else 0.0

        agent_summaries.append({
            "agent": ag,
            "supported": supported,
            "source_desc": source_desc,
            "log_files_count": len(log_items),
            "installed_count": inst_cnt,
            "used_count": used_installed,
            "unused_count": unused_cnt,
            "utilization_rate": util_rate,
            "total_sessions": len(ag_total_sessions),
            "total_calls": ag_total_calls,
            "last_activity_at": _sec_to_iso(ag_last_ts),
        })

    if cache_dirty:
        _save_usage_cache(files_cache, cache_file)

    # 整理跨 Agent skill 排行
    by_skill = []
    for sk, sa in skill_agg.items():
        last_ts = sa.pop("last_ts")
        sa["last_used_at"] = _sec_to_iso(last_ts)
        sa["days_since_used"] = int((now_ts - last_ts) // 86400) if last_ts > 0 else None
        by_skill.append(sa)
    by_skill.sort(key=lambda x: (x["total_sessions"], x["total_calls"], x["skill_name"]), reverse=True)

    # 构建近 30 天每日趋势（补齐空日期，供前端直接画清晰柱状/面积图）
    timeline_30d = []
    for offset in range(29, -1, -1):
        d = (now_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        timeline_30d.append({"date": d, "label": d[5:], "calls": global_daily_calls.get(d, 0)})

    # 仅针对可观测 Agent 计算全局利用率与状态分布
    obs_entries = [e for e in entries if e["supported"]]
    bucket_counts = {
        "active": sum(1 for e in obs_entries if e["bucket"] == "active"),
        "cool": sum(1 for e in obs_entries if e["bucket"] == "cool"),
        "stale": sum(1 for e in obs_entries if e["bucket"] == "stale"),
        "unused": sum(1 for e in obs_entries if e["bucket"] == "unused"),
    }
    total_obs = len(obs_entries)
    used_obs = total_obs - bucket_counts["unused"]
    stale_30d = sum(
        1 for e in obs_entries
        if e["calls"] > 0 and e["days_since_used"] is not None and e["days_since_used"] >= 30
    )

    summary = {
        "supported_agents": sum(1 for a in agent_summaries if a["supported"]),
        "total_agents": len(agent_summaries),
        "total_installed_slots": total_obs,
        "used_slots": used_obs,
        "unused_slots": bucket_counts["unused"],
        "stale_30d_slots": stale_30d,
        "utilization_rate": round(used_obs * 100.0 / total_obs, 1) if total_obs > 0 else 0.0,
        "total_sessions_hit": sum(e["sessions"] for e in obs_entries),
        "total_calls": sum(e["calls"] for e in obs_entries),
        "buckets": bucket_counts,
    }

    return {
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "summary": summary,
        "agents": agent_summaries,
        "by_skill": by_skill,
        "entries": entries,
        "timeline_30d": timeline_30d,
    }
