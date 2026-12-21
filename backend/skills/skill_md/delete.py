"""SKILL.md 技能删除器。

物理 unlink ``<base_dir>/<skill_name>/`` 目录 + 从 SkillRegistry unregister。

设计要点：
- 仅限 SKILL.md (source='skillmd') 用户技能。builtin 永远拒绝。
- name 校验：^[a-z0-9-]{1,64}$。
- base_dir 必须在 SAGE_SKILLS_DIR 之下 (防御 `..` 路径遍历)。
- 删失败 (rmtree OSError) → 整体抛 + 不动 registry。
- 删成功 → 改 registry (unregister) + logger.warning 审计。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Optional, TypedDict

from backend.utils.sage_home import sage_home

from ..registry import SkillRegistry

logger = logging.getLogger(__name__)

_SKILL_NAME_RE = re.compile(r"^[a-z0-9-]{1,64}$")


class BuiltinSkillError(ValueError):
    """试图删除 builtin (source='builtin') 技能时抛。"""


class SkillMdNotFoundError(FileNotFoundError):
    """试图删除不存在的 skill 时抛。"""


class DeleteSkillResult(TypedDict, total=False):
    """删除结果。"""

    deleted: bool
    name: str
    base_dir: str


class SkillMdDeleter:
    """物理删除一个 SKILL.md 技能 + 从 registry 注销。"""

    def __init__(
        self,
        registry: SkillRegistry,
        *,
        skills_dir: Optional[Path] = None,
    ) -> None:
        self._registry = registry
        # skills_dir 解析延迟到 delete() 时 (避免 builtin-blocked 路径上
        # 解析失败; 也让 __init__ 在缺 SAGE_SKILLS_DIR 时不抛异常)。
        # 首次解析后缓存到 self._skills_dir 供路径校验复用。
        self._explicit_skills_dir = skills_dir
        self._skills_dir: Optional[Path] = None

    def _resolve_skills_dir(self) -> Path:
        """解析 skills_dir: 显式参数 > SAGE_SKILLS_DIR > ./skills > ~/.sage/skills。

        解析成功后写入 ``self._skills_dir`` 缓存, 供 ``_validate_path_under_skills_dir``
        复用, 避免每次调用都做 env/expanduser/is_dir 检查。
        """
        if self._explicit_skills_dir is not None:
            resolved = self._explicit_skills_dir.resolve()
            self._skills_dir = resolved
            return resolved
        env = os.environ.get("SAGE_SKILLS_DIR", "").strip()
        if env:
            p = Path(env).expanduser().resolve()
            if p.is_dir():
                self._skills_dir = p
                return p
        cwd_skills = Path.cwd() / "skills"
        if cwd_skills.is_dir():
            resolved = cwd_skills.resolve()
            self._skills_dir = resolved
            return resolved
        home_skills = sage_home() / "skills"
        if home_skills.is_dir():
            resolved = home_skills.resolve()
            self._skills_dir = resolved
            return resolved
        raise FileNotFoundError(
            "No SAGE_SKILLS_DIR / ./skills / ~/.sage/skills found; cannot resolve delete target"
        )

    def delete(self, name: str) -> DeleteSkillResult:
        if not _SKILL_NAME_RE.match(name):
            raise ValueError(f"Invalid skill name {name!r}: must match ^[a-z0-9-]{{1,64}}$")

        # builtin 检测：registry 里有同名 schema 且不是 SkillMdSkill 实例
        # 此 check 在文件系统解析前 → builtin-blocked 测试不需要 skills_dir。
        if self._registry.exists(name) and self._is_builtin(name):
            raise BuiltinSkillError(
                f"Cannot delete builtin skill {name!r}; builtin skills are read-only"
            )

        registered = self._registry.get(name)
        if registered is None:
            raise SkillMdNotFoundError(f"SKILL.md skill {name!r} is not registered")

        from .skill import SkillMdSkill

        if not isinstance(registered, SkillMdSkill):
            raise BuiltinSkillError(
                f"Cannot delete builtin skill {name!r}; builtin skills are read-only"
            )
        registered_base_dir = registered._doc.base_dir
        if registered_base_dir is None:
            raise SkillMdNotFoundError(
                f"SKILL.md skill {name!r} has no registered filesystem path"
            )

        self._resolve_skills_dir()
        if registered_base_dir.is_symlink():
            raise ValueError(f"Refusing to delete symlink skill path {registered_base_dir}")
        target = Path(registered_base_dir).resolve()
        self._validate_path_under_skills_dir(target)

        if registered._doc.is_root_file:
            skill_file = target / "SKILL.md"
            if not skill_file.is_file() or skill_file.is_symlink():
                raise SkillMdNotFoundError(
                    f"SKILL.md skill {name!r} not found at {skill_file}"
                )
            self._unlink_root_skill_file(target)
        else:
            if target == self._skills_dir.resolve():
                raise ValueError(
                    f"Refusing to delete skills_dir as a directory skill path {target}"
                )
            if not target.is_dir() or not (target / "SKILL.md").is_file():
                raise SkillMdNotFoundError(f"SKILL.md skill {name!r} not found at {target}")
            # Keep registry state until the physical delete succeeds.  If rmtree
            # fails, callers can retry and the registry remains routable.
            shutil.rmtree(target)
        self._registry.unregister(name)

        logger.warning("Deleted SKILL.md skill: name=%s base_dir=%s", name, target)

        return DeleteSkillResult(
            deleted=True,
            name=name,
            base_dir=str(target),
        )

    def _unlink_root_skill_file(self, target: Path) -> None:
        """Unlink root ``SKILL.md`` without following a swapped root symlink.

        ``target`` is resolved and validated before opening it.  Holding the
        directory descriptor while unlinking makes the parent directory stable
        on POSIX; Windows falls back to an inode-equivalent recheck immediately
        before the normal unlink because ``dir_fd`` is unavailable there.
        """
        skill_file = target / "SKILL.md"
        if not skill_file.is_file() or skill_file.is_symlink():
            raise SkillMdNotFoundError(f"SKILL.md skill not found at {skill_file}")

        try:
            directory_fd = os.open(str(target), os.O_RDONLY)
        except OSError:
            # A missing/unreadable root cannot be safely re-resolved.
            raise SkillMdNotFoundError(f"SKILL.md skill not accessible at {target}")

        try:
            if os.unlink in getattr(os, "supports_dir_fd", set()):
                os.unlink("SKILL.md", dir_fd=directory_fd)
                return

            # Windows lacks unlinkat/dir_fd.  Recheck the opened directory's
            # identity immediately before unlinking; if it changed, fail closed.
            before = os.fstat(directory_fd)
            # py38: Path.stat(follow_symlinks=) 是 3.10+，os.stat 在 3.8 上就支持该参数
            current = os.stat(target, follow_symlinks=False)  # noqa: PTH116 - Path.stat(follow_symlinks=) 需 3.10+
            if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino):
                raise ValueError(f"Refusing to delete replaced skills root {target}")
            skill_file.unlink()
        finally:
            os.close(directory_fd)

    def _validate_path_under_skills_dir(self, target: Path) -> None:
        """防御性: target 必须在 self._skills_dir 之下 (或等于)。

        依赖 ``_resolve_skills_dir`` 先写入 ``self._skills_dir`` 缓存。
        """
        if self._skills_dir is None:
            # caller 没有走 _resolve_skills_dir — 拒绝删除防 path traversal
            raise ValueError(f"Refusing to delete {target}: skills_dir not resolved")
        try:
            target.relative_to(self._skills_dir.resolve())
        except ValueError as e:
            raise ValueError(
                f"Refusing to delete {target}: outside skills_dir {self._skills_dir}"
            ) from e

    def _is_builtin(self, name: str) -> bool:
        """通过 introspect registry 内部判定 skill 是否 builtin。

        Strategy: 用 ``registry.get(name)`` 拿到 BaseSkill 实例,
        通过 ``isinstance(instance, SkillMdSkill)`` 判定。
        SkillMdSkill 实例来自 SKILL.md 加载,其他 BaseSkill 子类是 builtin。
        """
        try:
            instance = self._registry.get(name)
            if instance is None:
                # registry.exists 已 guard; 此处兜底,假设 builtin
                return True
            from .skill import SkillMdSkill  # noqa: PLC0415

            return not isinstance(instance, SkillMdSkill)
        except ImportError:
            # ``from .skill import SkillMdSkill`` 失败时 (循环导入 / refactor
            # 漏掉 symbol): 仍按 deny-by-default 假设 builtin, 保护用户数据。
            return True
