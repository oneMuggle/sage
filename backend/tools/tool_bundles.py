# ruff: noqa: UP006, UP007, UP035
"""内置工具的 bundle 声明（R80）。

本文件是 ``register_all_tools`` 的**声明式镜像**：原先那 94 条平铺的
``registry.register(...)`` 按域切成具名 bundle，**顺序与旧实现逐项对齐** ——
``BUNDLES`` 的排列顺序就是最终注册顺序，任何换位都会让
``test_tool_bundles_parity.py`` 的快照比对失败。

为什么声明放在 ``backend/tools/`` 而不是内核里：内核
（``backend/application/kernel/tool_install.py``）只提供"顺序 / 门控 / 失败
策略 / 报告"这套机制，不认识任何具体工具。清单属于 tools 层的知识，
两边的依赖方向因此保持单向。

import 全部走 ``.子模块``（而不是 ``from backend.tools import ...``）：
后者在包 ``__init__`` 尚未执行完时是循环，前者不会。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from backend.application.kernel.harness_config import HarnessConfig, select_bundles
from backend.application.kernel.tool_install import (
    InstallReport,
    ToolBundle,
    ToolInstallContext,
    install_bundles,
)

from .ask_user_tool import AskUserQuestionTool
from .asr_tool import SpeechToTextTool
from .bash_tool import BashOutputTool, BashTool, KillShellTool
from .browser_tool import (
    BrowserCloseTool,
    BrowserCookiesTool,
    BrowserDownloadsTool,
    BrowserInteractTool,
    BrowserLaunchTool,
    BrowserListAccountsTool,
    BrowserLoginTool,
    BrowserNavigateTool,
    BrowserScreenshotTool,
    BrowserSnapshotTool,
    BrowserSwitchAccountTool,
    BrowserTabsTool,
)
from .checkpoint_tool import CheckpointCreateTool, CheckpointListTool, CheckpointRestoreTool
from .codebase_search_tool import CodebaseSearchTool
from .commit_message_tool import GitCommitMessageTool
from .config_tool import DiagnoseSageConfigTool, ReadSageConfigTool, UpdateSageConfigTool
from .design_embed_chart_tool import DesignEmbedChartTool
from .design_export_tool import DesignExportTool
from .design_generate_tool import DesignGenerateTool
from .design_iterate_tool import DesignIterateTool
from .design_list_systems_tool import DesignListSystemsTool
from .design_list_templates_tool import DesignListTemplatesTool
from .download_status_tool import DownloadCancelTool, DownloadStatusTool
from .download_tool import HttpDownloadTool
from .edit_tool import EditTool
from .execute_code_tool import ExecuteCodeTool
from .file_summary_tool import FileSummaryTool
from .file_tool import ListDirTool, ReadFileTool, WriteFileTool
from .git_tool import (
    GitBranchTool,
    GitCheckoutTool,
    GitCommitTool,
    GitDiffTool,
    GitLogTool,
    GitStashTool,
    GitStatusTool,
)
from .image_gen_tool import ImageGenerationTool
from .literature_pipeline_tool import LiteraturePipelineTool
from .lsp_tool import LspTool
from .memory_tool import (
    MemoryExpandTool,
    MemoryReflectTool,
    MemorySaveTool,
    MemorySearchTool,
)
from .ocr_image_tool import OcrImageTool
from .off_peak import EnqueueOffPeakTool
from .office_analyze_tool import OfficeAnalyzeTool
from .office_archive_tool import OfficeArchiveTool
from .office_bibtex_tool import OfficeBibTexTool
from .office_convert_tool import OfficeConvertWordTool
from .office_create_tool import OfficeCreateTool
from .office_delete_tool import OfficeDeleteTool
from .office_journal_tool import (
    OfficeJournalFillFromContentTool,
    OfficeJournalGenerateArticleTool,
    OfficeJournalParseTemplateTool,
    OfficeJournalValidateTool,
)
from .office_latex_audit_tool import OfficeAuditLatexTool
from .office_latex_build_tool import OfficeCompileLatexTool, OfficeLatexdiffTool
from .office_latex_compliance_tool import OfficeCheckLatexComplianceTool
from .office_latex_pdf_tool import OfficeAuditLatexPdfTool
from .office_latex_project_tool import OfficeExtractLatexProjectTool
from .office_latex_template_tool import (
    OfficeAnalyzeLatexTemplateTool,
    OfficeFillLatexTemplateTool,
)
from .office_latex_tool import OfficeReadLatexTool
from .office_lint_tool import OfficeLintWordTool
from .office_ooxml_tool import OfficeOoxmlTool
from .office_pdf_tool import (
    OfficeFillPdfFormTool,
    OfficeGeneratePdfTool,
    OfficeReadPdfFormTool,
    OfficeReadPdfTool,
)
from .office_ppt_template_tool import (
    OfficeAnalyzePptTemplateTool,
    OfficeFillPptTemplateTool,
)
from .office_repair_tool import OfficeRepairWordTool
from .office_restore_tool import OfficeRestoreTool
from .office_template_tool import (
    OfficeAnalyzeWordTemplateTool,
    OfficeFillWordTemplateTool,
    OfficeRefillWordTemplateTool,
)
from .office_toc_refresh_tool import OfficeRefreshTocTool
from .office_tool import OfficeListTool, OfficeReadTool
from .office_update_tool import OfficeUpdateTool
from .office_word_intelligence_tools import (
    OfficeApplyWordStyleTool,
    OfficeAuditWordTool,
    OfficeBatchAuditTool,
    OfficeExtractRulesTool,
    OfficeFixWordTool,
    OfficeRenderAuditTool,
    OfficeReviseWordTool,
    OfficeStyleFromRulepackTool,
)
from .patch_tool import ApplyPatchTool
from .project_diagnose import ProjectDiagnoseTool
from .repl_tool import ReplTool
from .research_pipeline_tool import ResearchPipelineTool
from .runtime_exec import RuntimeExecTool
from .runtime_probe import RuntimeProbeTool
from .sage_doctor_tool import SageDoctorTool
from .sage_usage_tool import SageUsageTool
from .schedule_tool import (
    CancelScheduledTaskTool,
    ListScheduledTasksTool,
    ScheduleTaskTool,
)
from .search_tools import GlobSearchTool, GrepSearchTool
from .self_status_tool import SageSelfStatusTool
from .session_read_tool import SessionReadTool
from .session_search_tool import SessionSearchTool
from .skill_save_tool import SkillSaveTool
from .skill_tool import SkillTool
from .structured_output_tool import StructuredOutputTool
from .symbol_search_tool import SymbolSearchTool
from .todo_tool import TodoWriteTool
from .tts_tool import TextToSpeechTool
from .wait_background_tool import WaitBackgroundTool
from .wake_on_background_tool import WakeOnBackgroundTool
from .wake_tool import WakeSessionAtTool
from .web_tool import WebFetchTool, WebSearchTool

logger = logging.getLogger(__name__)

# ===== 安装函数：每个函数体内部的顺序即该 bundle 的注册顺序 =====


def _install_shell(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    ctx.registry.register(BashTool(policy=policy))
    # 后台 shell 生命周期：bash(run_in_background=true) 起的进程由这两个工具
    # 轮询与终止。bash_output 归 READ（只读已捕获输出），kill_shell 归 WRITE。
    ctx.registry.register(BashOutputTool(policy=policy))
    ctx.registry.register(KillShellTool(policy=policy))
    # 2026-11-06 Phase 1: 后台任务一等公民 —— 完成唤醒 + 短窗口等待
    ctx.registry.register(WakeOnBackgroundTool(policy=policy))
    ctx.registry.register(WaitBackgroundTool(policy=policy))


def _install_file(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    ctx.registry.register(ReadFileTool(policy=policy))
    ctx.registry.register(WriteFileTool(policy=policy))
    ctx.registry.register(ListDirTool(policy=policy))


def _install_web_search(ctx: ToolInstallContext) -> None:
    ctx.registry.register(WebSearchTool(policy=ctx.policy))


def _install_web_fetch(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    network_policy = ctx.network_policy
    ctx.registry.register(WebFetchTool(policy=policy, network_policy=network_policy))
    ctx.registry.register(HttpDownloadTool(policy=policy, network_policy=network_policy))
    # DL2 (Round 21): 后台下载任务查询/取消（与 http_download 同权限面）
    ctx.registry.register(DownloadStatusTool())
    ctx.registry.register(DownloadCancelTool())


def _install_memory(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    ctx.registry.register(MemorySearchTool(policy=policy))
    # M4：记忆原文展开（记忆 ID → 全文 + 来源消息原文）+ 深层分层查询
    # （观察/页面 → 原始事实，带引用 ID），均为只读
    ctx.registry.register(MemoryExpandTool(policy=policy))
    ctx.registry.register(MemoryReflectTool(policy=policy))
    # Round 2 (session_search): 跨会话对话原文检索（READ 级）
    ctx.registry.register(SessionSearchTool(policy=policy))
    # v2 上下文管理 (2026-12): 分页读取指定会话消息，与 session_search 互补
    ctx.registry.register(SessionReadTool(policy=policy))


def _install_code_exec(ctx: ToolInstallContext) -> None:
    # Round 8 (execute_code): 零上下文 RPC 工具调用（EXEC 级，与 bash 同权限面）
    ctx.registry.register(ExecuteCodeTool(registry=ctx.registry, policy=ctx.policy))


def _install_memory_write(ctx: ToolInstallContext) -> None:
    ctx.registry.register(MemorySaveTool(policy=ctx.policy))


def _install_office_core(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    ctx.registry.register(OfficeListTool(policy=policy))
    ctx.registry.register(OfficeReadTool(policy=policy))
    # T5: office_create —— 任意路径生成 Office 文档，写工作区外由 M1 权限执行器
    # 的 path_boundary_validator 升级为审批（agent._office_boundary_resolver）。
    ctx.registry.register(OfficeCreateTool(policy=policy))
    # Office CRUD 补全：office_update（原地编辑）/ office_delete（删除），
    # doc_id 模式走工作区绑定，file_path 模式越界同样由 path_boundary_validator
    # 升级为审批（permissions.make_office_path_boundary 覆盖三个工具）。
    ctx.registry.register(OfficeUpdateTool(policy=policy))
    ctx.registry.register(OfficeDeleteTool(policy=policy))
    # PR-2: office_restore —— 把 archived_at 抹掉的「还原」工具。
    ctx.registry.register(OfficeRestoreTool(policy=policy))
    # PR-3: office_archive —— 与 office_restore 成对，撤销最近一次归档。
    ctx.registry.register(OfficeArchiveTool(policy=policy))


def _install_office_pdf(ctx: ToolInstallContext) -> None:
    # Office Parity Batch-1: PDF 三类能力（读文本 / 生成 / 表单读写）。
    policy = ctx.policy
    ctx.registry.register(OfficeReadPdfTool(policy=policy))
    ctx.registry.register(OfficeGeneratePdfTool(policy=policy))
    ctx.registry.register(OfficeReadPdfFormTool(policy=policy))
    ctx.registry.register(OfficeFillPdfFormTool(policy=policy))


def _install_office_template(ctx: ToolInstallContext) -> None:
    # Word / PPT 模板两件套：analyze 枚举版式（READ，无绑定隐藏）；
    # fill 以模板副本另存新文件（WRITE_LOCAL，file_path 模式始终可见）。
    policy = ctx.policy
    ctx.registry.register(OfficeAnalyzeWordTemplateTool(policy=policy))
    ctx.registry.register(OfficeFillWordTemplateTool(policy=policy))
    ctx.registry.register(OfficeRefillWordTemplateTool(policy=policy))
    ctx.registry.register(OfficeConvertWordTool(policy=policy))
    ctx.registry.register(OfficeAnalyzePptTemplateTool(policy=policy))
    ctx.registry.register(OfficeFillPptTemplateTool(policy=policy))


def _install_office_analysis(ctx: ToolInstallContext) -> None:
    # Office Parity Batch-2: office_analyze —— pandas 本地数据分析。
    ctx.registry.register(OfficeAnalyzeTool(policy=ctx.policy))


def _install_office_journal(ctx: ToolInstallContext) -> None:
    # 2026-09-10 journal template subsystem: 期刊模板 4 件套。
    policy = ctx.policy
    ctx.registry.register(OfficeJournalParseTemplateTool(policy=policy))
    ctx.registry.register(OfficeJournalFillFromContentTool(policy=policy))
    ctx.registry.register(OfficeJournalGenerateArticleTool(policy=policy))
    ctx.registry.register(OfficeJournalValidateTool(policy=policy))


def _install_office_quality(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    # Round 9 引用体系 / Round 10 格式 Linter / Round 12 自动修复 / Round 39 目录页码
    ctx.registry.register(OfficeBibTexTool(policy=policy))
    ctx.registry.register(OfficeLintWordTool(policy=policy))
    # 2026-11-01 M6: rule-pack audit / fix / extract / revise tools.
    ctx.registry.register(OfficeAuditWordTool(policy=policy))
    ctx.registry.register(OfficeFixWordTool(policy=policy))
    ctx.registry.register(OfficeExtractRulesTool(policy=policy))
    ctx.registry.register(OfficeReviseWordTool(policy=policy))
    ctx.registry.register(OfficeBatchAuditTool(policy=policy))
    ctx.registry.register(OfficeRenderAuditTool(policy=policy))
    # 2026-11-23 M2: 规则包 → 样式画像（READ）/ 已有文档套用样式（WRITE_LOCAL）。
    ctx.registry.register(OfficeStyleFromRulepackTool(policy=policy))
    ctx.registry.register(OfficeApplyWordStyleTool(policy=policy))
    ctx.registry.register(OfficeReadLatexTool(policy=policy))
    ctx.registry.register(OfficeAnalyzeLatexTemplateTool(policy=policy))
    ctx.registry.register(OfficeFillLatexTemplateTool(policy=policy))
    ctx.registry.register(OfficeAuditLatexTool(policy=policy))
    ctx.registry.register(OfficeAuditLatexPdfTool(policy=policy))
    ctx.registry.register(OfficeCheckLatexComplianceTool(policy=policy))
    ctx.registry.register(OfficeCompileLatexTool(policy=policy))
    ctx.registry.register(OfficeLatexdiffTool(policy=policy))
    ctx.registry.register(OfficeExtractLatexProjectTool(policy=policy))
    ctx.registry.register(OfficeRepairWordTool(policy=policy))
    ctx.registry.register(OfficeOoxmlTool(policy=policy))
    ctx.registry.register(OfficeRefreshTocTool(policy=policy))


def _install_edit_search(ctx: ToolInstallContext) -> None:
    # M2 agent 工具面扩展（移植 claw-code: edit/glob/grep）
    policy = ctx.policy
    ctx.registry.register(EditTool(policy=policy))
    ctx.registry.register(GlobSearchTool(policy=policy))
    ctx.registry.register(GrepSearchTool(policy=policy))


def _install_agent_surface(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    # F2 (round5 批次 E): 工作区语义检索
    ctx.registry.register(CodebaseSearchTool(policy=policy))
    ctx.registry.register(TodoWriteTool(policy=policy))
    ctx.registry.register(StructuredOutputTool(policy=policy))
    ctx.registry.register(ReplTool(policy=policy))


def _install_runtime(ctx: ToolInstallContext) -> None:
    # 本地开发环境助手：Python 解释器/Node.js 适配器由 register_default_adapters()
    # 在进程启动期注入 —— 必须在 RuntimeProbeTool 之前调用。
    from .adapters import register_default_adapters

    register_default_adapters()
    policy = ctx.policy
    ctx.registry.register(RuntimeProbeTool(policy=policy))
    ctx.registry.register(ProjectDiagnoseTool(policy=policy))
    ctx.registry.register(RuntimeExecTool(policy=policy))


def _install_skill(ctx: ToolInstallContext) -> None:
    # M2 part B: in-loop 技能调用（EXECUTE，M1 审批闸口按模式矩阵拦截）
    ctx.registry.register(SkillTool(policy=ctx.policy))
    # skill_read_resource：读取技能内白名单资源（READ，渐进披露）
    from .skill_resource_tool import SkillReadResourceTool

    ctx.registry.register(SkillReadResourceTool(policy=ctx.policy))


def _install_profile(ctx: ToolInstallContext) -> None:
    """站点知识沉淀工具（WRITE_LOCAL，只写用户目录下的 sidecar）。"""
    from .profile_note_tool import ProfileRecordNoteTool

    ctx.registry.register(ProfileRecordNoteTool(policy=ctx.policy))


def _install_profile_backends(ctx: ToolInstallContext) -> None:
    """文献库枚举工具（WRITE_LOCAL，只写用户目录下的 backends sidecar）。"""
    from .profile_backend_tool import ProfileDiscoverBackendsTool

    ctx.registry.register(ProfileDiscoverBackendsTool(policy=ctx.policy))


def _install_ask_user(ctx: ToolInstallContext) -> None:
    # M2 part B: AskUserQuestion（READ，run_loop 分发前特判 + 提问闸口）
    ctx.registry.register(AskUserQuestionTool(policy=ctx.policy))


def _install_subagent(ctx: ToolInstallContext) -> None:
    # M5: in-loop sub-agent tool。延迟 import 是必需的：``agent_tool`` 反向
    # 依赖 ``backend.core.legacy.agent`` → ``backend.tools``，模块级 import
    # 会在包尚未完成绑定时触发 ImportError（issue #484，Python 3.11）。
    from .agent_tool import AgentTool
    from .report_tool import ReportTool

    ctx.registry.register(AgentTool(policy=ctx.policy))
    ctx.registry.register(ReportTool(policy=ctx.policy))


def _install_file_summary(ctx: ToolInstallContext) -> None:
    # 2026-08-01: 代码探索工具 - 文件结构摘要
    ctx.registry.register(FileSummaryTool(policy=ctx.policy))


def _install_git(ctx: ToolInstallContext) -> None:
    # 2026-09-06 对标增强 Phase-1: 一等 git 工具组（读三件免审，commit 走审批）
    policy = ctx.policy
    ctx.registry.register(GitBranchTool(policy=policy))
    ctx.registry.register(GitCheckoutTool(policy=policy))
    ctx.registry.register(GitStashTool(policy=policy))
    ctx.registry.register(GitStatusTool(policy=policy))
    ctx.registry.register(GitDiffTool(policy=policy))
    ctx.registry.register(GitLogTool(policy=policy))
    # G9: commit message 素材工具（READ）
    ctx.registry.register(GitCommitMessageTool(policy=policy))
    ctx.registry.register(GitCommitTool(policy=policy))


def _install_checkpoint(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    ctx.registry.register(CheckpointCreateTool(policy=policy))
    ctx.registry.register(CheckpointListTool(policy=policy))
    ctx.registry.register(CheckpointRestoreTool(policy=policy))
    # 2026-09-06 对标增强 Phase-2: apply_patch —— 多文件原子精确编辑
    ctx.registry.register(ApplyPatchTool(policy=policy))


def _install_symbol_search(ctx: ToolInstallContext) -> None:
    # G4: symbol_search —— 代码库 Python 符号索引（ast 提取定义处，READ）
    ctx.registry.register(SymbolSearchTool(policy=ctx.policy))
    # P5-T1: lsp —— 语言服务器只读语义导航（定义/引用/实现/hover，READ）
    ctx.registry.register(LspTool(policy=ctx.policy))


def _install_browser(ctx: ToolInstallContext) -> None:
    # G7: 浏览器自动化 —— CDP 驱动本机 Chrome/Edge
    policy = ctx.policy
    ctx.registry.register(BrowserLaunchTool(policy=policy))
    ctx.registry.register(BrowserNavigateTool(policy=policy))
    ctx.registry.register(BrowserSnapshotTool(policy=policy))
    ctx.registry.register(BrowserInteractTool(policy=policy))
    ctx.registry.register(BrowserScreenshotTool(policy=policy))
    # cookie 桥：导出/管理站点 cookie 凭据档案（WRITE_LOCAL，加密落库）
    ctx.registry.register(BrowserCookiesTool(policy=policy))
    # Round 5 SN3：浏览器内下载跟踪（READ，读事件通道状态表）
    ctx.registry.register(BrowserDownloadsTool(policy=policy))
    ctx.registry.register(BrowserCloseTool(policy=policy))
    # 一键登录：打开可见浏览器 → 用户登录 → 自动保存 cookie（EXTERNAL，blocking）
    ctx.registry.register(BrowserLoginTool(policy=policy))
    # 多账号：列出账号（READ）+ 账号切换 cookie/localStorage 热切换（WRITE_LOCAL）
    ctx.registry.register(BrowserListAccountsTool(policy=policy))
    ctx.registry.register(BrowserSwitchAccountTool(policy=policy))
    # 标签页管理：list / create / switch / close（WRITE_LOCAL，blocking）
    ctx.registry.register(BrowserTabsTool(policy=policy))


def _install_skill_save(ctx: ToolInstallContext) -> None:
    # Academic search skill: 显式触发技能沉淀（WRITE_LOCAL 写本地 SQLite）
    ctx.registry.register(SkillSaveTool(policy=ctx.policy))


def _install_multimodal(ctx: ToolInstallContext) -> None:
    policy = ctx.policy
    ctx.registry.register(TextToSpeechTool(policy=policy))
    ctx.registry.register(SpeechToTextTool(policy=policy))
    ctx.registry.register(ImageGenerationTool(policy=policy))
    # 本地 OCR（READ，本地推理；无引擎时 execute 返回可读失败）
    ctx.registry.register(OcrImageTool(policy=policy))


def _install_document_parse(ctx: ToolInstallContext) -> None:
    from backend.tools.parse_document_tool import ParseDocumentTool

    ctx.registry.register(ParseDocumentTool(policy=ctx.policy))


def _install_sage_config(ctx: ToolInstallContext) -> None:
    # read_sage_config 为 READ，update_sage_config 为 WRITE_LOCAL，
    # diagnose_sage_config 为 READ（P119 Config Advisor Phase 2.2）。
    policy = ctx.policy
    ctx.registry.register(ReadSageConfigTool(policy=policy))
    ctx.registry.register(UpdateSageConfigTool(policy=policy))
    ctx.registry.register(DiagnoseSageConfigTool(policy=policy))


def _install_self_status(ctx: ToolInstallContext) -> None:
    # 自透明三件套（M1）：全部 READ —— 只读运行时状态，不进 SELF_MODIFY_TOOLS。
    policy = ctx.policy
    ctx.registry.register(SageSelfStatusTool(policy=policy))
    ctx.registry.register(SageDoctorTool(policy=policy))
    ctx.registry.register(SageUsageTool(policy=policy))


def _install_schedule(ctx: ToolInstallContext) -> None:
    # 定时任务派发工具：list 为 READ；schedule / cancel 为 WRITE_LOCAL。
    policy = ctx.policy
    getter = ctx.scheduler_service_getter
    ctx.registry.register(ScheduleTaskTool(policy=policy, service_getter=getter))
    ctx.registry.register(ListScheduledTasksTool(policy=policy, service_getter=getter))
    ctx.registry.register(CancelScheduledTaskTool(policy=policy, service_getter=getter))
    # 2026-11-05: 会话唤醒（A4 Suspend-Resume 的 LLM 面）—— 注册 TIMER wake，
    # 到点由 WakeScheduler 恢复会话。复用 WakeStore 单例，无额外装配依赖。
    ctx.registry.register(WakeSessionAtTool(policy=policy))


def _install_mcp(ctx: ToolInstallContext) -> None:
    # 外部 MCP 服务器（如 draw.io）注册。``critical=False`` 于声明处指定：
    # 注册失败只告警，不拖垮启动 —— 与旧实现的 try/except 等价。
    from backend.mcp import register_mcp_tools

    register_mcp_tools(ctx.registry)


def _install_plugins(ctx: ToolInstallContext) -> None:
    # R90: 只同步用户已显式 start 的进程外插件 tool；这里绝不启动进程。
    # ``critical=False`` 于声明处指定：动态桥接失败不拖垮内置工具装配。
    from backend.plugins.tool_bridge import register_plugin_tools

    register_plugin_tools(ctx.registry)


def _install_todo(ctx: ToolInstallContext) -> None:
    # Todo 持久化管理工具（Task 5-13）：依赖 TodoService（service-getter 延迟解析）。
    from .todo_mgmt_tool import (
        AddTodoTool,
        CompleteTodoTool,
        DeleteTodoTool,
        ListTodosTool,
        UpdateTodoTool,
    )

    policy = ctx.policy
    getter = ctx.todo_service_getter
    ctx.registry.register(AddTodoTool(todo_service_getter=getter, policy=policy))
    ctx.registry.register(ListTodosTool(todo_service_getter=getter, policy=policy))
    ctx.registry.register(CompleteTodoTool(todo_service_getter=getter, policy=policy))
    ctx.registry.register(UpdateTodoTool(todo_service_getter=getter, policy=policy))
    ctx.registry.register(DeleteTodoTool(todo_service_getter=getter, policy=policy))


def _install_worklog(ctx: ToolInstallContext) -> None:
    # 工作日志工具（P2）：记录「当天做了什么」，供日报/周报聚合。
    # 与 todo bundle 同款：service-getter 延迟解析，未就绪时返回
    # 「未初始化」ToolResult 而非 AttributeError。
    from .worklog_mgmt_tool import AddWorklogTool, ListWorklogsTool

    policy = ctx.policy
    getter = ctx.worklog_service_getter
    ctx.registry.register(AddWorklogTool(worklog_service_getter=getter, policy=policy))
    ctx.registry.register(ListWorklogsTool(worklog_service_getter=getter, policy=policy))


def _install_design(ctx: ToolInstallContext) -> None:
    # Design Studio tools (Task 13): HTML/CSS 原型与演示文稿生成。
    policy = ctx.policy
    ctx.registry.register(DesignListSystemsTool(policy=policy))
    ctx.registry.register(DesignListTemplatesTool(policy=policy))
    ctx.registry.register(DesignGenerateTool(policy=policy))
    ctx.registry.register(DesignIterateTool(policy=policy))
    ctx.registry.register(DesignExportTool(policy=policy))
    ctx.registry.register(DesignEmbedChartTool(policy=policy))


def _install_literature(ctx: ToolInstallContext) -> None:
    # 文献调研流水线内核一等工具（T9）：整面为 WRITE_LOCAL（create/record 落盘）。
    ctx.registry.register(LiteraturePipelineTool(policy=ctx.policy))


def _install_research_pipeline(ctx: ToolInstallContext) -> None:
    # 科研流水线一等工具：对话内查询/推进 9 阶段状态机（与 REST 工作区同库）。
    ctx.registry.register(ResearchPipelineTool(policy=ctx.policy))


def _install_off_peak(ctx: ToolInstallContext) -> None:
    # TEC v2 G3: 闲时任务 LLM 入队工具（WRITE_LOCAL，审批）。
    # 复用 OffPeakService 全局单例，service_getter 延迟解析避免启动期依赖。
    from backend.services.off_peak_service import get_off_peak_service

    ctx.registry.register(
        EnqueueOffPeakTool(policy=ctx.policy, service_getter=get_off_peak_service)
    )


def _install_goal(ctx: ToolInstallContext) -> None:
    # v56 goal-lifecycle P0: 目标立项提案工具 goal_draft（WRITE_LOCAL）——
    # 只落 goal_proposals 提案，用户点「确认立项」才创建 Goal。
    from .goal_tool import GoalDraftTool

    ctx.registry.register(GoalDraftTool(policy=ctx.policy))


def _install_soft_copyright(ctx: ToolInstallContext) -> None:
    # 2027-01-01 feat/soft-copyright-materials: 软著材料自动生成两件套 ——
    # scan（READ，扫描统计+事实底座）/ generate（WRITE_LOCAL，落
    # <workspace>/soft_copyright/ 的源代码 + 用户说明书 docx）。
    from .soft_copyright_tool import (
        SoftwareCopyrightGenerateTool,
        SoftwareCopyrightScanTool,
    )

    ctx.registry.register(SoftwareCopyrightScanTool(policy=ctx.policy))
    ctx.registry.register(SoftwareCopyrightGenerateTool(policy=ctx.policy))


#: 内置工具的完整清单。**顺序即注册顺序**，与 R80 之前的平铺实现逐项对齐。
BUNDLES: Tuple[ToolBundle, ...] = (
    ToolBundle("shell", _install_shell),
    ToolBundle("file", _install_file),
    ToolBundle("web_search", _install_web_search, requires=("network.search",)),
    ToolBundle("web_fetch", _install_web_fetch, requires=("network.fetch",)),
    ToolBundle("memory", _install_memory),
    ToolBundle("code_exec", _install_code_exec),
    ToolBundle("memory_write", _install_memory_write),
    ToolBundle("office_core", _install_office_core),
    ToolBundle("office_pdf", _install_office_pdf),
    ToolBundle("office_template", _install_office_template),
    ToolBundle("office_analysis", _install_office_analysis),
    ToolBundle("office_journal", _install_office_journal),
    ToolBundle("office_quality", _install_office_quality),
    ToolBundle("edit_search", _install_edit_search),
    ToolBundle("agent_surface", _install_agent_surface),
    ToolBundle("runtime", _install_runtime),
    ToolBundle("skill", _install_skill),
    ToolBundle("ask_user", _install_ask_user),
    ToolBundle("subagent", _install_subagent),
    ToolBundle("file_summary", _install_file_summary),
    ToolBundle("git", _install_git),
    ToolBundle("checkpoint", _install_checkpoint),
    ToolBundle("symbol_search", _install_symbol_search),
    ToolBundle("browser", _install_browser),
    ToolBundle("skill_save", _install_skill_save),
    ToolBundle("multimodal", _install_multimodal),
    ToolBundle("document_parse", _install_document_parse),
    ToolBundle("sage_config", _install_sage_config),
    ToolBundle("schedule", _install_schedule),
    ToolBundle("mcp", _install_mcp, critical=False),
    ToolBundle("plugins", _install_plugins, critical=False),
    ToolBundle("todo", _install_todo),
    ToolBundle("worklog", _install_worklog),
    ToolBundle("design", _install_design),
    ToolBundle("self_status", _install_self_status),
    ToolBundle("profile", _install_profile),
    ToolBundle("profile_backends", _install_profile_backends),
    ToolBundle("literature", _install_literature),
    ToolBundle("research_pipeline", _install_research_pipeline),
    ToolBundle("off_peak", _install_off_peak),
    ToolBundle("goal", _install_goal),
    ToolBundle("soft_copyright", _install_soft_copyright),
)


def bundle_names() -> Tuple[str, ...]:
    """内置 bundle 名清单（顺序与 :data:`BUNDLES` 一致）。"""
    return tuple(bundle.name for bundle in BUNDLES)


def select_bundle_objects(
    config: Optional[HarnessConfig],
) -> Tuple[ToolBundle, ...]:
    """按 R81 harness 选择结果筛出 bundle 对象，并保持声明顺序。"""
    if config is None:
        return BUNDLES
    selected = set(select_bundles(bundle_names(), config))
    return tuple(bundle for bundle in BUNDLES if bundle.name in selected)


def build_context(
    registry: Any,
    policy: Any,
    network_policy: Any,
    scheduler_service_getter: Any = None,
    todo_service_getter: Any = None,
    worklog_service_getter: Any = None,
) -> ToolInstallContext:
    """按 ``register_all_tools`` 的入参构造安装上下文（含能力表）。"""
    capabilities: Dict[str, bool] = {
        "network.search": bool(network_policy.search_enabled()),
        "network.fetch": bool(network_policy.fetch_enabled()),
    }
    return ToolInstallContext(
        registry=registry,
        policy=policy,
        network_policy=network_policy,
        scheduler_service_getter=scheduler_service_getter,
        todo_service_getter=todo_service_getter,
        worklog_service_getter=worklog_service_getter,
        capabilities=capabilities,
    )


#: 结构化文件/搜索工具可用时追加到 bash 描述的引导（会话 0129a189 P1-1）。
#: 对标 hermes `tools/schemas.py::_rewrite_terminal`：仅当对应工具真实存在时
#: 追加、放描述末尾（live A/B 证明放别处几乎无效）——模型 39/41 次 bash 而
#: read_file/grep_search 0 次使用的实测问题。文案按实际可用工具动态生成
#: （review M3：不宣传注册表里不存在的工具）。
BASH_STRUCTURED_TOOL_GUIDANCE_MARKER = "不要用本工具读/搜/改文本文件"
_BASH_GUIDANCE_TOOLS = (
    "read_file",
    "grep_search",
    "glob_search",
    "edit_file",
    "write_file",
)


def _build_bash_guidance(available: Any) -> str:
    """按实际可用结构化工具生成引导文案（至少含 read_file/grep_search 调用方才会用）。"""
    names = set(available)
    tools = [name for name in _BASH_GUIDANCE_TOOLS if name in names]
    return (
        f" {BASH_STRUCTURED_TOOL_GUIDANCE_MARKER}"
        "（cat/head/tail/sed -n/grep/find/heredoc/sed -i）"
        f"——优先用 {'、'.join(tools)}：它们被权限与审计追踪，输出带截断/续读提示。"
    )


def _apply_structured_tool_bash_guidance(registry: Any) -> None:
    """read_file+grep_search 在注册表时，把「别用 shell 读/搜/改」追加到 bash 描述末尾。

    文案按实际可用结构化工具动态生成；幂等（已含 marker 则跳过）；异常 fail-open。
    """
    try:
        names = set(registry.list_names())
        if not {"read_file", "grep_search"} <= names:
            return
        bash = registry.get("bash")
        if bash is None:
            return
        schema = bash.schema
        if BASH_STRUCTURED_TOOL_GUIDANCE_MARKER in (schema.description or ""):
            return
        schema.description = (schema.description or "") + _build_bash_guidance(names)
    except Exception:  # noqa: BLE001 — 引导增强绝不拖垮工具注册
        logger.debug("bash 结构化工具引导追加失败", exc_info=True)


#: 公开别名（跨模块复用：agent_tool 子代理 registry 按最终工具面追加引导）。
apply_structured_tool_bash_guidance = _apply_structured_tool_bash_guidance


def install_default_bundles(
    registry: Any,
    policy: Any,
    network_policy: Any,
    scheduler_service_getter: Any = None,
    todo_service_getter: Any = None,
    worklog_service_getter: Any = None,
    *,
    harness: Optional[HarnessConfig] = None,
    strict: bool = True,
) -> InstallReport:
    """按可选 harness 选择安装内置工具，返回 :class:`InstallReport`。

    ``harness=None`` 表示全量安装；这是无配置文件以及配置加载兜底时
    的行为。传入 :class:`HarnessConfig` 时只筛 bundle，不改变 bundle
    内部的工具顺序或网络能力门控。
    """
    ctx = build_context(
        registry,
        policy,
        network_policy,
        scheduler_service_getter,
        todo_service_getter,
        worklog_service_getter,
    )
    selected = select_bundle_objects(harness)
    # 2026-12-25 M10: 重型工具组延迟加载 —— 延迟组内 bundle 不进 eager 安装，
    # 交给 registry.deferred_tool_groups（DeferredToolGroupManager）按需补装。
    # 无延迟组（env 关闭 / harness 已排除全部）→ 行为与历史逐字节相同。
    from .tool_groups import TOOL_GROUPS, DeferredToolGroupManager, resolve_deferred_groups

    deferred_group_names = resolve_deferred_groups()
    bundles_by_group: Dict[str, Tuple[Any, ...]] = {}
    for gname in deferred_group_names:
        group = TOOL_GROUPS.get(gname)
        if group is None:
            continue
        matched = tuple(b for b in selected if b.name in group.bundles)
        if matched:
            bundles_by_group[gname] = matched
    deferred_bundle_names = {
        b.name for bundles in bundles_by_group.values() for b in bundles
    }
    eager = tuple(b for b in selected if b.name not in deferred_bundle_names)
    report = install_bundles(ctx, eager, strict=strict)
    # 2026-12-27 P1-1: 结构化文件/搜索工具已装有 → bash 描述末尾追加「别用 shell 读/搜/改」。
    _apply_structured_tool_bash_guidance(registry)
    if bundles_by_group:
        try:
            registry.deferred_tool_groups = DeferredToolGroupManager(
                registry=registry, ctx=ctx, bundles_by_group=bundles_by_group
            )
        except Exception:  # noqa: BLE001 — 挂载失败按无延迟组降级
            logger.warning("延迟工具组管理器挂载失败，按无延迟组处理", exc_info=True)
    return report
