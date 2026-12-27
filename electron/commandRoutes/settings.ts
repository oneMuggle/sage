/**
 * Settings, permissions, questions, scheduled tasks, todo, theme, backups, usage & runtime IPC commands.
 */
import type { CommandRoute } from '../commands';

export const settingsRoutes: Record<string, CommandRoute> = {
  // R19: 数据安全 —— 备份清单/手动备份/记忆导出（system_routes，GET/POST
  // 均无业务 body，本机 token 由 fetch 桥统一注入）。
  system_backups_list: {
    method: 'GET',
    path: () => '/api/v1/system/backups',
  },
  system_backup_create: {
    method: 'POST',
    path: () => '/api/v1/system/backups',
    body: () => ({}),
  },
  // R21: 备份恢复（下次启动生效）+ 记忆导入
  system_backup_restore: {
    method: 'POST',
    path: (a) => `/api/v1/system/backups/${encodeURIComponent(String(a.name))}/restore`,
    body: () => ({}),
  },
  // settings & preferences
  get_settings: { method: 'GET', path: () => '/api/v1/settings' },
  get_evolution_logs: {
    method: 'GET',
    path: (a) => {
      const limit = a.limit ?? 50;
      const offset = a.offset ?? 0;
      return `/api/v1/evolution/logs?limit=${limit}&offset=${offset}`;
    },
  },
  set_settings: { method: 'PUT', path: () => '/api/v1/settings' },
  get_preference: {
    method: 'GET',
    path: (a) => `/api/v1/preferences/${encodeURIComponent(String(a.key))}`,
  },
  set_preference: {
    method: 'PUT',
    path: (a) => `/api/v1/preferences/${encodeURIComponent(String(a.key))}`,
  },

  // G1 (2026-10-27): 全局规则（~/.sage/SAGE.md）读写。路径与安全策略全部
  // 由后端硬编码，渲染进程不传路径；保存失败（422 扫描拦截 / 413 超限）
  // 经 invoke 错误漏斗带回 status_code 与 detail。
  global_rules_get: { method: 'GET', path: () => '/api/v1/settings/global-rules' },
  global_rules_save: {
    method: 'PUT',
    path: () => '/api/v1/settings/global-rules',
    body: (a) => ({ content: a.content }),
  },
  global_rules_delete: {
    method: 'DELETE',
    path: () => '/api/v1/settings/global-rules',
  },
  global_rules_templates: {
    method: 'GET',
    path: () => '/api/v1/settings/global-rules/templates',
  },

  // M1 tool security hardening: 工具审批 gate（backend/api/permission_routes.py）。
  // permission_request 流事件到达后,渲染进程弹出 ApprovalDialog;用户点
  // 批准/拒绝 → permissions_answer 应答。pending 端点用于断线重连后补拉。
  permissions_pending: { method: 'GET', path: () => '/api/v1/permissions/pending' },
  // 对标 S3 (2026-09-13): 权限三档 + 会话自动放行审计
  permissions_get_preset: { method: 'GET', path: () => '/api/v1/permissions/preset' },
  permissions_set_preset: {
    method: 'POST',
    path: () => '/api/v1/permissions/preset',
    body: (a) => ({ preset: a.preset }),
  },
  permissions_session_auto_approvals: {
    method: 'GET',
    path: (a) => {
      const sid = encodeURIComponent(String(a?.sessionId ?? ''));
      const params = new URLSearchParams({
        limit: String((a?.limit as number) ?? 50),
        side_effect_only: String(a?.sideEffectOnly === false ? 'false' : 'true'),
      });
      return `/api/v1/permissions/session/${sid}/auto-approvals?${params.toString()}`;
    },
  },
  // P2-5 渐进式授权：策略读写。默认关闭，必须由用户在设置页显式开启。
  permissions_get_trust_policy: { method: 'GET', path: () => '/api/v1/permissions/trust-policy' },
  permissions_set_trust_policy: {
    method: 'POST',
    path: () => '/api/v1/permissions/trust-policy',
    body: (a) => ({ enabled: a.enabled, threshold: a.threshold }),
  },
  // R97 已记住权限规则管理：只查看与逐条删除。R99 删除改为按内容
  // 定位：body 只透传目标规则的 tool_pattern/decision（后端
  // PermissionRuleDeleteBody 是 extra="forbid"），后端只删存储中
  // 已存在且完全一致的一条；规则本体仍只能由后端审批 remember
  // 生成，删除选择子不能创建或放宽任何规则。
  permissions_list_rules: { method: 'GET', path: () => '/api/v1/permissions/rules' },
  permissions_delete_rule: {
    method: 'POST',
    path: () => '/api/v1/permissions/rules/delete',
    body: (a) => ({ tool_pattern: a.toolPattern, decision: a.decision }),
  },
  // R100 一键清空已记住规则：无 body、无筛选参数，只能整体撤销
  // 全部持久信任（后端写空列表），不存在按条件删除的写面。
  permissions_clear_rules: {
    method: 'POST',
    path: () => '/api/v1/permissions/rules/clear',
    body: () => ({}),
  },
  // R102 按插件删除其全部已记住规则：选择子只有权威插件名，
  // 删除集合由后端按生命周期名单与结构化归属选出。
  permissions_delete_rules_by_plugin: {
    method: 'POST',
    path: () => '/api/v1/permissions/rules/delete-by-plugin',
    body: (a) => ({ plugin_name: a.pluginName }),
  },
  // R104 清理全部无归属孤儿规则：无请求体，删除集合由
  // 后端按生命周期名单与 R101 分类口径（missing 类）选出。
  permissions_delete_orphan_rules: {
    method: 'POST',
    path: () => '/api/v1/permissions/rules/delete-orphans',
    body: () => ({}),
  },
  // R106 会话级规则查看与撤销：sessionId 只进路径并
  // url-encode（与 auto-approvals 同约定）；delete 的 body
  // 与持久删除同形只留 tool_pattern/decision（后端
  // PermissionRuleDeleteBody 是 extra="forbid"，sessionId
  // 泄漏进 body 即 422），clear 无 body。三者只读/只删，
  // 会话规则仍只能由审批应答在后端生成。
  permissions_list_session_rules: {
    method: 'GET',
    path: (a) =>
      `/api/v1/permissions/session/${encodeURIComponent(String(a?.sessionId ?? ''))}/remembered-rules`,
  },
  permissions_delete_session_rule: {
    method: 'POST',
    path: (a) =>
      `/api/v1/permissions/session/${encodeURIComponent(String(a?.sessionId ?? ''))}/remembered-rules/delete`,
    body: (a) => ({ tool_pattern: a.toolPattern, decision: a.decision }),
  },
  permissions_clear_session_rules: {
    method: 'POST',
    path: (a) =>
      `/api/v1/permissions/session/${encodeURIComponent(String(a?.sessionId ?? ''))}/remembered-rules/clear`,
    body: () => ({}),
  },
  permissions_answer: {
    method: 'POST',
    path: (a) => `/api/v1/permissions/${encodeURIComponent(String(a.requestId))}/answer`,
    // 后端 ApprovalAnswerBody 是 extra="forbid" — body 里只允许
    // approved/remember/remember_scope/remember_duration/reason;
    // requestId 是路径参数,
    // 必须从 body 剥掉,否则 422。
    // (与 workspace_bind 剥 sessionId 同理)
    body: (a) => ({
      approved: a.approved,
      remember: a.remember,
      remember_scope: a.rememberScope ?? 'tool',
      remember_duration: a.rememberDuration ?? 'permanent',
      reason: a.reason ?? '',
    }),
  },

  // M2 part B: AskUserQuestion 提问 gate（backend/api/question_routes.py）。
  // ask_user_question 流事件到达后,渲染进程弹出 QuestionDialog;用户选择/
  // 填写 → questions_answer 应答。pending 端点用于断线重连后补拉。
  questions_pending: { method: 'GET', path: () => '/api/v1/questions/pending' },
  questions_answer: {
    method: 'POST',
    path: (a) => `/api/v1/questions/${encodeURIComponent(String(a.requestId))}/answer`,
    // 后端 QuestionAnswerBody 是 extra="forbid" — body 里只允许
    // answers/custom;requestId 是路径参数,必须从 body 剥掉,否则 422。
    // (与 permissions_answer 剥 requestId 同理)
    body: (a) => ({
      answers: Array.isArray(a.answers) ? a.answers : [],
      custom: a.custom ?? null,
    }),
  },
  // 2026-12-27: snooze（提问面板内首次有效操作 → 暂缓自动超时，ZCode 语义）。
  // 无 body —— 后端端点不接受请求体。
  questions_snooze: {
    method: 'POST',
    path: (a) => `/api/v1/questions/${encodeURIComponent(String(a.requestId))}/snooze`,
  },

  // scheduled tasks (Phase 8)
  scheduled_list_tasks: {
    method: 'GET',
    path: () => '/api/v1/scheduled/tasks',
  },
  scheduled_create_task: {
    method: 'POST',
    path: () => '/api/v1/scheduled/tasks',
    // 2026-11-13: scheduledClient 把 CreateTaskInput 包在 { input } 里，后端
    // CreateTaskIn 是扁平模型。在此拆包，避免 422。
    body: (a) => (a.input as Record<string, unknown>) ?? {},
  },
  scheduled_update_task: {
    method: 'PATCH',
    path: (a) => `/api/v1/scheduled/tasks/${encodeURIComponent(String(a.id))}`,
    // 2026-11-13: 同上，scheduledClient.update 把变更包在 { id, changes }。
    // id 已经通过 path 路由，body 只发 changes，避免触发 UpdateTaskIn 的
    // extra="forbid" → 422。
    body: (a) => (a.changes as Record<string, unknown>) ?? {},
  },
  scheduled_delete_task: {
    method: 'DELETE',
    path: (a) => `/api/v1/scheduled/tasks/${encodeURIComponent(String(a.id))}`,
  },
  scheduled_run_task: {
    method: 'POST',
    path: (a) => `/api/v1/scheduled/tasks/${encodeURIComponent(String(a.id))}/run`,
  },
  // Phase 1 observability: scheduler diagnostics / ledger runs / occurrence slots.
  scheduled_doctor: {
    method: 'GET',
    path: () => '/api/v1/scheduled/doctor',
  },
  // Phase 3: scheduler leader lease 只读诊断（v36 接入 UI）。
  scheduled_leader: {
    method: 'GET',
    path: () => '/api/v1/scheduled/leader',
  },
  scheduled_runs: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.limit !== undefined && a?.limit !== null) params.set('limit', String(a.limit));
      if (typeof a?.task_kind === 'string' && a.task_kind) params.set('task_kind', a.task_kind);
      if (typeof a?.state === 'string' && a.state) params.set('state', a.state);
      const qs = params.toString();
      return `/api/v1/scheduled/runs${qs ? `?${qs}` : ''}`;
    },
  },
  scheduled_occurrences: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (typeof a?.task_id === 'string' && a.task_id) params.set('task_id', a.task_id);
      if (a?.limit !== undefined && a?.limit !== null) params.set('limit', String(a.limit));
      const qs = params.toString();
      return `/api/v1/scheduled/occurrences${qs ? `?${qs}` : ''}`;
    },
  },
  // Phase 1 batch 2d: task-center sources (JobRegistry + Off-Peak cross-session).
  jobs_list: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (typeof a?.owner === 'string' && a.owner) params.set('owner', a.owner);
      // 批次 3C-J11: 仅返回 stalled 作业（任务中心「卡住」过滤器）。
      if (a?.stalled === true) params.set('stalled', 'true');
      const qs = params.toString();
      return `/api/v1/jobs${qs ? `?${qs}` : ''}`;
    },
  },
  jobs_cancel: {
    method: 'POST',
    path: (a) => `/api/v1/jobs/${encodeURIComponent(String(a.id))}/cancel`,
  },
  // 批次 2E: 任务中心 job 输出抽屉（续读用 offset 字节游标，响应带 next_offset/eof）。
  jobs_output: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.lines !== undefined && a?.lines !== null) params.set('lines', String(a.lines));
      if (a?.offset !== undefined && a?.offset !== null) params.set('offset', String(a.offset));
      if (a?.max_bytes !== undefined && a?.max_bytes !== null) {
        params.set('max_bytes', String(a.max_bytes));
      }
      const qs = params.toString();
      return `/api/v1/jobs/${encodeURIComponent(String(a.id))}/output${qs ? `?${qs}` : ''}`;
    },
  },
  // 批次 2E-X3: 任务系统健康聚合视图（诊断面板「任务系统健康」section）。
  tasks_health: {
    method: 'GET',
    path: () => '/api/v1/tasks/health',
  },
  off_peak_list_all: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (typeof a?.status === 'string' && a.status) params.set('status', a.status);
      if (a?.limit !== undefined && a?.limit !== null) params.set('limit', String(a.limit));
      const qs = params.toString();
      return `/api/v1/off-peak/all${qs ? `?${qs}` : ''}`;
    },
  },
  off_peak_cancel: {
    method: 'POST',
    path: (a) => `/api/v1/off-peak/${encodeURIComponent(String(a.id))}/cancel`,
  },
  // 2026-11-05: 主进程通知轮询器排空后端内存队列（定时任务 + 待办提醒）。
  // 批次 2E-X2: quiet hours 下沉为后端共享策略 —— 主进程转发本地偏好
  // （enabled/start/end），后端在响应里回显并标注 ``quiet_hours.in_window``。
  scheduled_pending_notifications: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.quiet_hours_enabled !== undefined && a?.quiet_hours_enabled !== null) {
        params.set('quiet_hours_enabled', String(a.quiet_hours_enabled));
      }
      if (a?.quiet_hours_start !== undefined && a?.quiet_hours_start !== null) {
        params.set('quiet_hours_start', String(a.quiet_hours_start));
      }
      if (a?.quiet_hours_end !== undefined && a?.quiet_hours_end !== null) {
        params.set('quiet_hours_end', String(a.quiet_hours_end));
      }
      const qs = params.toString();
      return `/api/v1/scheduled/notifications/pending${qs ? `?${qs}` : ''}`;
    },
  },
  // 批次 2E-X2: outbox 历史（被确定性 id 覆盖的旧通知，排障用；最新在前）。
  notifications_history: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (typeof a?.kind === 'string' && a.kind) params.set('kind', a.kind);
      if (a?.limit !== undefined && a?.limit !== null) params.set('limit', String(a.limit));
      if (typeof a?.outbox_id === 'string' && a.outbox_id) {
        params.set('outbox_id', a.outbox_id);
      }
      const qs = params.toString();
      return `/api/v1/scheduled/notifications/history${qs ? `?${qs}` : ''}`;
    },
  },
  // TEC M0.8: 主进程通知轮询器回执 outbox 条目 —— 后端据此写 delivered_at。
  // 不回执会被反复重投（at-least-once）。
  scheduled_ack_notifications: {
    method: 'POST',
    path: () => '/api/v1/scheduled/notifications/ack',
    body: (a) => ({ outbox_ids: a.outbox_ids }),
  },
  // 2026-11-06 Phase 3: 后台 shell 列表（ProgressSection 后台任务区块）
  shell_list: {
    method: 'GET',
    path: () => '/api/v1/shells',
  },
  // 2026-11-07 Phase 5: 终止后台 shell（TaskCenter 聚合面板）
  shell_kill: {
    method: 'DELETE',
    path: (a) => `/api/v1/shells/${encodeURIComponent(String(a.id))}`,
  },
  // R17-B: evolution 任务（固化/巡检等）手动触发面 —— APScheduler 侧 job，
  // 不在 JSON 持久化的用户任务表里，走独立路由。
  scheduled_evolution_tasks: {
    method: 'GET',
    path: () => '/api/v1/scheduled/evolution/tasks',
  },
  scheduled_evolution_run: {
    method: 'POST',
    path: (a) => `/api/v1/scheduled/evolution/${encodeURIComponent(String(a.name))}/run`,
  },
  // 2026-11-26 P1: 协作式取消（任务在阶段边界 / LLM 组间响应）。
  scheduled_evolution_cancel: {
    method: 'POST',
    path: (a) => `/api/v1/scheduled/evolution/${encodeURIComponent(String(a.name))}/cancel`,
  },

  // todo subsystem (personal todolist)
  todo_list: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.status !== undefined && a?.status !== null) {
        params.set('status', String(a.status));
      }
      if (a?.project_tag !== undefined && a?.project_tag !== null) {
        params.set('project_tag', String(a.project_tag));
      }
      if (a?.priority !== undefined && a?.priority !== null) {
        params.set('priority', String(a.priority));
      }
      if (a?.include_completed) params.set('include_completed', 'true');
      if (a?.q !== undefined && a?.q !== null && String(a.q) !== '') {
        params.set('q', String(a.q));
      }
      if (a?.tag !== undefined && a?.tag !== null && String(a.tag) !== '') {
        params.set('tag', String(a.tag));
      }
      if (a?.view !== undefined && a?.view !== null) {
        params.set('view', String(a.view));
      }
      // 专家过滤（阶段 3）。此前遗漏 → TodoToolbar 的专家下拉选了什么都不生效。
      if (a?.specialist_id !== undefined && a?.specialist_id !== null) {
        params.set('specialist_id', String(a.specialist_id));
      }
      if (a?.sort_by !== undefined && a?.sort_by !== null) {
        params.set('sort_by', String(a.sort_by));
      }
      if (a?.sort_order !== undefined && a?.sort_order !== null) {
        params.set('sort_order', String(a.sort_order));
      }
      if (a?.limit !== undefined && a?.limit !== null) {
        params.set('limit', String(a.limit));
      }
      if (a?.offset !== undefined && a?.offset !== null) {
        params.set('offset', String(a.offset));
      }
      const qs = params.toString();
      return `/api/v1/todos${qs ? `?${qs}` : ''}`;
    },
  },
  todo_create: {
    method: 'POST',
    path: () => '/api/v1/todos',
  },
  todo_get: {
    method: 'GET',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}`,
  },
  todo_update: {
    method: 'PUT',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}`,
    // UpdateTodoIn declares `extra = "forbid"` — `id` lives in the URL path,
    // so the PUT body must not carry it (otherwise the backend returns 422).
    body: (a) => {
      const changes: Record<string, unknown> = { ...a };
      delete changes.id;
      return changes;
    },
  },
  todo_delete: {
    method: 'DELETE',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}`,
  },
  todo_complete: {
    method: 'POST',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}/complete`,
  },
  todo_cancel: {
    method: 'POST',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}/cancel`,
  },
  todo_summary: {
    method: 'GET',
    path: () => '/api/v1/todos/summary',
  },
  todo_stats: {
    method: 'GET',
    path: () => '/api/v1/todos/stats',
  },
  todo_tags: {
    method: 'GET',
    path: () => '/api/v1/todos/tags',
  },
  todo_batch_complete: {
    method: 'POST',
    path: () => '/api/v1/todos/batch/complete',
  },
  todo_batch_delete: {
    method: 'POST',
    path: () => '/api/v1/todos/batch/delete',
  },
  todo_export: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      params.set('format', String(a?.format ?? 'json'));
      if (a?.include_completed) params.set('include_completed', 'true');
      return `/api/v1/todos/export?${params.toString()}`;
    },
  },

  // ASR 转写（待办阶段 1b：语音快速录入）
  asr_transcribe: {
    method: 'POST',
    path: () => '/api/v1/asr/transcribe',
  },

  // 待办阶段 2：对话提炼 / 批量创建 / AI 简报 / 周回顾
  todo_extract: {
    method: 'POST',
    path: () => '/api/v1/todos/extract',
  },
  todo_batch_create: {
    method: 'POST',
    path: () => '/api/v1/todos/batch/create',
  },
  todo_brief: {
    method: 'GET',
    path: () => '/api/v1/todos/brief',
  },
  todo_weekly_review: {
    method: 'GET',
    path: () => '/api/v1/todos/weekly-review',
  },
  // 待办阶段 3：完成热力图 / snooze
  todo_heatmap: {
    method: 'GET',
    path: (a) => `/api/v1/todos/heatmap?days=${Number(a?.days ?? 91)}`,
  },
  todo_snooze: {
    method: 'POST',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}/snooze`,
    // SnoozeIn 声明 extra="forbid" — id 在 URL 路径中，body 不能带 id。
    body: (a) => {
      const body: Record<string, unknown> = { ...a };
      delete body.id;
      return body;
    },
  },

  // P1 拖拽排序 / 拖拽嵌套
  todo_move: {
    method: 'POST',
    path: (a) => `/api/v1/todos/${encodeURIComponent(String(a.id))}/move`,
    // MoveTodoIn 声明 extra="forbid" — id 在 URL 路径中，body 不能带 id。
    //
    // body 里保留 ``target_parent_id`` 的三态语义：
    //   - key 不存在 → 省略 → 后端按「跟随参照待办所在层」处理；
    //   - key 存在且值为 null → 显式回顶层。
    // 因此这里只删 ``id``，不碰其余 key（前端已保证不写入 undefined 值）。
    body: (a) => {
      const body: Record<string, unknown> = { ...a };
      delete body.id;
      return body;
    },
  },

  // P2 工作日志（worklog）—— 记「已经做了什么」，与 todos 双源供日报/周报
  worklog_list: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.status !== undefined && a?.status !== null) {
        params.set('status', String(a.status));
      }
      if (a?.kind !== undefined && a?.kind !== null) {
        params.set('kind', String(a.kind));
      }
      // 后端查询参数别名是 `from` / `to`（Python 里 `from` 是关键字，
      // FastAPI 用过 Query(alias=...)），必须按别名发送，否则收不到。
      if (a?.date_from !== undefined && a?.date_from !== null) {
        params.set('from', String(a.date_from));
      }
      if (a?.date_to !== undefined && a?.date_to !== null) {
        params.set('to', String(a.date_to));
      }
      if (a?.todo_id !== undefined && a?.todo_id !== null) {
        params.set('todo_id', String(a.todo_id));
      }
      if (a?.project_tag !== undefined && a?.project_tag !== null) {
        params.set('project_tag', String(a.project_tag));
      }
      if (a?.session_id !== undefined && a?.session_id !== null) {
        params.set('session_id', String(a.session_id));
      }
      if (a?.limit !== undefined && a?.limit !== null) {
        params.set('limit', String(a.limit));
      }
      if (a?.offset !== undefined && a?.offset !== null) {
        params.set('offset', String(a.offset));
      }
      const qs = params.toString();
      return `/api/v1/worklogs${qs ? `?${qs}` : ''}`;
    },
  },
  worklog_summary: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.date_from !== undefined && a?.date_from !== null) {
        params.set('from', String(a.date_from));
      }
      if (a?.date_to !== undefined && a?.date_to !== null) {
        params.set('to', String(a.date_to));
      }
      if (a?.todo_id !== undefined && a?.todo_id !== null) {
        params.set('todo_id', String(a.todo_id));
      }
      if (a?.project_tag !== undefined && a?.project_tag !== null) {
        params.set('project_tag', String(a.project_tag));
      }
      const qs = params.toString();
      return `/api/v1/worklogs/summary${qs ? `?${qs}` : ''}`;
    },
  },
  worklog_create: {
    method: 'POST',
    path: () => '/api/v1/worklogs',
  },
  worklog_update: {
    method: 'PUT',
    path: (a) => `/api/v1/worklogs/${encodeURIComponent(String(a.id))}`,
    // UpdateWorklogIn 声明 extra="forbid" — id 在 URL 路径中，body 不能带 id，
    // 否则后端 422。status 不在可改白名单里，状态迁移只走 confirm / dismiss。
    body: (a) => {
      const body: Record<string, unknown> = { ...a };
      delete body.id;
      return body;
    },
  },
  worklog_delete: {
    method: 'DELETE',
    path: (a) => `/api/v1/worklogs/${encodeURIComponent(String(a.id))}`,
  },
  worklog_confirm: {
    method: 'POST',
    path: (a) => `/api/v1/worklogs/${encodeURIComponent(String(a.id))}/confirm`,
  },
  worklog_dismiss: {
    method: 'POST',
    path: (a) => `/api/v1/worklogs/${encodeURIComponent(String(a.id))}/dismiss`,
  },
  worklog_extract: {
    method: 'POST',
    path: () => '/api/v1/worklogs/extract',
  },

  // P3 报告（report）—— 日报 / 周报。生成即存档，返回的就是存好的那条。
  report_generate: {
    method: 'POST',
    path: () => '/api/v1/reports/generate',
    // GenerateReportIn 声明 extra="forbid" —— 只放这四个键，多传一个就 422。
    body: (a) => {
      const body: Record<string, unknown> = {};
      if (a?.report_type !== undefined && a?.report_type !== null) {
        body.report_type = String(a.report_type);
      }
      if (a?.period_start !== undefined && a?.period_start !== null) {
        body.period_start = String(a.period_start);
      }
      if (a?.period_end !== undefined && a?.period_end !== null) {
        body.period_end = String(a.period_end);
      }
      if (a?.title !== undefined && a?.title !== null) {
        body.title = String(a.title);
      }
      return body;
    },
  },
  report_list: {
    method: 'GET',
    path: (a) => {
      const params = new URLSearchParams();
      if (a?.report_type !== undefined && a?.report_type !== null) {
        params.set('report_type', String(a.report_type));
      }
      if (a?.limit !== undefined && a?.limit !== null) {
        params.set('limit', String(a.limit));
      }
      if (a?.offset !== undefined && a?.offset !== null) {
        params.set('offset', String(a.offset));
      }
      const qs = params.toString();
      return `/api/v1/reports${qs ? `?${qs}` : ''}`;
    },
  },
  report_get: {
    method: 'GET',
    path: (a) => `/api/v1/reports/${encodeURIComponent(String(a.id))}`,
  },

  // custom CSS theme storage (themeCssClient)
  // Backend theme_router 挂在 /api/v1/theme (与其他 IPC 路由一致)
  theme_list: { method: 'GET', path: () => '/api/v1/theme/list' },
  theme_save: { method: 'POST', path: () => '/api/v1/theme/save' },
  theme_get: {
    method: 'GET',
    path: (a) => `/api/v1/theme/get/${encodeURIComponent(String(a.id))}`,
  },
  theme_delete: { method: 'POST', path: () => '/api/v1/theme/delete' },

  // M6 生态扩展: 用量/成本面板 (backend/services/usage_tracker.py 内存态)
  // L8 PR-A (2026-09-09): 支持 range=today|total 查询参数, 默认 today。
  // L8 PR-B (2026-09-09): range 扩到 today|7d|30d|total。
  // 未传 range 时省略 query string (后端会按 today 默认处理)。
  usage_summary: {
    method: 'GET',
    path: (a) => {
      const range = a?.range as string | undefined;
      if (!range) return '/api/v1/usage';
      return `/api/v1/usage?range=${encodeURIComponent(range)}`;
    },
  },
  // U14 (批次 C): 会话级持久化用量
  usage_get_session: {
    method: 'GET',
    path: (a) => `/api/v1/usage/session/${encodeURIComponent(String(a.sessionId))}`,
  },
  // L8 PR-B (2026-09-09): 单次请求详情 (usage_events 分页)
  usage_list_requests: {
    method: 'GET',
    path: (a) => {
      const limit = a?.limit ?? 50;
      const offset = a?.offset ?? 0;
      const sid = a?.sessionId;
      let url = `/api/v1/usage/requests?limit=${limit}&offset=${offset}`;
      if (typeof sid === 'string' && sid) url += `&session_id=${encodeURIComponent(sid)}`;
      return url;
    },
  },
  // P0-B (2026-09-18): 端点限额面板 — 按 endpoint_id 聚合今日/本月用量
  usage_by_endpoint: {
    method: 'GET',
    path: () => '/api/v1/usage/by-endpoint',
  },
  // L8 PR-C (2026-09-09): 趋势图时序 (按桶聚合)
  usage_trend: {
    method: 'GET',
    path: (a) => {
      const range = (a?.range as string) ?? '7d';
      const sid = a?.sessionId;
      let url = `/api/v1/usage/trend?range=${encodeURIComponent(range)}`;
      if (typeof sid === 'string' && sid) url += `&session_id=${encodeURIComponent(sid)}`;
      return url;
    },
  },
  // L8 PR-C (2026-09-09): CSV 导出 (text/plain)
  usage_export_csv: {
    method: 'GET',
    path: (a) => {
      const range = (a?.range as string) ?? 'total';
      const sid = a?.sessionId;
      let url = `/api/v1/usage/export.csv?range=${encodeURIComponent(range)}`;
      if (typeof sid === 'string' && sid) url += `&session_id=${encodeURIComponent(sid)}`;
      return url;
    },
  },
  // 2026-09-04: 本地开发环境助手 — 复用 ChatService.tools 路径,
  // runtime_exec 在后端经 PermissionEnforcer 审批 (与 bash 同等闸口)。
  // 见 docs/plans/2026-09-04_local-development-assistant.md Stage 4。
  runtime_probe: { method: 'POST', path: () => '/api/v1/runtime/probe' },
  runtime_diagnose: { method: 'POST', path: () => '/api/v1/runtime/diagnose' },
  runtime_exec: { method: 'POST', path: () => '/api/v1/runtime/exec' },
};
