"""evolution_registry: 进化任务注册表。

把「任务名 → 任务类 + 默认 cron + 构造参数」的映射从
``evolution.py`` 中抽出，使注册机制本身与具体任务类解耦：

- 新增进化策略只需 ``registry.register(...)``，不必改动调度装配代码
- ``_evolution_register.py`` 从注册表读取默认 schedule，
  不再硬编码一份平行列表

本模块不导入 ``evolution.py``（避免循环依赖），
任务类由 ``evolution.get_registry()`` 在装配时注入。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from backend.data.database import get_database

if TYPE_CHECKING:  # pragma: no cover — 仅用于类型检查，避免运行时循环导入
    from backend.scheduler.evolution import BaseEvolutionTask


@dataclass(frozen=True)
class _TaskEntry:
    """注册表条目：task_class + 默认 schedule + 构造参数标记。"""

    task_class: type
    schedule: tuple  # (minute, hour, dow)
    needs_memory_manager: bool = False
    takes_hooks: bool = True


class EvolutionTaskRegistry:
    """进化任务注册表 — 替代 create_evolution_tasks 中的硬编码 if/else。

    每个任务注册时提供 task_class、默认 cron schedule、构造参数标记。
    ``create_all()`` 统一实例化所有已注册且启用的任务。
    ``get_schedule()`` 供 ``_evolution_register.py`` 读取默认 cron。

    设计要点（对标 deepseek-harness task registry）：
    - 单例模式：``evolution.get_registry()`` 返回进程级全局实例
    - 惰性注册：默认任务在首次调用 ``get_registry()`` 时登记
    - YAML override 仍由 ``_evolution_register.py`` 处理，注册表仅提供默认值
    - ``needs_memory_manager`` 标记共享 MemoryManager 依赖，避免重复构造
    """

    def __init__(self) -> None:
        self._entries: Dict[str, _TaskEntry] = {}

    def register(
        self,
        name: str,
        task_class: type,
        schedule: tuple,
        *,
        needs_memory_manager: bool = False,
        takes_hooks: bool = True,
    ) -> None:
        """注册一个进化任务。"""
        self._entries[name] = _TaskEntry(
            task_class=task_class,
            schedule=schedule,
            needs_memory_manager=needs_memory_manager,
            takes_hooks=takes_hooks,
        )

    def create_all(
        self, config: Optional[dict] = None, hooks: Any = None
    ) -> Dict[str, BaseEvolutionTask]:
        """实例化所有已注册且启用的任务。"""
        db = get_database()
        config = config or {}

        # 共享 MemoryManager（按需构造一次，供 memory_consolidation/reflection 使用）
        mm = None
        if any(e.needs_memory_manager for e in self._entries.values()):
            try:
                from backend.memory.registry import get_memory_manager

                mm = get_memory_manager()
            except Exception:
                pass

        tasks: Dict[str, BaseEvolutionTask] = {}
        for name, entry in self._entries.items():
            task_config = config.get(name, {})
            if not task_config.get("enabled", True):
                continue
            kwargs: Dict[str, Any] = {"db": db, "config": task_config}
            if entry.needs_memory_manager:
                kwargs["memory_manager"] = mm
            if entry.takes_hooks:
                kwargs["hooks"] = hooks
            tasks[name] = entry.task_class(**kwargs)
        return tasks

    def get_schedule(self, name: str) -> Optional[tuple]:
        """返回任务的默认 cron schedule (minute, hour, dow)。"""
        entry = self._entries.get(name)
        return entry.schedule if entry else None

    def list_names(self) -> List[str]:
        """返回所有已注册任务名称。"""
        return list(self._entries.keys())
