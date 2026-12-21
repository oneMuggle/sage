"""SKILL.md 热加载器 + 目录发现。

- ``discover_skill_md_dirs()``: 按优先级返回 SKILL.md 搜索根
- ``SkillMdHotLoader``: 镜像 ``backend/tools/skill.py::SkillHotLoader`` 模式
  (深度 1 目录扫描 + MD5 哈希缓存 + 热重载)
- ``register_skill_md_skills()``: ``InprocSkillAdapter`` 启动时调用的便捷封装

设计要点
--------

- v1 只识别 ``<dir>/<skill_name>/SKILL.md`` (深度 1 目录, 包含 SKILL.md 文件)。
  不支持 ``<dir>/SKILL.md`` 单文件形态 (为 v2 留口子)。
- 隐藏目录(以 ``.`` 开头)跳过, 避免误加载 ``.git`` / ``.venv`` 内的 SKILL.md。
- builtin 名字冲突: builtin 永远胜, SKILL.md skip + WARNING 日志。优先级
  通过 ``registry.exists(name)`` 在加载前判定, 保证不可逆。
- 路径遍历防御由 ``validation.validate_base_dir`` 提供 (此处不调,
  在 chat 层的 ``{baseDir}`` 替换路径上拦截)。
- 日志中的不可信 body 走 ``validation.sanitize_for_logging`` 脱敏。
- v2: 支持条件加载门控 (requires/os/always), 通过 ``gating_ctx`` 参数启用。
"""

from __future__ import annotations

import hashlib
import logging
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

import yaml

if TYPE_CHECKING:
    from backend.data.settings_repo import SettingsRepository

    from .script_runner import ScriptRunner

from backend.utils.sage_home import sage_home

from ..registry import SkillRegistry
from .frontmatter import (
    SkillMdParseError,
    _is_valid_name,
    _split_frontmatter,
    _strip_bom,
    parse,
)
from .gating import GatingContext, build_gating_context, evaluate_gating
from .resources import build_resource_index
from .skill import DispatchMode, RequiresSpec, SkillMdDocument, SkillMdSkill
from .skills_dir_policy import read_skills_dir_preference
from .validation import sanitize_for_logging

logger = logging.getLogger(__name__)


def _parse_allowed_tools(tools_str: Any) -> Tuple[str, ...]:
    """解析 allowed-tools 字段: 空格分隔字符串 → tuple (去空, 保序)。

    Args:
        tools_str: 来自 frontmatter 的 raw 值(可能为 None / str / 其他)。

    Returns:
        元组,如 ``("Bash", "Read", "Write")``。
        非字符串输入返回空元组(防御性 fallback)。
    """
    if not isinstance(tools_str, str):
        return ()
    return tuple(part for part in tools_str.split() if part)


def _read_preferred_skills_dir() -> Optional[Path]:
    """读取用户在"设置 → 技能"配置的技能根目录(``skills_dir`` preference)。

    读取失败(DB 未初始化 / key 缺失 / 路径非法)一律回退为 ``None`` ——
    设置损坏不应升级成启动失败, 调用方继续走 env / 缺省目录。

    Returns:
        校验通过的绝对路径 ``Path``;不可用时 ``None``。
    """
    try:
        return read_skills_dir_preference()
    except Exception as exc:  # noqa: BLE001 — 防御性兜底: 目录发现绝不抛错
        logger.warning("读取 skills_dir preference 失败,跳过自定义目录: %s", exc)
        return None


def discover_skill_md_dirs() -> List[Path]:
    """按优先级返回 SKILL.md 搜索根列表(用户层)。

    优先级:
      0. ``$SAGE_SKILLS_DIR`` 环境变量指向的目录 (若存在)
      1. preference ``skills_dir`` (用户在"设置 → 技能"配置的技能根目录)
      2. ``$CWD/skills`` (若存在)
      3. ``~/.sage/skills`` (若存在)

    env var 优先于 preference —— 与代码库其它设置一致(``SAGE_COMPACT_THRESHOLD``
    等): 运维/开发覆盖 > 用户配置。导入端 ``_resolve_skills_dir()`` 采用相同顺序,
    所以写入与读取一致。

    不存在的目录会被过滤掉 (而不是抛错), 调用方拿到的列表都是可直接扫描的。

    Note:
        **不**包含随包分发的 ``shipped`` 目录 —— shipped 是只读模板,
        用途是 ``register_skill_md_skills()`` 兜底装载,不应参与
        ``ScriptRunner.allowed_roots`` (否则会放宽脚本沙箱边界)。
        需要完整列表请直接调 ``register_skill_md_skills()``, 或
        手动拼接 ``discover_skill_md_dirs() + _discover_shipped_dir()``。
    """
    roots: List[Path] = []

    env_dir = os.environ.get("SAGE_SKILLS_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser()
        if p.is_dir():
            roots.append(p)

    preferred = _read_preferred_skills_dir()
    if preferred is not None and preferred.is_dir() and preferred not in roots:
        roots.append(preferred)

    cwd_skills = Path.cwd() / "skills"
    if cwd_skills.is_dir() and cwd_skills not in roots:
        roots.append(cwd_skills)

    user_skills = sage_home() / "skills"
    if user_skills.is_dir() and user_skills not in roots:
        roots.append(user_skills)

    return roots


def _discover_shipped_dir() -> Optional[Path]:
    """返回随包分发的 SKILL.md 默认模板目录(若存在)。

    shipped 是只读 starter(例: ``academic-search``),作为
    ``register_skill_md_skills()`` 装载时的最低优先级 fallback,
    让用户能立刻在 LLM 里触发基础流程,再根据使用情况自定义。
    用户在更高优先级目录(``~/.sage/skills`` 等)放同名 SKILL.md
    会自动覆盖 shipped 版本。

    Returns:
        ``Path`` 或 ``None`` (shipped 目录不存在时)。
    """
    shipped = Path(__file__).parent / "shipped"
    return shipped if shipped.is_dir() else None


def _has_symlink_component(path: Path) -> bool:
    """Return whether path itself or any lexical parent is a symlink."""
    absolute_path = path.absolute()
    return any(component.is_symlink() for component in (absolute_path, *absolute_path.parents))


def _read_no_follow(path: Path) -> bytes:
    """Read a regular file without following a final symlink.

    POSIX 用 ``O_NOFOLLOW`` + dirfd 逐级打开闭合 final-component 竞争窗口；
    Windows 无 ``O_NOFOLLOW``，此前整条链路 fail-closed 导致内置/用户技能在
    Windows 上集体失效。Windows 分支改为「组件 symlink 静态检查 + 受限读取」：
    放弃 final-component 的 TOCTOU 硬化（symlink 创建在 Windows 需要管理员/
    开发者模式权限，威胁模型显著弱于 POSIX），换取技能装载能力恢复。
    """
    if _has_symlink_component(path):
        raise OSError(f"refusing potentially symlinked path: {path}")
    absolute_path = path.absolute()
    if any(component in ("", ".", "..") for component in absolute_path.parts):
        raise OSError(f"refusing non-canonical path: {path}")
    if os.name == "nt":
        # R32: 原生 reparse-safe 读取（CreateFileW + OPEN_REPARSE_POINT +
        # 属性/链接数复核），取代 #722 时期的静态检查 + read_bytes。
        from backend.tools.win_reparse_io import read_file_reparse_safe

        return read_file_reparse_safe(str(absolute_path))
    directory_fd = os.open(os.sep, os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = absolute_path.parts[1:]
        for component in parts[:-1]:
            next_fd = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory_fd,
            )
            os.close(directory_fd)
            directory_fd = next_fd
        fd = os.open(
            parts[-1],
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=directory_fd,
        )
    finally:
        os.close(directory_fd)
    try:
        stat_result = os.fstat(fd)
        if not stat.S_ISREG(stat_result.st_mode) or stat_result.st_nlink != 1:
            raise OSError(f"refusing non-private file: {path}")
        chunks: List[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _parse_no_follow(path: Path) -> Tuple[Dict[str, Any], str]:
    """Parse bytes read from a no-follow file descriptor."""
    return parse(_read_no_follow(path).decode("utf-8"))


def _has_explicit_invalid_name(path: Path) -> bool:
    """Detect an explicitly supplied invalid name without exposing its value."""
    try:
        text = _strip_bom(_read_no_follow(path).decode("utf-8"))
        if not text.startswith("---"):
            return False
        metadata_text, _ = _split_frontmatter(text)
        if not metadata_text:
            return False
        metadata = yaml.safe_load(metadata_text)
    except (OSError, UnicodeError, SkillMdParseError, yaml.YAMLError):
        return False
    if not isinstance(metadata, dict) or "name" not in metadata:
        return False
    value = metadata["name"]
    return not _is_valid_name(value)


def collect_required_bins(dirs: List[Path]) -> List[str]:
    """收集目录中 SKILL.md frontmatter 声明的二进制依赖。

    只读取声明的候选名称，不枚举 PATH；实际可用性仍由
    :func:`build_gating_context` 对这些名称调用 ``shutil.which`` 判断。
    Malformed files are ignored here and reported by the normal load pass.
    """
    required: Set[str] = set()
    for directory in dirs:
        if not directory.is_dir():
            continue
        paths = sorted(
            path
            for entry in directory.iterdir()
            if not entry.name.startswith(".")
            and not entry.is_symlink()
            for path in (
                [entry / "SKILL.md"] if entry.is_dir() else ([entry] if entry.name == "SKILL.md" else [])
            )
            if path.is_file() and not _has_symlink_component(path)
        )
        for path in paths:
            try:
                meta, _ = _parse_no_follow(path)
            except (OSError, SkillMdParseError, UnicodeError, ValueError):
                continue
            requires = meta.get("requires")
            bins = requires.get("bins") if isinstance(requires, dict) else None
            if isinstance(bins, list):
                required.update(
                    item
                    for item in bins
                    if isinstance(item, str)
                    and item
                    and "\x00" not in item
                    and all(not char.isspace() for char in item)
                )
    return sorted(required)


def build_gating_context_for_dirs(
    dirs: List[Path],
    settings_repo: Optional[SettingsRepository] = None,
) -> GatingContext:
    """Build a gating snapshot from binaries declared by discovered skills."""
    return build_gating_context(
        bin_whitelist=collect_required_bins(dirs),
        settings_repo=settings_repo,
    )


class SkillMdHotLoader:
    """从目录加载 SKILL.md 到 SkillRegistry, 支持哈希热重载。

    与 ``backend/tools/skill.py::SkillHotLoader`` 的核心差异:
      - 加载的是 ``<dir>/<name>/SKILL.md`` 目录形态 (不是 ``*.py`` 文件)
      - 注册的是 ``SkillMdSkill(BaseSkill)`` (不是任意 ``BaseSkill`` 子类)
      - 冲突优先级: builtin 胜, SKILL.md skip
      - v2: 支持条件加载门控 (requires/os/always)
    """

    def __init__(
        self,
        registry: SkillRegistry,
        dirs: Optional[List[Path]] = None,
        gating_ctx: Optional[GatingContext] = None,
        script_runner: Optional[ScriptRunner] = None,
        name_prefix: str = "",
    ) -> None:
        self._registry = registry
        self._dirs: List[Path] = list(dirs or [])
        # 专家私有技能装载时统一加前缀（M1，spec §5.2）：
        # ``specialist__<agent_id>__<name>``，避免与全局技能同名互覆。
        self._name_prefix = name_prefix
        self._file_hashes: Dict[str, str] = {}
        self._loaded_paths: Dict[str, str] = {}  # skill_name -> file_path str
        self._gating_ctx = gating_ctx  # None = 不门控 (v1 行为)
        self._script_runner = script_runner
        self.skipped: List[Dict[str, str]] = []
        self._last_skip: Optional[Dict[str, str]] = None
        # 本次 scan_and_load 调用中新加载/刷新的名字 (供 rescan API 返回增量列表)
        self._loaded_this_scan: List[str] = []

    # ===== scan / load =====

    def scan_and_load(self) -> Tuple[int, int]:
        """扫描所有 dirs, 加载新 SKILL.md。返回 ``(loaded_count, skipped_count)``。

        支持两种文件形态 (agentskills.io spec):
          - 形态 A: 子目录形态 <dir>/<name>/SKILL.md (v1 已有)
          - 形态 B: 单文件形态 <dir>/SKILL.md (Task 5 新增)

        skipped_count 包括:
          - builtin 同名冲突
          - parse 失败
          - 验证失败 (缺 name/description, name 不是 slug)
          - 实例化失败 (极少见, 但防御性兜底)

        优先级: builtin 名称 > 子目录形态 > 单文件形态(同 name 时后者 skip)。
        """
        loaded = 0
        skipped = 0
        self.skipped = []
        self._loaded_this_scan = []
        for d in self._dirs:
            if not d.is_dir():
                continue
            # 形态 A: 子目录形态 <dir>/<name>/SKILL.md
            for entry in sorted(d.iterdir()):
                if not entry.is_dir():
                    continue
                if entry.is_symlink():
                    continue
                if entry.name.startswith("."):
                    continue
                skill_md = entry / "SKILL.md"
                if not skill_md.is_file() or _has_symlink_component(skill_md):
                    continue
                try:
                    before = len(self.skipped)
                    if self._load_from_path(skill_md):
                        loaded += 1
                    elif len(self.skipped) > before:
                        # 只有真正记录了 skip 才计数; 内容未变的静默跳过不计
                        skipped += 1
                except Exception as exc:  # noqa: BLE001 - 防御性兜底
                    logger.warning(
                        "SKILL.md load failed for %s: %s",
                        skill_md,
                        sanitize_for_logging(str(exc), max_len=200),
                    )
                    skipped += 1
                    self.skipped.append(
                        {"name": entry.name, "reason": "load_error"}
                    )
            # 形态 B: 单文件形态 <dir>/SKILL.md (Task 5)
            root_skill_md = d / "SKILL.md"
            if root_skill_md.is_file() and not _has_symlink_component(root_skill_md):
                try:
                    before = len(self.skipped)
                    if self._load_from_path(root_skill_md):
                        loaded += 1
                    elif len(self.skipped) > before:
                        skipped += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "SKILL.md single-file load failed for %s: %s",
                        root_skill_md,
                        sanitize_for_logging(str(exc), max_len=200),
                    )
                    self._record_skip(
                        root_skill_md.name,
                        "load_error",
                    )
                    skipped += 1
            if loaded or skipped:
                logger.info("SkillMd scan: %d loaded, %d skipped", loaded, skipped)
        return loaded, skipped

    def _load_from_path(  # noqa: PLR0911 - 多分支早返回，可读性优于嵌套
        self, path: Path, *, allow_existing: bool = False
    ) -> bool:
        """从单个 SKILL.md 路径加载, 返回 True 表示成功注册, False 表示跳过。"""
        if _has_symlink_component(path):
            return False
        try:
            meta, body = _parse_no_follow(path)
        except (SkillMdParseError, UnicodeDecodeError) as exc:
            logger.warning(
                "SKILL.md parse error in %s: %s",
                path,
                sanitize_for_logging(str(exc), max_len=200),
            )
            self._record_skip(
                path.stem, "invalid_name" if isinstance(exc, SkillMdParseError) and _has_explicit_invalid_name(path) else "parse_error"
            )
            return False
        raw_name = meta["name"]
        # 专家私有技能统一加前缀（M1，spec §5.2）；全局技能前缀为 ""。
        name = self._name_prefix + raw_name
        if self._registry.exists(name) and not allow_existing:
            existing = self._registry.get(name)
            if isinstance(existing, SkillMdSkill):
                existing_path = self._loaded_paths.get(name)
                if existing_path is not None and existing_path == str(path):
                    # 同路径 → 比对哈希, 有变更才 hot_reload
                    new_hash = self._compute_hash(path)
                    old_hash = self._file_hashes.get(str(path))
                    if old_hash == new_hash:
                        # 内容未变 → 静默 skip (不进 skipped 列表, 不进 _loaded_this_scan)
                        return False
                    if self.hot_reload(name):
                        self._loaded_this_scan.append(name)
                        return True
                    self._record_skip(name, "reload_failed")
                    return False
                # 不同路径的同名 SkillMdSkill → 高优先级目录胜
                self._record_skip(name, "duplicate_skillmd")
                return False
            # builtin 冲突: builtin 永远胜
            logger.warning(
                "SkillMd name collision: '%s' already in registry (builtin wins), skipping %s",
                name,
                path,
            )
            self._record_skip(name, "builtin_conflict")
            return False
        requires_data = meta.get("requires", {})
        if not isinstance(requires_data, dict):
            requires_data = {}

        requires_spec = RequiresSpec(
            bins=list(requires_data.get("bins", []))
            if isinstance(requires_data.get("bins"), list)
            else [],
            env=list(requires_data.get("env", []))
            if isinstance(requires_data.get("env"), list)
            else [],
            config=list(requires_data.get("config", []))
            if isinstance(requires_data.get("config"), list)
            else [],
        )

        # A16: when_to_use 自动激活字段 (下划线为主键, 连字符为别名;
        # frontmatter.parse 已校验类型, 此处缺失即空串 = 不参与自动激活)
        when_to_use_val = meta.get("when_to_use")
        if when_to_use_val is None:
            when_to_use_val = meta.get("when-to-use")

        # agentskills.io spec optional fields (Task 4)
        license_val = meta.get("license")
        compatibility_val = meta.get("compatibility")
        allowed_tools_tuple = _parse_allowed_tools(meta.get("allowed-tools"))

        doc = SkillMdDocument(
            name=name,
            description=meta.get("description", ""),
            triggers=list(meta.get("triggers", []))
            if isinstance(meta.get("triggers"), list)
            else [],
            when_to_use=when_to_use_val if isinstance(when_to_use_val, str) else "",
            body=body,
            base_dir=path.parent,
            is_root_file=path.parent in self._dirs,
            version=str(meta["version"]) if "version" in meta else None,
            metadata=dict(meta.get("metadata", {}))
            if isinstance(meta.get("metadata"), dict)
            else {},
            raw_frontmatter=dict(meta),
            # v2 字段
            requires=requires_spec,
            os=list(meta.get("os", [])) if isinstance(meta.get("os"), list) else [],
            always=bool(meta.get("always", False)),
            dispatch=DispatchMode(
                disable_model_invocation=bool(meta.get("disable-model-invocation", False)),
                user_invocable=bool(meta.get("user-invocable", False)),
                user_invocable_name=str(meta["user-invocable-name"])
                if "user-invocable-name" in meta
                else None,
                command_dispatch=str(meta.get("command-dispatch", "auto")),
            ),
            resources=build_resource_index(path.parent),
            # agentskills.io spec optional fields (Task 4)
            license=license_val if isinstance(license_val, str) else None,
            compatibility=compatibility_val if isinstance(compatibility_val, str) else None,
            allowed_tools=allowed_tools_tuple,
        )

        # agentskills.io spec: name 应匹配父目录名 (Task 4)
        # 仅 warning,不阻断加载(避免破坏历史 SKILL.md 的命名习惯)
        parent_name = path.parent.name
        if raw_name != parent_name:
            logger.warning(
                "SKILL.md at %s declares name='%s' but parent dir is '%s'; "
                "agentskills.io spec recommends name matches parent dir",
                path,
                raw_name,
                parent_name,
            )

        # 评估门控条件 (v2 特性)
        if self._gating_ctx is not None:
            gating_result = evaluate_gating(doc, self._gating_ctx)
            if not gating_result.allowed:
                logger.info(
                    "SKILL.md gating failed for '%s' at %s: %s (always=%s, always_override=%s)",
                    name,
                    path,
                    "; ".join(gating_result.reasons),
                    doc.always,
                    gating_result.always_override,
                )
                self._record_skip(
                    name, "; ".join(gating_result.reasons) or "gating_failed"
                )
                return False

        try:
            skill = SkillMdSkill(
                doc,
                base_dir=path.parent,
                script_runner=self._script_runner,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "SkillMdSkill instantiation failed for %s: %s",
                name,
                sanitize_for_logging(str(exc), max_len=200),
            )
            self._record_skip(name, "instantiation_error")
            return False

        # Read and hash the final file before mutating registry or loader state.
        # This keeps a transient/failed upload from leaving an orphan registry
        # entry or a path recorded as loaded.
        file_hash = self._compute_hash(path)
        self._registry.register(skill)
        self._loaded_paths[name] = str(path)
        self._file_hashes[str(path)] = file_hash
        self._loaded_this_scan.append(name)
        logger.info(
            "SkillMd loaded: %s (version=%s) from %s",
            name,
            doc.version,
            path,
        )
        return True

    def _record_skip(self, name: str, reason: str) -> None:
        self.skipped.append({"name": name, "reason": reason})

    # ===== hot reload =====

    def check_for_updates(self) -> List[str]:
        """扫所有已加载文件, 返回内容变更的 skill 名称列表。"""
        updated: List[str] = []
        for path_str, old_hash in list(self._file_hashes.items()):
            path = Path(path_str)
            if not path.exists() or _has_symlink_component(path):
                continue
            new_hash = self._compute_hash(path)
            if new_hash != old_hash:
                for name, p in self._loaded_paths.items():
                    if p == path_str:
                        updated.append(name)
                        break
        return updated

    def hot_reload(self, skill_name: str) -> bool:
        """强制热重载指定 skill (即使哈希未变)。"""
        path_str = self._loaded_paths.get(skill_name)
        if not path_str:
            return False
        path = Path(path_str)
        if not path.exists() or _has_symlink_component(path):
            return False
        temporary_registry = SkillRegistry()
        candidate_loader = SkillMdHotLoader(
            temporary_registry,
            dirs=self._dirs,
            gating_ctx=self._gating_ctx,
            script_runner=self._script_runner,
            name_prefix=self._name_prefix,
        )
        if not candidate_loader._load_from_path(path):
            return False
        replacement = temporary_registry.get(skill_name)
        if replacement is None:
            return False
        replacement_hash = candidate_loader._file_hashes.get(path_str)
        if replacement_hash is None:
            return False
        self._registry.unregister(skill_name)
        self._registry.register(replacement)
        self._file_hashes[path_str] = replacement_hash
        self._loaded_paths[skill_name] = path_str
        return True

    def hot_reload_all(self) -> int:
        """批量热重载所有变更文件。返回成功数。"""
        reloaded = 0
        for name in self.check_for_updates():
            if self.hot_reload(name):
                reloaded += 1
        return reloaded

    def get_stats(self) -> Dict[str, Any]:
        return {
            "loaded_skills": len(self._loaded_paths),
            "watched_files": len(self._file_hashes),
            "skill_dirs": [str(d) for d in self._dirs],
        }

    @staticmethod
    def _compute_hash(path: Path) -> str:
        """MD5(UTF-8 字节), 内容变化即触发热重载。"""
        return hashlib.md5(_read_no_follow(path)).hexdigest()


def register_skill_md_skills(
    registry: SkillRegistry,
    dirs: Optional[List[str]] = None,
    gating_ctx: Optional[GatingContext] = None,
    script_runner: Optional[ScriptRunner] = None,
) -> int:
    """便捷封装: 从 ``dirs`` (或 ``discover_skill_md_dirs() + shipped``) 加载 SKILL.md。

    Args:
        registry: 技能注册表
        dirs: 搜索目录列表 (None = 用 ``discover_skill_md_dirs()`` + shipped 兜底)
        gating_ctx: 门控上下文 (None = 不门控, v1 行为)
        script_runner: 注入到 SkillMdSkill 的脚本执行器 (含 sandbox + allowed_roots)

    Returns:
        成功加载的 skill 数量 (跳过的不计)。

    Notes:
        - 调用方应负责异常隔离 (本函数不抛异常, 失败记 WARNING)。
        - 主要供 ``InprocSkillAdapter`` 在 ``__init__`` 末尾 guarded 调用。
        - 默认装载路径 (``dirs is None``) 会拼上随包分发的 shipped starter
          (例: ``academic-search``) 作为最低优先级 fallback。显式传 ``dirs``
          时调用方完全掌控,不自动追加 shipped。
        - shipped dir **不**参与 ``ScriptRunner.allowed_roots`` (那是
          ``discover_skill_md_dirs()`` 的职责),避免放宽脚本沙箱边界。
    """
    if dirs is None:
        user_dirs = discover_skill_md_dirs()
        shipped = _discover_shipped_dir()
        effective_dirs = list(user_dirs)
        if shipped is not None and shipped not in effective_dirs:
            effective_dirs.append(shipped)
        skill_dirs = effective_dirs
    else:
        skill_dirs = [Path(d) for d in dirs]

    if not skill_dirs:
        return 0

    loader = SkillMdHotLoader(
        registry,
        skill_dirs,
        gating_ctx=gating_ctx,
        script_runner=script_runner,
    )
    loaded, _ = loader.scan_and_load()
    return loaded
