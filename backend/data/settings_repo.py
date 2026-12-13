"""Settings 仓储层

基于 preferences 表的 KV 存储。模块级 KEYS 白名单限定可写入的 key。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, FrozenSet, Optional

from backend.data.database import Database, get_database


class SettingsRepository:
    """preferences 表的 KV 仓储。"""

    KEYS: FrozenSet[str] = frozenset(
        {
            "app_settings",
            "theme_mode",
            "theme_preset",
            "font_ui",
            "font_code",
            "font_size_ui",
            "font_size_code",
            "current_session_id",
            # Task 2 (Gap B) — MemoryLifecycleManager auto_memory preference gate.
            # Surfaced via /api/v1/preferences/auto_memory (GET/PUT) backed by
            # memory_get_auto / memory_set_auto IPC commands. Default True;
            # when False, ChatService skips _extract_and_store_memory + compress.
            "auto_memory",
            # Important-2 (final review) — independent "记忆检索注入" gate.
            # Surfaced via /api/v1/preferences/memory_retrieval (GET/PUT) backed
            # by memory_get_retrieval / memory_set_retrieval IPC commands.
            # Default True; when False, ChatService skips memory.retrieve
            # (no memory injection into the LLM context). Independent of
            # auto_memory — toggling one must never flip the other.
            "memory_retrieval",
            # M1 工具安全加固: 权限模式 + 用户规则（见 backend/tools/permissions.py）
            "permission_mode",
            "permission_rules",
            # P2-5 渐进式授权开关（默认关闭）。读取口径见
            # backend/services/trust_escalation.py:load_trust_policy()；写入口径见
            # backend/api/permission_routes.py:POST /permissions/trust-policy。
            # 未登记时 get() 返回 None、set() 抛 ValueError，功能会整体失效。
            "trust_escalation_enabled",
            "trust_escalation_threshold",
            # M4 会话压缩：token 阈值（env SAGE_COMPACT_THRESHOLD 优先级更高，
            # 读取口径见 backend/chat/compaction_threshold.py:get_compact_threshold）
            "compact_threshold_tokens",
            # M6 生态扩展: 用户自定义工具钩子 (JSON 列表)
            "hooks",
            # M6 Phase 4: 已信任的工作区绝对路径 (JSON 字符串数组) ——
            # 未列入的工作区, 其 .sage/hooks.json 不加载 (fail-closed)
            # 见 backend/hooks/project_config.py
            "hooks_trusted_workspaces",
            # 内网 Web 访问: 网络模式 + host 白名单 (JSON)
            # 见 backend/tools/network_config.py
            "network_policy",
            # 网页访问 Round 1: 搜索引擎链 + 可选 API 引擎 key (JSON, key 值可为 enc: 包裹)
            # 见 backend/tools/search_config.py
            "search_config",
            # 网页访问 Round 1: 用户级代理 (JSON {"http": "", "https": ""}, 空 = 不启用)
            # 见 backend/tools/http_factory.py
            "web_proxy",
            # 网页访问 Round 1: 网页访问行为配置 (JSON {"render_persistent": bool})
            # 见 backend/tools/web_render.py
            "web_access_config",
            # 网页访问 Round 1: 站点 cookie 凭据档案 (JSON, cookie 经 SecretBox 加密)
            # 见 backend/tools/credential_vault.py
            "browser_credential_vault",
            # 外部日常浏览器扩展桥: 已配对设备注册表 (JSON, 只存 token 的 SHA-256)
            # 见 backend/services/browser_extension_bridge.py
            "browser_extension_devices",
            # 2026-11-20: 浏览器会话配置 (JSON)
            # - maxSessions: int (2-8, 默认 4), 并发浏览器实例上限
            # - lruEvict: bool (默认 false), 达到上限时自动 LRU 回收
            # 读取口径见 backend/tools/browser_cdp.py:get_max_sessions/get_lru_evict_enabled
            "browser_config",
            # bash 工具运行参数: 超时/输出截断/后台会话上限 (JSON)
            # 见 backend/tools/bash_config.py
            "bash_config",
            # G5 会话级模型覆盖: {session_id: model_id} (JSON)
            # 见 backend/orchestration/llm_factory.py
            "session_model_overrides",
            # F5 花费限额 (批次 C): 今日美元成本上限, 0/缺省 = 不限
            # 读取口径见 backend/api/legacy_routes.py producer F5 块
            "spend_limit_usd",
            # round5 批次 B-2: 发送前自动快照 ("1"/"0", 缺省 = 开；显式 "0" 才关)。
            # 读取口径见 legacy_routes._auto_checkpoint_if_enabled
            "auto_checkpoint",
            # round5 批次 D-1: 主模型重试耗尽后的降级模型 (model id, 缺省 = 不降级)。
            # 读取口径见 legacy_routes producer llm_config 构建
            "fallback_model",
            # P11: 记忆检索嵌入器模式 ("onnx"/"hash")。
            # 读取口径见 backend/memory/embedder_factory._preferred_mode_from_settings
            "embedding_mode",
            # 本地 OCR：引擎/语言/聊天兜底偏好（JSON blob）
            # 读取口径见 backend/services/ocr/config.load_ocr_config
            "ocr_config",
            # MinerU 文档解析服务配置（JSON blob，apiKey 字段静态加密）
            # 读取口径见 backend/services/document_parse/config.load_mineru_settings
            "mineru_service",
            # Context Isolation (Task 6): turn limit + topic detection keys
            # - context_turn_limit: int, applied by Task 7 turn-limit logic
            # - auto_topic_detection: "true"/"false", enables auto detection in Task 10
            # - topic_detection_threshold: float (0.0~1.0), detection sensitivity in Task 10
            "context_turn_limit",
            "auto_topic_detection",
            "topic_detection_threshold",
            # Arena automation: 账号池 Fernet 主密钥（SecretBox 包装后落库，
            # 见 backend/services/arena_accounts.py:get_or_create_master_key）
            "arena_master_key",
            # r94: Zotero 本地库 zotero.sqlite 绝对路径（设置页 ZoteroTab 配置，
            # 见 backend/api/zotero_routes.py —— 写入 POST /zotero/path, 读取
            # _get_configured_db_path, 环境变量 ZOTERO_DB_PATH 优先级兜底）
            "zotero_db_path",
            # 2026-10-27 feat/zotero-llm-visible: Zotero 索引同步状态
            # (JSON: {"last_sync_ts", "items", "wiki_pages", "errors"})
            # 读取/写入口径见 backend/zotero/ingest.py:SyncStateStore
            "zotero_sync_state",
            # 2026-10-27 feat/zotero-llm-visible: 进入 wiki 沉淀的 Zotero tag
            # (缺省 = "sage:wiki")。读取口径见 backend/zotero/wiki_export.py
            "zotero_wiki_tag",
            # 2026-10-30: Zotero wiki 沉淀的持久项目路径（手动/后台同步共用）
            "zotero_wiki_project_path",
            # T-3: 技能脚本执行开关（"1" 开启 / "0" 或缺省 = 关闭，fail-closed）。
            # 读取口径见 backend/skills/skill_md/script_policy.py
            "allow_skill_scripts",
            # T-4a: 自定义技能目录绝对路径（缺省 = ~/.sage/skills）。
            # 读取口径见 backend/skills/skill_md/importer.py:_resolve_skills_dir
            "skills_dir",
            # 2026-10-29 feat/workspace-optimization: 用户上次显式绑定的
            # 工作区目录（绝对路径）。持久化在服务端而非 localStorage，
            # 这样重装/换机后仍能恢复上次的工作目录。
            # 写入口径见 backend/services/default_workspace.py:remember_workspace
            "last_workspace_path",
            # 思考展示档位 ("detail" / "trace" / "result")。
            # 读取口径见 src/features/chat/displayMode/useDisplayMode.ts
            "chat_display_mode",
            # 浏览器路径配置（用户手动指定 Chrome/Edge 路径，空 = 自动发现）。
            # 读取口径见 backend/tools/browser_cdp.py:discover_browser_executable
            "browser_path",
            # 受控浏览器步骤缩略图开关（"1" 开 / "0" 关，缺省按开启）。
            # 读取口径见 backend/tools/browser_tool.py:_step_thumbnails_enabled
            "browser_step_thumbnails",
            # 受控浏览器默认可见（"1" 可见 / "0" 无头，缺省按可见）。
            # 读取口径见 backend/tools/browser_tool.py:_browser_default_visible
            "browser_use_default_visible",
            # 受控浏览器站点授权持久策略（JSON:
            # {"example.com": {"mode": "allow"|"block", "updated_at": <ms>}}）。
            # 读取/写入口径见 backend/services/browser_safety.py
            "browser_site_policies",
        }
    )

    def __init__(self, db: Optional[Database] = None):
        self.db = db or get_database()

    def _conn(self):
        return self.db.get_connection()

    def get(self, key: str) -> Optional[str]:
        if key not in self.KEYS:
            return None
        row = self._conn().execute("SELECT value FROM preferences WHERE key = ?", (key,)).fetchone()
        value = row["value"] if row else None
        # L15 SecretBox: app_settings 落库静态加密 — 读侧透明解密(字符串层咽喉点,
        # legacy/hex 与 preferences 路由全部覆盖)。解析/解密失败均 fail-open 原样返回。
        if key == "app_settings" and value is not None:
            from backend.services.secret_box import unwrap_settings_json

            value = unwrap_settings_json(value)
        # Round 3 K1: search_config 的 tavily_key/zhipu_key 字段级静态加密(同法)
        if key == "search_config" and value is not None:
            from backend.services.secret_box import unwrap_search_config_json

            value = unwrap_search_config_json(value)
        # 外部服务配置(mineru_service 等): 按 spec.secret_fields 字段级静态解密。
        if value is not None:
            from backend.services.external_services.registry import get_by_preference_key

            spec = get_by_preference_key(key)
            if spec is not None and spec.secret_fields:
                from backend.services.secret_box import unwrap_service_json

                value = unwrap_service_json(spec, value)
        return value

    def get_json(self, key: str) -> Optional[Any]:
        raw = self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return None

    def set(
        self,
        key: str,
        value: str,
        value_type: str = "string",
        category: str = "general",
    ) -> None:
        if key not in self.KEYS:
            raise ValueError(f"key {key!r} not in whitelist")
        # L15 SecretBox: 写侧透明加密(endpoints[*].apiKey → enc:<scheme>:v1:<payload>;
        # scheme=none 平台原样落库, 由 doctor secret_storage 告警)。
        if key == "app_settings" and value is not None:
            from backend.services.secret_box import wrap_settings_json

            value = wrap_settings_json(value)
        # Round 3 K1: search_config 的明文 key 字段写侧自动包裹(幂等, 已 enc: 跳过)
        if key == "search_config" and value is not None:
            from backend.services.secret_box import wrap_search_config_json

            value = wrap_search_config_json(value)
        # 外部服务配置: 按 spec.secret_fields 字段级静态加密(幂等, 已 enc: 跳过)。
        if value is not None:
            from backend.services.external_services.registry import get_by_preference_key

            spec = get_by_preference_key(key)
            if spec is not None and spec.secret_fields:
                from backend.services.secret_box import wrap_service_json

                value = wrap_service_json(spec, value)
        now = int(time.time() * 1000)
        conn = self._conn()
        existing = conn.execute("SELECT key FROM preferences WHERE key = ?", (key,)).fetchone()
        if existing:
            conn.execute(
                """UPDATE preferences
                   SET value = ?, value_type = ?, category = ?, updated_at = ?
                   WHERE key = ?""",
                (value, value_type, category, now, key),
            )
        else:
            conn.execute(
                """INSERT INTO preferences
                   (key, value, value_type, category, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (key, value, value_type, category, now, now),
            )
        conn.commit()

    def set_json(self, key: str, value: Any, category: str = "general") -> None:
        self.set(key, json.dumps(value, ensure_ascii=False), value_type="json", category=category)

    def delete(self, key: str) -> None:
        if key not in self.KEYS:
            return
        conn = self._conn()
        conn.execute("DELETE FROM preferences WHERE key = ?", (key,))
        conn.commit()

    def list_by_category(self, category: str) -> Dict[str, str]:
        rows = (
            self._conn()
            .execute("SELECT key, value FROM preferences WHERE category = ?", (category,))
            .fetchall()
        )
        return {row["key"]: row["value"] for row in rows}
