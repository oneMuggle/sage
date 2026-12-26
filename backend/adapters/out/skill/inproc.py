"""进程内 skill registry adapter (PR-7)。

包装 ``backend.skills.registry.SkillRegistry``,实现
``backend.ports.skill.SkillPort`` 协议。

设计要点
--------

- 接受外部注入的 ``SkillRegistry``(便于测试用 mock 替换);缺省情况下
  使用新建的 ``SkillRegistry`` 并自动 ``register_all_skills()`` 装载
  4 个 builtin skills (search / writer / coder / travel)。
- ``list_skills`` 把 ``SkillSchema``(带 parameters / examples JSON)
  转成端口侧的纯 ``SkillSpec``。
- ``execute`` 内部直接调用 ``skill.execute(params, context)`` (同步),
  然后 ``SkillResult`` 已经是 ``skills.base.SkillResult`` 的实例,
  字段与 ``domain.skill.SkillResult`` 一致,直接构造 domain 版本返回。
- ``is_enabled`` / ``set_enabled`` / ``usage_count`` / ``bump_usage``
  是端口协议外的扩展方法(给路由层用),enabled 状态默认全开、
  usage_count 内存累计,路由层负责序列化。
- 技能未注册 / 已禁用时 ``execute`` 返回 ``success=False, error=...``,
  **不抛异常**,与端口契约"失败时 success=False 并携带 error"一致。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Set,
    Tuple,
    Union,
)

from sage_core import SkillResult, SkillSpec
from sage_core.repositories import SkillPort  # noqa: F401  (structural typing target)

from backend.skills.notifications import get_notification_hub
from backend.skills.registry import SkillRegistry as _SkillRegistry
from backend.skills.specialist_skills import (
    SPECIALIST_SKILL_PREFIX,
    agent_id_from_private_skill,
    discover_specialist_skill_dirs,
    resolve_specialist_allowlist,
    skill_name_prefix,
)
from backend.tools.bash_validation import validate_bash
from backend.tools.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionEnforcer,
    load_enforcer_from_settings,
)

# Client-facing skill responses use a logical placeholder instead of exposing
# filesystem locations. Internal loaders and file operations retain real paths.
_SAFE_SKILL_PATH = "."


def normalize_skill_content(content: Any) -> str:
    """把技能返回的 content 统一成 str。

    技能实现的 content 可能是 dict / list / 数字 / None —— 直接透传给
    前端会让渲染端拿到非字符串。统一序列化成可读文本:
      - str → 原样返回
      - None → ""
      - dict / list / tuple → JSON (ensure_ascii=False, indent=2, default=str)
      - 其他 → str()
    """
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, (dict, list, tuple)):  # noqa: UP038
        try:
            return json.dumps(content, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            return str(content)
    return str(content)

if TYPE_CHECKING:
    from backend.skills.skill_md.auto_activation import AutoActivationResult


class InprocSkillAdapter:
    """``SkillPort`` 的 in-process 实现 (PR-7)。

    SKILL.md 适配层 (v1)
    ---------------------

    PR-7 之后扩展: 在 ``__init__`` 末尾尝试调用 ``register_skill_md_skills``
    从 ``discover_skill_md_dirs()`` 发现的目录加载 AgentSkills 规范的
    SKILL.md 技能。SKILL.md 技能与 4 个 builtin 共享同一个 ``SkillRegistry``,
    builtin 名字永远胜 (冲突时 SKILL.md 被 skip + WARNING 日志)。

    路由层调用 ``list_skills_extended()`` (而非 ``list_skills()``) 拿到
    包含 ``source / body / base_dir / version`` 等扩展字段的 dict 列表,
    用于前端折叠展示 SKILL.md 的 body。
    """

    def __init__(
        self,
        registry: Optional[_SkillRegistry] = None,
        enforcer_factory: Optional[Callable[[], PermissionEnforcer]] = None,
    ) -> None:
        # 接受外部注入(用于测试)或使用新建 registry 并装载 builtin
        if registry is not None:
            self._registry = registry
        else:
            from backend.skills import register_all_skills

            self._registry = _SkillRegistry()
            register_all_skills(self._registry)
        # M1: REST/port skill dispatch has no approval gate, so approval decisions
        # fail closed instead of being mistaken for local HTTP authentication.
        self._enforcer_factory = enforcer_factory or load_enforcer_from_settings
        # v1: SKILL.md 适配层 (guarded 调用, 失败不破坏 adapter 构造)
        self._script_runner = None
        self._settings_repo = None  # requires.config 门控注入点 (Task 1)
        self._skill_md_loader = None  # 持久持有 loader (缺口 #12): rescan 复用哈希缓存
        # 专家私有技能 loader（M1，spec §5.2）：每个 agent 一个带名字前缀的
        # loader，共享同一 registry；前缀形如 ``specialist__<agent_id>__``。
        self._private_loaders: List[Tuple[str, Any]] = []
        # rescan 在 FastAPI threadpool 中运行; 串行化共享可变状态 (_dirs / _gating_ctx /
        # loader.skipped / loader._loaded_this_scan) 的读写, 避免并发 rescan 互相污染返回值。
        self._scan_lock = threading.Lock()
        skill_dirs = []
        try:
            from backend.adapters.out.skill_script.cli_confirmation import (
                ConfiguredScriptConfirmationAdapter,
            )
            from backend.adapters.out.skill_script.subprocess_sandbox import (
                SubprocessSandboxAdapter,
            )
            from backend.skills.skill_md.loader import (
                SkillMdHotLoader,
                _discover_shipped_dir,
                build_gating_context_for_dirs,
                discover_skill_md_dirs,
            )
            from backend.skills.skill_md.script_runner import ScriptRunner

            skill_dirs = discover_skill_md_dirs()
            self._script_runner = ScriptRunner(
                sandbox=SubprocessSandboxAdapter(),
                confirmer=ConfiguredScriptConfirmationAdapter.from_environment(),
                allowed_roots=list(skill_dirs),
            )
            from backend.skills import (
                register_skill_md_skills,  # noqa: F401  (kept for other callers)
            )

            # Build registration dirs = user roots + shipped fallback (dedup by resolved path).
            # Shipped is registered (so e.g. academic-search becomes visible) but MUST NOT
            # be added to ScriptRunner.allowed_roots above (security boundary stays narrow).
            registration_dirs = list(skill_dirs)
            seen = {p.resolve() for p in registration_dirs}
            shipped = _discover_shipped_dir()
            if shipped is not None:
                shipped_resolved = shipped.resolve()
                if shipped_resolved not in seen:
                    registration_dirs.append(shipped)
                    seen.add(shipped_resolved)

            # requires.config 门控需要 settings 快照 (缺口 #11)。
            # DB 不可用时降级为"无配置" —— 技能被跳过, 不影响 adapter 构造。
            try:
                from backend.data.settings_repo import SettingsRepository

                self._settings_repo = SettingsRepository()
            except Exception as exc:  # noqa: BLE001 — adapter 构造必须容错
                logging.getLogger(__name__).warning(
                    "SkillMd settings repo unavailable: %s", exc
                )

            # 持久持有 loader (缺口 #12): rescan 时复用同一 loader 实例,
            # 使 _file_hashes / _loaded_paths 跨调用保留, 才能真正触发 hot_reload。
            self._skill_md_loader = SkillMdHotLoader(
                self._registry,
                dirs=[Path(p) for p in registration_dirs],
                gating_ctx=build_gating_context_for_dirs(
                    registration_dirs, settings_repo=self._settings_repo
                ),
                script_runner=self._script_runner,
            )
            with self._scan_lock:
                self._skill_md_loader.scan_and_load()
                # 专家私有技能与全局技能共享同一 registry（M1，spec §5.2），
                # 私有技能名带 ``specialist__<agent_id>__`` 前缀避免互覆。
                self._sync_private_loaders(list(skill_dirs))
        except Exception as exc:  # noqa: BLE001 — adapter 构造必须容错
            import logging

            logging.getLogger(__name__).warning("SkillMd loader skipped in adapter init: %s", exc)
        # PR-C: store SkillMdHotLoader dirs + SkillMdImporter for rescan_skill_mds / import_skill_mds
        try:
            from backend.skills.skill_md.importer import SkillMdImporter

            self._skill_dirs = list(skill_dirs)
            self._skill_importer = SkillMdImporter(
                self._registry,
                script_runner=self._script_runner,
            )
        except Exception as exc:  # noqa: BLE001 - adapter init must be tolerant
            import logging

            logging.getLogger(__name__).warning("SkillMd rescan/import wiring skipped: %s", exc)
            self._skill_dirs = []
            self._skill_importer = None
        # enabled 状态: 未登记视为 enabled
        self._enabled: Dict[str, bool] = {}
        self._hydrate_enabled_from_db()
        # usage_count: 进程内累计, 启动时从 skill_usage 表回填持久化计数
        # （"重启不归零"）; 运行期 bump 同时写内存 + DB。
        self._usage_count: Dict[str, int] = {}
        self._hydrate_usage_from_db()
        # 归档策展状态（spec 2026-08-02-skill-curator-lifecycle）：DB 为持久真相，
        # 内存 Set 为热缓存（auto_activate / slash / list 读它，零 DB）；
        # 启动从 skill_lifecycle 表回填（重启不丢）。
        self._archived: Set[str] = set()
        self._hydrate_archived_from_db()
        # M10: slash command 索引 (从 registry 一次性构建)
        from backend.skills.skill_md.slash_registry import SlashCommandRegistry

        self._slash_registry: SlashCommandRegistry = SlashCommandRegistry.from_registry(
            self._registry,
        )

    # ========== SkillPort 协议方法 ==========

    def resolve_allowlist(self, patterns: Optional[Iterable[str]]) -> Optional[Set[str]]:
        """把专家 ``skills`` 模式列表解析为具体技能名集合（M1，spec §5.1）。

        ``None`` / 空列表 → ``None``（不受限）；通配模式按当前注册表里的
        **公开**技能名做前缀展开（私有技能必须经 ``resolve_agent_allowlist``
        显式并入，避免 ``*`` 意外放行他人私有技能）。解析在调用侧完成一次，
        随后作为 ``allowed`` 传入四个入口，避免每入口重复扫描。
        """
        from backend.domain.skill_scope import resolve_skill_allowlist

        return resolve_skill_allowlist(patterns, self._public_skill_names())

    def resolve_agent_allowlist(
        self, patterns: Optional[Iterable[str]], agent_id: Optional[str]
    ) -> Optional[Set[str]]:
        """专家会话的技能允许集：公开技能 + 本人私有技能（M1，spec §5.2）。

        与 ``resolve_allowlist`` 的差异：把 ``specialist__<agent_id>__*``
        私有技能按短名参与模式匹配并并入结果；同名时私有遮蔽全局。
        ``agent_id`` 为空/非法 → 退化为公开技能解析。
        """
        return resolve_specialist_allowlist(
            patterns, self._registry.list_names(), agent_id
        )

    def _public_skill_names(self) -> List[str]:
        """注册表中的公开技能名（排除所有专家私有技能）。"""
        return [
            name
            for name in self._registry.list_names()
            if not name.startswith(SPECIALIST_SKILL_PREFIX)
        ]

    @staticmethod
    def _scope_denies(name: str, allowed: Optional[Set[str]]) -> bool:
        """技能作用域判定（M1，spec §5.1/§5.2）。

        - 公开技能：``allowed is None`` 不受限，否则必须在集合内；
        - 私有技能：即使 ``allowed is None`` 也不可见 —— 必须由
          ``resolve_agent_allowlist`` 显式并入本人私有技能名。
        """
        if agent_id_from_private_skill(name) is not None:
            return allowed is None or name not in allowed
        return allowed is not None and name not in allowed

    def is_scope_denied(self, name: str, allowed: Optional[Set[str]]) -> bool:
        """供路由/工具层复用的作用域判定（含私有技能默认遮罩）。"""
        return self._scope_denies(name, allowed)

    def _sync_private_loaders(self, script_dirs: List[Path]) -> None:
        """同步 ``~/.sage/specialists/*/skills`` 私有技能 loader（M1，spec §5.2）。

        调用方需持有 ``_scan_lock``。目录消失的专家会注销其私有技能，
        避免 stale 可见；单个目录故障不影响其他专家。
        """
        from backend.skills.skill_md.loader import (
            SkillMdHotLoader,
            build_gating_context_for_dirs,
        )

        existing = dict(self._private_loaders)
        private_dirs = discover_specialist_skill_dirs()
        loaders: List[Tuple[str, Any]] = []
        for agent_id, skills_dir in private_dirs:
            loader = existing.pop(agent_id, None)
            gating_ctx = build_gating_context_for_dirs(
                [skills_dir], settings_repo=self._settings_repo
            )
            if loader is None:
                loader = SkillMdHotLoader(
                    self._registry,
                    dirs=[skills_dir],
                    gating_ctx=gating_ctx,
                    script_runner=self._script_runner,
                    name_prefix=skill_name_prefix(agent_id),
                )
            else:
                loader._dirs = [skills_dir]
                loader._gating_ctx = gating_ctx
            try:
                loader.scan_and_load()
            except Exception as exc:  # noqa: BLE001 — 单个专家失败不阻断其他专家
                logging.getLogger(__name__).warning(
                    "专家私有技能扫描失败 (%s): %s", agent_id, exc
                )
            loaders.append((agent_id, loader))
        # 已删除的专家目录：注销其私有技能
        for agent_id in existing:
            prefix = skill_name_prefix(agent_id)
            for name in list(self._registry.list_names()):
                if name.startswith(prefix):
                    self._registry.unregister(name)
        self._private_loaders = loaders
        if self._script_runner is not None:
            # 私有技能目录与用户技能目录同属本地信任域，允许其脚本执行。
            self._script_runner._allowed_roots = list(script_dirs) + [
                d for _, d in private_dirs
            ]

    def list_skills(self, allowed: Optional[Set[str]] = None) -> List[SkillSpec]:
        """返回所有已注册技能的 spec(按注册顺序)。

        ``allowed`` 非 None 时只返回允许集内的技能（专家技能作用域）。
        """
        specs: List[SkillSpec] = []
        for schema in self._registry.list():
            if self._scope_denies(schema.name, allowed):
                continue
            specs.append(
                SkillSpec(
                    name=schema.name,
                    description=schema.description,
                    triggers=list(schema.triggers),
                    parameters=dict(schema.parameters),
                    examples=list(schema.examples),
                )
            )
        return specs

    async def execute(
        self,
        name: str,
        action: str,
        args: Dict[str, Any],
        allowed: Optional[Set[str]] = None,
    ) -> SkillResult:
        """执行技能。

        - ``allowed`` 非 None 且技能不在允许集内 → ``success=False``
          （专家技能作用域，fail-closed；先于存在性检查，不泄漏技能名）
        - 技能不存在 → success=False
        - 技能 disabled → success=False
        - 工具未注入(context={}) 大多数 builtin 会返回 success=False
          ("搜索工具不可用" 等),这是 builtin 的设计行为,不在本层包装。
        - **成功路径自动记使用**（bump_usage + DB 持久化）——
          覆盖 REST / SkillTool / 任何走本方法的调用方。
        """
        denial = self._execution_denial(name, allowed)
        if denial is not None:
            return denial
        # BaseSkill.execute 接收 (params, context); action 当前未用
        # (BaseSkill 是单动作技能, action 留给未来的 multi-action skill)
        skill = self._registry.get(name)
        assert skill is not None  # exists() 已 guard
        # Only the SKILL.md script path dispatches an external process.  Preserve
        # the legacy builtin/body REST contract while gating the dangerous path.
        # T-3: 两层闸口串联 —— 第一道是用户显式授权的 fail-closed 开关
        # （script_policy.is_script_execution_allowed，缺省关闭），
        # 第二道是既有的模式矩阵权限执行器。任一不过即拒绝。
        if self._is_script_dispatch(skill, args):
            if not self._is_script_allowed():
                return SkillResult(
                    success=False,
                    error=(
                        "技能脚本执行未启用：请在设置 → 技能 中开启"
                        "「允许执行技能脚本」"
                    ),
                    metadata={"permission_denied": True},
                )
            denied = self._enforce_permission(args)
            if denied is not None:
                return denied
        try:
            if hasattr(skill, "execute_v2"):
                raw = await skill.execute_v2(params=args, context={})
            else:
                raw = skill.execute(args, context={})
        except Exception as exc:  # pragma: no cover - 防御性兜底
            return SkillResult(
                success=False,
                error=f"skill execution failed: {exc}",
            )
        if raw.success:
            self.bump_usage(name)
        # skills.base.SkillResult 字段与 domain.skill.SkillResult 一致
        # (success / content / metadata / error),直接构造 domain 版本
        return SkillResult(
            success=raw.success,
            content=normalize_skill_content(raw.content),
            metadata=dict(raw.metadata),
            error=raw.error,
        )

    def _execution_denial(
        self, name: str, allowed: Optional[Set[str]]
    ) -> Optional[SkillResult]:
        """执行前闸口：允许集 / 存在性 / 可用性。

        专家技能作用域（M1，spec §5.1）fail-closed —— 允许集外的技能在
        存在性检查之前就拒绝，不泄漏"该技能是否存在"。
        """
        if self._scope_denies(name, allowed):
            return SkillResult(
                success=False,
                error=f"skill '{name}' is not permitted for this specialist",
                metadata={"permission_denied": True},
            )
        if not self._registry.exists(name):
            return SkillResult(
                success=False,
                error=f"skill '{name}' not found",
            )
        if not self.is_available(name):
            return SkillResult(
                success=False,
                error=f"skill '{name}' is disabled or archived",
            )
        return None

    def _is_script_dispatch(self, skill: Any, args: Dict[str, Any]) -> bool:
        """Return true only for SKILL.md's external-script execution path."""
        from backend.skills.skill_md.skill import SkillMdSkill

        return isinstance(skill, SkillMdSkill) and args.get("script") is not None

    def _is_script_allowed(self) -> bool:
        """T-3 第一道闸口：fail-closed 开关查询。

        惰性导入 ``script_policy`` 避免 adapters ↔ skills 模块级循环；
        读取失败时由 script_policy 内部 fail-closed 返回 False。
        """
        from backend.skills.skill_md.script_policy import is_script_execution_allowed

        try:
            return is_script_execution_allowed()
        except Exception as exc:  # noqa: BLE001 - 双重保险：脚本政策层之外的意外
            logging.getLogger(__name__).warning(
                "技能脚本开关查询失败，拒绝执行: %s", exc
            )
            return False

    def _enforce_permission(self, args: Dict[str, Any]) -> Optional[SkillResult]:
        """Check skill EXECUTE permission; no HTTP approval channel exists."""
        try:
            try:
                enforcer = self._enforcer_factory()
            except Exception as exc:  # noqa: BLE001 - fail closed on settings failure
                logging.getLogger(__name__).warning(
                    "技能权限执行器构造失败，回退默认 enforcer: %s", exc
                )
                enforcer = PermissionEnforcer(
                    mode=DEFAULT_PERMISSION_MODE,
                    rules=(),
                    bash_validator=validate_bash,
                )
            decision = enforcer.check("skill", args)
        except Exception as exc:  # noqa: BLE001 - permission checks fail closed
            logging.getLogger(__name__).warning("技能权限检查失败，拒绝执行: %s", exc)
            return SkillResult(
                success=False,
                error=f"权限拒绝: 权限检查失败: {exc}",
                metadata={"permission_denied": True},
            )
        if decision.allowed and not decision.needs_approval:
            return None
        logging.getLogger(__name__).info(
            "InprocSkillAdapter 权限拒绝: skill reason=%s", decision.reason
        )
        return SkillResult(
            success=False,
            error=f"权限拒绝: {decision.reason}",
            metadata={"permission_denied": True},
        )

    # ========== 路由层辅助方法 (端口协议外) ==========

    def has_skill(self, name: str) -> bool:
        """技能是否已注册(路由层用来在 execute 前判 404)。"""
        return self._registry.exists(name)

    def is_available(self, name: str) -> bool:
        """Whether a registered skill may be invoked right now."""
        return self._registry.exists(name) and self.is_enabled(name) and not self.is_archived(name)

    def is_enabled(self, name: str) -> bool:
        """技能是否启用(默认 True)。"""
        return self._enabled.get(name, True)

    def set_enabled(self, name: str, enabled: bool) -> bool:
        """设置技能 enabled 状态并持久化。返回 False 表示技能名不存在。"""
        if not self._registry.exists(name):
            return False
        self._enabled[name] = bool(enabled)
        try:
            from backend.skills.lifecycle import get_lifecycle_store

            get_lifecycle_store().set_enabled(name, enabled)
        except Exception as exc:  # noqa: BLE001 - best-effort 契约
            import logging

            logging.getLogger(__name__).warning(
                f"Skill lifecycle persist failed for {name!r}: {exc}"
            )
        return True

    def usage_count(self, name: str) -> int:
        """技能累计使用次数。"""
        return self._usage_count.get(name, 0)

    def bump_usage(self, name: str) -> None:
        """execute 成功时调用,累计 usage_count。

        内存态累计（供列表即时读取）+ best-effort 持久化到 ``skill_usage``
        表（重启不归零）。DB 写入失败只 warning, 不影响热路径。
        """
        if not self._registry.exists(name):
            return
        self._usage_count[name] = self._usage_count.get(name, 0) + 1
        try:
            from backend.skills.usage import get_usage_store

            get_usage_store().bump(name, success=True)
        except Exception as exc:  # noqa: BLE001 - best-effort 契约
            import logging

            logging.getLogger(__name__).warning(
                f"Skill usage persist failed for {name!r}: {exc}"
            )

    def _hydrate_usage_from_db(self) -> None:
        """从 ``skill_usage`` 表回填持久化使用计数（best-effort）。

        使 ``usage_count()`` 在进程重启后仍返回历史累计值（review HIGH）。
        仅回填 registry 中真实存在的技能; DB 不可用 / 表不存在时跳过。
        """
        try:
            from backend.skills.usage import get_usage_store

            for stat in get_usage_store().get_all():
                name = stat.get("name")
                if name and self._registry.exists(name):
                    self._usage_count[name] = int(stat.get("use_count", 0))
        except Exception as exc:  # pragma: no cover - 防御性兜底
            import logging

            logging.getLogger(__name__).debug(f"技能使用计数回填跳过: {exc}")

    # ========== Skill 生命周期 (curator): active/stale/archived ==========

    def _hydrate_archived_from_db(self) -> None:
        """从 ``skill_lifecycle`` 表回填归档集合（best-effort，重启不丢）。

        仅收 registry 中真实存在的技能（仿 ``_hydrate_usage_from_db``）。
        """
        try:
            from backend.skills.lifecycle import get_lifecycle_store

            for name in get_lifecycle_store().get_archived_names():
                if name and self._registry.exists(name):
                    self._archived.add(name)
        except Exception as exc:  # pragma: no cover - 防御性兜底
            import logging

            logging.getLogger(__name__).debug(f"技能归档状态回填跳过: {exc}")

    def _hydrate_enabled_from_db(self) -> None:
        """从 ``skill_lifecycle`` 回填显式禁用技能（best-effort）。"""
        try:
            from backend.skills.lifecycle import get_lifecycle_store

            for name in get_lifecycle_store().get_disabled_names():
                if name and self._registry.exists(name):
                    self._enabled[name] = False
        except Exception as exc:  # pragma: no cover - 防御性兜底
            import logging

            logging.getLogger(__name__).debug(f"技能开关状态回填跳过: {exc}")

    def is_archived(self, name: str) -> bool:
        """技能是否已归档（内存热缓存，O(1)）。"""
        return name in self._archived

    def set_archived(self, name: str, archived: bool) -> bool:
        """设置归档状态。返回 False 表示技能名不存在（路由层 → 404）。

        DB 持久真相 + 内存热缓存双写（仿 ``set_enabled``，但持久化到
        ``skill_lifecycle`` 表，重启不丢）。DB 写失败只 warning（best-effort），
        内存态仍更新以保证本次会话一致。
        """
        if not self._registry.exists(name):
            return False
        try:
            from backend.skills.lifecycle import get_lifecycle_store

            get_lifecycle_store().set_archived(name, archived)
        except Exception as exc:  # noqa: BLE001 - best-effort 契约
            import logging

            logging.getLogger(__name__).warning(
                f"Skill lifecycle persist failed for {name!r}: {exc}"
            )
        if archived:
            self._archived.add(name)
        else:
            self._archived.discard(name)
        return True

    def lifecycle_map(self) -> Dict[str, str]:
        """批量计算全量 name → lifecycle（active/stale/archived）。

        active/stale 读取时即时算（对 ``now`` 比较 ``skill_usage.last_used_at``），
        archived 取内存缓存。供 ``list_skills_extended`` 一次性调用（非热路径）。
        """
        from backend.skills.lifecycle import classify_lifecycle, get_stale_threshold_ms
        from backend.skills.usage import get_usage_store

        usage = {row["name"]: row for row in get_usage_store().get_all()}
        now_ms = int(time.time() * 1000)
        result: Dict[str, str] = {}
        for name in self._registry.list_names():
            last = (usage.get(name) or {}).get("last_used_at")
            result[name] = classify_lifecycle(
                last, name in self._archived, now_ms, get_stale_threshold_ms()
            )
        return result

    # ========== A16: Skill Auto-Activation ==========

    def auto_activate(
        self,
        message: str,
        allowed: Optional[Set[str]] = None,
    ) -> AutoActivationResult:
        """按用户消息自动匹配 SKILL.md 的 ``when_to_use``, 返回注入上下文块。

        聊天层 (``ChatService._run_turn_inner`` 步骤 2.6) 在组装本轮
        system prompt 前结构性探测并调用本方法, 把命中技能的 body
        作为动态段追加 —— 不进 frozen snapshot, 不写 storage。

        参与自动匹配的候选过滤 (全部满足):
          - SKILL.md 技能 (builtin 无 ``when_to_use`` 字段, 天然排除)
          - enabled (``set_enabled(False)`` 的技能不参与)
          - ``dispatch.disable_model_invocation`` 为 False (v2 元数据:
            作者显式声明"禁止模型自动触发"时尊重该意图)
          - 在 ``allowed`` 内 (专家技能作用域, M1;``None`` = 不受限)

        Returns:
            ``AutoActivationResult`` (``names`` + ``context_block``)。

        Note:
            永不外抛 —— 聊天层按 best-effort 语义依赖本契约,
            任何内部故障降级为空结果 (只 debug 日志)。
        """
        # 延迟导入避免循环 (与本模块其他 skill_md 引用同策略)
        from backend.skills.skill_md.auto_activation import (
            AutoActivationResult as _Result,
            auto_activate,
        )
        from backend.skills.skill_md.skill import SkillMdSkill

        if not message:
            return _Result()
        try:
            docs = []
            for schema in self._registry.list():
                if self._scope_denies(schema.name, allowed):
                    continue
                skill = self._registry.get(schema.name)
                if not isinstance(skill, SkillMdSkill):
                    continue
                if not self.is_enabled(schema.name):
                    continue
                # 归档技能不参与自动激活（spec：可用性 = enabled ∧ ¬archived）
                if self.is_archived(schema.name):
                    continue
                doc = skill._doc
                if doc.dispatch.disable_model_invocation:
                    continue
                docs.append(doc)
            result = auto_activate(message, docs)
            # 命中技能记使用（bump_usage + DB 持久化）——自动激活也是"使用"
            for matched in result.names:
                self.bump_usage(matched)
            return result
        except Exception as exc:  # noqa: BLE001 — best-effort 契约
            import logging

            logging.getLogger(__name__).debug("A16 auto_activate failed: %s", exc)
            return _Result()

    def allowed_tools_for(
        self, names: Optional[Iterable[str]]
    ) -> List[str]:
        """给定技能名集合 → 各 SKILL.md ``allowed-tools`` 的并集（保序去重）。

        2026-12-25 M10：供聊天层按「本轮自动激活的技能」自动加载延迟工具组
        （如 office-ooxml → office 组）。best-effort：未知/非 SKILL.md 技能
        忽略，任何异常返回已收集部分。
        """
        result: List[str] = []
        try:
            for name in names or ():
                skill = self._registry.get(str(name))
                doc = getattr(skill, "_doc", None)
                for tool in getattr(doc, "allowed_tools", None) or ():
                    if tool and str(tool) not in result:
                        result.append(str(tool))
        except Exception:  # noqa: BLE001 — best-effort 契约
            return result
        return result

    # ========== M10: slash command 暴露 ==========

    async def execute_command(
        self,
        command: str,
        args: Union[List[str], Tuple[str, ...]] = (),
        allowed: Optional[Set[str]] = None,
    ) -> SkillResult:
        """通过 slash command 触发 SKILL.md 技能 (M10)。

        委托 ``SlashCommandRegistry.execute_command`` (走 ``SkillMdSkill.execute_v2``
        v1 body fallback 路径)。返回的 ``content`` 是 SKILL.md body,
        供聊天层注入 system prompt 模板。

        当 args 首个元素形如 ``script=<path>`` 时，解析为脚本分发，
        **走 ``self.execute``（而非 slash_registry）以确保权限闸口
        （``_enforce_permission``）生效** —— 与 REST ``POST /skills/{name}/execute``
        同一权限模型，防止 slash 路径绕过权限检查。

        ``allowed`` 非 None 时，对应技能必须落在允许集内，否则抛
        ``LookupError``（路由层 → 404；与未知命令同构，不泄漏存在性）。

        Args:
            command: slash command 名 (带或不带 ``/``)
            args: 命令参数列表 (透传给 execute_v2 params)
            allowed: 专家技能作用域（M1，spec §5.1）；None = 不受限

        Returns:
            SkillResult: 成功时 ``content`` 是 SKILL.md body

        Raises:
            LookupError: 命令未注册或不在允许集内（路由层转 404）
        """
        if self._command_unavailable(command):
            raise LookupError(f"slash command unavailable: {command!r}")
        # 专家技能作用域（M1）：与未知命令同构处理，避免泄漏技能存在性
        resolved_scope = self._slash_registry.resolve(command)
        if resolved_scope is not None and self._scope_denies(
            resolved_scope.name, allowed
        ):
            raise LookupError(f"slash command unavailable: {command!r}")

        # T-2: 检测 args 中的 script=<path> 前缀 → 走权限闸口分发
        script_path, rest_args = self._extract_script_from_args(args)
        if script_path is not None:
            # 解析 slash command 对应的技能名
            resolved = self._slash_registry.resolve(command)
            if resolved is None:
                raise LookupError(f"slash command unknown: {command!r}")
            # 必须走 self.execute（不是 slash_registry）以触发 _enforce_permission
            return await self.execute(
                resolved.name,
                "",
                {"script": script_path, "args": rest_args},
                allowed=allowed,
            )

        result = await self._slash_registry.execute_command(
            command_name=command,
            args=tuple(args),
        )
        # 成功路径自动记使用（bump_usage + DB 持久化）
        if result.success:
            resolved = self._slash_registry.resolve(command)
            if resolved is not None:
                self.bump_usage(resolved.name)
        # SkillMdSkill.execute_v2 返回 backend.skills.base.SkillResult (含 metadata dict)
        # 路由层需要的是 backend.domain.skill.SkillResult,字段同构,直接构造
        return SkillResult(
            success=result.success,
            content=normalize_skill_content(result.content),
            metadata=dict(result.metadata),
            error=result.error,
        )

    @staticmethod
    def _extract_script_from_args(
        args: Union[List[str], Tuple[str, ...]],
    ) -> Tuple[Optional[str], List[str]]:
        """从 args 首个元素提取 ``script=<path>`` 前缀。

        Returns:
            (script_path, remaining_args): script_path 为 None 表示无 script 前缀。

        Examples:
            ``["script=scripts/scan.py", "arg1"]`` → ``("scripts/scan.py", ["arg1"])``
            ``["arg1", "arg2"]`` → ``(None, ["arg1", "arg2"])``
            ``[]`` → ``(None, [])``
        """
        if not args:
            return None, list(args)
        first = args[0]
        if isinstance(first, str) and first.startswith("script="):
            script_path = first[len("script=") :]
            if script_path:  # 拒绝空路径 "script="
                return script_path, list(args[1:])
        return None, list(args)

    def list_slash_commands(self, allowed: Optional[Set[str]] = None) -> List[str]:
        """列出所有已注册的 slash command (M10)，排除已归档/不可用技能。

        ``allowed`` 非 None 时仅返回允许集内的命令（专家技能作用域，M1）。
        """
        commands = []
        for cmd in self._slash_registry.list_commands():
            if self._command_unavailable(cmd):
                continue
            resolved = self._slash_registry.resolve(cmd)
            if resolved is not None and self._scope_denies(resolved.name, allowed):
                continue
            commands.append(cmd)
        return commands

    def _command_unavailable(self, command: str) -> bool:
        """Return true when command's skill is disabled or archived."""
        resolved = self._slash_registry.resolve(command)
        return resolved is not None and not self.is_available(resolved.name)

    def _command_archived(self, command: str) -> bool:
        """slash command 对应的技能是否已归档。"""
        resolved = self._slash_registry.resolve(command)
        return resolved is not None and self.is_archived(resolved.name)

    def _rebuild_slash_registry(self) -> None:
        """Refresh the immutable slash-command index after registry mutations."""
        from backend.skills.skill_md.slash_registry import SlashCommandRegistry

        self._slash_registry = SlashCommandRegistry.from_registry(self._registry)

    # ========== Skills management: SKILL.md 删除 (PR-A) ==========

    def delete_skill_md(self, name: str) -> Dict[str, Any]:
        """Public API: 物理删除一个 SKILL.md 技能 (委托给 SkillMdDeleter)。

        仅可删 SKILL.md 技能 (source='skillmd')。builtin 拒绝 — 由
        ``SkillMdDeleter`` 抛 ``BuiltinSkillError``。

        Args:
            name: 技能名 (匹配 ``^[a-z0-9-]{1,64}$``)。

        Returns:
            dict: ``{"deleted": True, "name": str, "base_dir": "."}``.
            The logical path is intentionally safe for REST/IPC clients; the
            deleter retains the real filesystem path for internal auditing.

        Raises:
            BuiltinSkillError: name 是 builtin (路由层 → 400)
            SkillMdNotFoundError: name 在 registry 不存在或 base_dir 无目录
                (路由层 → 404)
            ValueError: name 非法 或 base_dir 跑出 SAGE_SKILLS_DIR (路由层 → 400)
            FileNotFoundError: SAGE_SKILLS_DIR 未配置 (路由层 → 500)
        """
        # 延迟导入避免循环 (delete.py 依赖 SkillRegistry, 已 import; 这里
        # 引入 SkillMdDeleter 仅供管理 API 使用,不影响路由热路径)
        from backend.skills.skill_md.delete import SkillMdDeleter

        registered = self._registry.get(name)
        if registered is None:
            # Keep the deleter's established 404 semantics for unregistered names.
            deleter = SkillMdDeleter(self._registry)
        else:
            from backend.skills.skill_md.skill import SkillMdSkill

            # Bind the allowed root to the registered document's root rather than
            # rediscovering SAGE_SKILLS_DIR, which may have changed since loading.
            if isinstance(registered, SkillMdSkill) and registered._doc.base_dir is not None:
                registered_base_dir = Path(registered._doc.base_dir)
                registered_root = (
                    registered_base_dir
                    if registered._doc.is_root_file
                    else registered_base_dir.parent
                ).resolve()
                deleter = SkillMdDeleter(self._registry, skills_dir=registered_root)
            else:
                deleter = SkillMdDeleter(self._registry)
        result = deleter.delete(name)
        self._rebuild_slash_registry()
        # Keep the deleter's filesystem result internal; never expose its absolute
        # path through the REST/IPC management response.
        safe_result = dict(result)
        if "base_dir" in safe_result:
            safe_result["base_dir"] = _SAFE_SKILL_PATH
        # 删除成功后广播通知 (缺口 #6a)。此处无 _scan_lock 持有, publish 只
        # 追加到有界 buffer + notify, 非阻塞, 不会与扫描互锁。
        get_notification_hub().publish({"kind": "skill_deleted", "name": name})
        return safe_result

    # ========== PR-C: Skills load-new (rescan + import) ==========

    def rescan_skill_mds(self) -> Dict[str, Any]:
        """重扫 SAGE_SKILLS_DIR / ~/.sage/skills / ./skills, 增量加载/刷新 SKILL.md。

        Returns:
            {
                "loaded": [{"name", "source", "path": "."}],
                "skipped": [{"name", "reason"}],
                "total_loaded": int,
            }
        """
        if self._skill_md_loader is None:  # init-time loader 构造失败
            return {"loaded": [], "skipped": [], "total_loaded": 0}
        from backend.skills.skill_md.loader import (
            _discover_shipped_dir,
            build_gating_context_for_dirs,
            discover_skill_md_dirs,
        )

        with self._scan_lock:
            # 目录可能在 adapter 初始化后才由审批/导入流程创建;每次重扫都
            # 重新发现根目录, 避免永久使用初始化时的快照。
            skill_dirs = discover_skill_md_dirs()
            self._skill_dirs = list(skill_dirs)
            if self._script_runner is not None:
                self._script_runner._allowed_roots = list(skill_dirs)

            # 重建 registration_dirs = user + shipped (与 __init__ 同逻辑)
            registration_dirs = list(skill_dirs)
            seen = {p.resolve() for p in registration_dirs}
            shipped = _discover_shipped_dir()
            if shipped is not None:
                shipped_resolved = shipped.resolve()
                if shipped_resolved not in seen:
                    registration_dirs.append(shipped)
                    seen.add(shipped_resolved)

            # 永远复用 persistent loader, 原地更新目录 + 门控快照。
            # 绝不能重建 loader: 重建会丢掉 _loaded_paths / _file_hashes,
            # 使 registry 中已加载的 SkillMdSkill 在下次 scan 时因
            # existing_path is None 被误判为 duplicate_skillmd, 从此再也不
            # 触发 hot_reload (评审 HIGH)。
            self._skill_md_loader._dirs = [Path(p) for p in registration_dirs]
            self._skill_md_loader._gating_ctx = build_gating_context_for_dirs(
                registration_dirs, settings_repo=self._settings_repo
            )

            self._skill_md_loader.scan_and_load()
            # 专家私有技能目录可能随导入/审批新增，每次重扫同步（M1，spec §5.2）。
            self._sync_private_loaders(list(skill_dirs))
            self._rebuild_slash_registry()
            # 返回本次 scan 中**新加载 + 刷新**的名字 (来自 _loaded_this_scan)。
            # total_loaded 保持"本次 scan 加载数"这一既有 REST/IPC 契约:
            # 前端 Skills.tsx 用 ``total_loaded > 0`` 决定是否弹出"已加载 N 个技能"
            # 提示, 幂等 rescan 必须为 0 才不打扰用户。持久 loader 的 _loaded_paths
            # 是累计集合, 不能直接当 total 用 (会把初始化时自动加载的技能重复计入)。
            loaded_names = list(self._skill_md_loader._loaded_this_scan)
            total_loaded = len(loaded_names)
            skipped = list(self._skill_md_loader.skipped)
            result = {
                "loaded": [
                    {"name": name, "source": "skillmd", "path": _SAFE_SKILL_PATH}
                    for name in loaded_names
                ],
                "skipped": skipped,
                "total_loaded": total_loaded,
            }

        # 扫描锁已释放后再广播 (缺口 #6a)。publish 只追加有界 buffer + notify,
        # 不获取 _scan_lock, 因此与非重入扫描锁不会互锁。
        get_notification_hub().publish(
            {
                "kind": "skills_rescanned",
                "loaded_count": total_loaded,
                "skipped_count": len(skipped),
                "total_loaded": total_loaded,
            }
        )
        return result

    async def import_skill_mds(self, files: List[Any]) -> Dict[str, List[Dict[str, str]]]:
        """异步包装 SkillMdImporter.import_files()。"""
        if self._skill_importer is None:
            return {
                "imported": [],
                "skipped": [{"name": "<unknown>", "reason": "adapter_init_failed"}],
            }
        result = await self._skill_importer.import_files(files)
        self._rebuild_slash_registry()
        # The importer needs the real path for filesystem work, but the adapter
        # result is forwarded to REST/IPC clients and must remain path-neutral.
        safe_result = dict(result)
        safe_result["imported"] = [
            {**item, "path": _SAFE_SKILL_PATH} if "path" in item else dict(item)
            for item in result.get("imported", [])
        ]
        # 导入成功后广播通知 (缺口 #6a)。此处不持有 _scan_lock, publish 非阻塞。
        get_notification_hub().publish(
            {
                "kind": "skills_imported",
                "imported_count": len(safe_result.get("imported", [])),
                "skipped_count": len(safe_result.get("skipped", [])),
            }
        )
        return safe_result

    async def import_skill_directory(
        self, files: List[Any]
    ) -> Dict[str, List[Dict[str, str]]]:
        """异步包装 SkillMdImporter.import_directory()。

        与 ``import_skill_mds`` 一样把结果里的 path 归一化成 ``"."``，
        避免本机绝对路径泄漏到 REST/IPC 响应。
        """
        if self._skill_importer is None:
            return {
                "imported": [],
                "skipped": [{"name": "<unknown>", "reason": "adapter_init_failed"}],
            }
        result = await self._skill_importer.import_directory(files)
        self._rebuild_slash_registry()
        safe_result = dict(result)
        safe_result["imported"] = [
            {**item, "path": _SAFE_SKILL_PATH} if "path" in item else dict(item)
            for item in result.get("imported", [])
        ]
        # 目录导入成功后广播通知 (缺口 #6a)。此处不持有 _scan_lock, publish 非阻塞。
        get_notification_hub().publish(
            {
                "kind": "skills_directory_imported",
                "imported_count": len(safe_result.get("imported", [])),
                "skipped_count": len(safe_result.get("skipped", [])),
            }
        )
        return safe_result

    # ========== 扩展序列化 (PR-8 SKILL.md 适配层) ==========

    def skill_location(self, name: str) -> Optional[str]:
        """返回 SKILL.md 技能的真实磁盘目录（仅主进程 IPC 使用）。

        builtin（代码实现）或技能不存在返回 ``None``。``list_skills_extended``
        对客户端脱敏 ``base_dir``，打开目录/在文件夹中显示需要真实路径，
        因此单独提供只读方法，由路由层做 realpath 白名单校验。
        """
        from backend.skills.skill_md.skill import SkillMdSkill

        skill = self._registry.get(name)
        if not isinstance(skill, SkillMdSkill):
            return None
        doc = getattr(skill, "_doc", None)
        base_dir = getattr(doc, "base_dir", None)
        return str(base_dir) if base_dir is not None else None

    def list_skills_extended(self, allowed: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
        """列出所有技能 + 扩展字段 (供路由层序列化到前端)。

        ``allowed`` 非 None 时仅返回允许集内的技能（专家技能作用域，M1）。
        返回的 dict 包含 SkillSpec 全字段 + 扩展字段:
          - ``source`` (str): ``"builtin"`` 或 ``"skillmd"``
          - ``body`` (str | None): 仅 SKILL.md 有值, 是 markdown body
          - ``base_dir`` (str | None): 仅 SKILL.md 有值, 是 SKILL.md 所在目录绝对路径
          - ``version`` (str | None): 仅 SKILL.md 有值, 是 frontmatter ``version`` 字段
          - ``license`` (str | None): agentskills.io spec 字段 (PR-84 后)
          - ``compatibility`` (str | None): agentskills.io spec 字段 (PR-84 后)
          - ``allowed_tools`` (List[str]): agentskills.io spec 字段 (PR-84 后)

        builtin 技能只输出 SkillSpec 字段, **不** 输出扩展字段 (空 key 省略,
        避免 TS strict optional 报警)。
        """
        # 延迟导入避免循环 (skill_md 依赖 base, base 在更早的初始化阶段)
        from backend.skills.skill_md.skill import SkillMdSkill

        # M2: 来源枚举 —— 让前端能分组「内置 / 推荐模板 / 我的技能」。
        # shipped 目录是随包只读模板; 用户目录里的 SKILL.md 再按
        # frontmatter metadata.provenance 区分 AI 生成 / 用户导入。
        try:
            from backend.skills.skill_md.loader import _discover_shipped_dir

            _shipped_dir = _discover_shipped_dir()
            _shipped_resolved = _shipped_dir.resolve() if _shipped_dir is not None else None
        except Exception:  # noqa: BLE001 — origin 是展示增强,失败回退 user
            _shipped_resolved = None

        def _classify_origin(doc: Any) -> str:
            base = getattr(doc, "base_dir", None)
            if base is not None and _shipped_resolved is not None:
                try:
                    base_resolved = Path(base).resolve()
                    if (
                        base_resolved == _shipped_resolved
                        or _shipped_resolved in base_resolved.parents
                    ):
                        return "shipped"
                except OSError:
                    pass
            metadata = getattr(doc, "metadata", None)
            provenance = (
                metadata.get("provenance") if isinstance(metadata, dict) else None
            )
            if provenance == "agent-created":
                return "generated"
            if provenance == "user-imported":
                return "imported"
            return "user"

        # 生命周期态一次性批量计算（active/stale 读时算，archived 取内存缓存）
        lifecycles = self.lifecycle_map()
        result: List[Dict[str, Any]] = []
        for schema in self._registry.list():
            if self._scope_denies(schema.name, allowed):
                continue
            skill = self._registry.get(schema.name)
            assert skill is not None  # list() 与 get() 同源, exists 已 guard
            is_skillmd = isinstance(skill, SkillMdSkill)
            item: Dict[str, Any] = {
                "name": schema.name,
                "description": schema.description,
                "triggers": list(schema.triggers),
                "parameters": dict(schema.parameters),
                "examples": list(schema.examples),
                "source": "skillmd" if is_skillmd else "builtin",
                "origin": "builtin",
            }
            if is_skillmd:
                # 仅在 SKILL.md 时输出扩展字段
                doc = skill._doc  # type: ignore[attr-defined]
                item["origin"] = _classify_origin(doc)
                item["body"] = doc.body
                # A16: 自动激活触发场景原文，空串表示不参与自动激活
                item["when_to_use"] = doc.when_to_use
                item["base_dir"] = _SAFE_SKILL_PATH if doc.base_dir is not None else None
                item["version"] = doc.version
                # agentskills.io spec optional fields (PR-84): 让 API consumer
                # 能看到 SKILL.md frontmatter 的 license / compatibility /
                # allowed_tools 字段。allowed_tools 是 tuple, 序列化为 list。
                item["license"] = doc.license
                item["compatibility"] = doc.compatibility
                item["allowed_tools"] = list(doc.allowed_tools)
                # v2 DispatchMode 元数据 (M9): 前端根据 user_invocable / command_dispatch
                # 决定如何暴露 (slash command / tool mode),disable_model_invocation
                # 由 chat 层消费 (阻止自动触发),嵌套 dict 形式便于前端 TS 类型推导。
                dp = doc.dispatch
                item["dispatch"] = {
                    "disable_model_invocation": dp.disable_model_invocation,
                    "user_invocable": dp.user_invocable,
                    "user_invocable_name": dp.user_invocable_name,
                    "command_dispatch": dp.command_dispatch,
                }
            # 生命周期态（active/stale/archived）— builtin 与 skillmd 一律计算
            item["lifecycle"] = lifecycles.get(schema.name, "stale")
            result.append(item)
        return result


#: 进程内单例缓存 (M2b 审查加固: 把单例从 backend.api.legacy_routes 搬
#: 到此, 避免 tools -> api 的 import-linter 循环链). 旧 _get_skill_adapter
#: 仍 export 同一单例 (委托此处), 保证 REST 路由与工具共享同一注册表状态.
#:
#: 注: 故意放在 ``InprocSkillAdapter`` class 之后, 让类型注解可以直接引用
#: class 本身, 满足 ruff UP037 (在 ``from __future__ import annotations``
#: 下禁止带引号的 type annotation).
_skill_adapter_singleton: Optional[InprocSkillAdapter] = None


def get_singleton() -> InprocSkillAdapter:
    """惰性构造 + 缓存 InprocSkillAdapter 单例."""
    global _skill_adapter_singleton
    if _skill_adapter_singleton is None:
        _skill_adapter_singleton = InprocSkillAdapter()
    return _skill_adapter_singleton
