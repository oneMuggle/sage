/**
 * ApprovalDialog — M1 工具安全加固的全局审批模态框。
 *
 * 当 `usePermissionState.currentRequest` 非空时渲染（由 useChat 消费
 * `state: 'permission_request'` 流事件写入 store）。用户点「允许/拒绝」
 * → `invoke('permissions_answer', {requestId, approved, remember,
 * rememberScope, rememberDuration, reason})`
 * → 无论成败都 resolve() 关闭对话框：
 *
 *   - ok=false（unknown_or_expired / permission_gate_not_initialized）
 *     说明后端 gate 已自行超时 fail-closed，agent 已带着「权限拒绝」
 *     继续跑，UI 侧无需卡住。
 *   - invoke 抛错（IPC/HTTP 故障）同理：后端 300s 后 default-deny，
 *     对话框一直挂着只会误导用户。
 *
 * 错误通过 sonner toast 暴露（与项目其它 widget 一致）。
 */
import { MessageSquare, ShieldAlert } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

import { usePermissionState } from '../../entities/permission/permissionState';
import type { PermissionRequest } from '../../shared/api';
import { invoke } from '../../shared/api/desktopInvoke';
import { projectApi } from '../../shared/api/projectApi';
import { useI18n, type TranslationKey } from '../../shared/lib/i18n';
import { isTextEntryTarget } from '../../shared/lib/isTextEntryTarget';
import { useStore } from '../../shared/lib/store';
import { useCurrentWorkspace } from '../../shared/lib/workspaceContext';
import { ShikiCodeBlock } from '../chat/ShikiCodeBlock';

/** permissions_answer 应答体（HTTP 恒 200，ok 字段区分成败） */
interface AnswerResponse {
  ok: boolean;
  error?: string;
}

type RememberScope = 'tool' | 'plugin';
type RememberDuration = 'permanent' | 'session';

/** 风险分级 → 徽章配色（destructive=red / suspicious=amber / safe=neutral） */
const RISK_BADGE_CLASSES: Readonly<Record<PermissionRequest['risk'], string>> = {
  safe: 'border-border bg-bg-muted text-text-secondary',
  suspicious: 'border-warning/40 bg-warning/10 text-warning',
  destructive: 'border-error/40 bg-error/10 text-error',
};

const RISK_LABEL_KEYS: Readonly<Record<PermissionRequest['risk'], TranslationKey>> = {
  safe: 'permission.risk.safe',
  suspicious: 'permission.risk.suspicious',
  destructive: 'permission.risk.destructive',
};

export function ApprovalDialog() {
  const { t } = useI18n();
  const currentRequest = usePermissionState((s) => s.currentRequest);
  const resolve = usePermissionState((s) => s.resolve);
  const workspacePath = useCurrentWorkspace();
  const sessionTitle = useStore((s) =>
    currentRequest?.session_id
      ? s.sessions.find((sess) => sess.id === currentRequest.session_id)?.title
      : undefined,
  );
  const [remember, setRemember] = useState(false);
  const [rememberScope, setRememberScope] = useState<RememberScope>('tool');
  const [rememberDuration, setRememberDuration] = useState<RememberDuration>('permanent');
  const [submitting, setSubmitting] = useState(false);
  // 对标 ZCode freeText：拒绝反馈——点「拒绝」先展开输入框（可留空直接确认）
  const [denyReason, setDenyReason] = useState('');
  const [denyExpanded, setDenyExpanded] = useState(false);
  const overlayRef = useRef<HTMLDivElement | null>(null);

  // 新请求到达时重置上一个请求遗留的勾选/提交状态（store 直接替换
  // currentRequest，组件不卸载，必须显式重置局部 state）；并主动夺取焦点 ——
  // 用户可能正在聊天输入框打字，遮罩不聚焦则键盘快捷键（Esc/Ctrl+Enter）收不到。
  const requestId = currentRequest?.request_id ?? null;
  useEffect(() => {
    setRemember(false);
    setRememberScope('tool');
    setRememberDuration('permanent');
    setSubmitting(false);
    // 对标 ZCode freeText：拒绝反馈输入态随新请求重置
    setDenyReason('');
    setDenyExpanded(false);
    if (requestId) overlayRef.current?.focus();
  }, [requestId]);

  // live-events P1 附带 (2026-09-07): 审批等待 OS 通知 —— 用户不在窗口前
  // 时（尤其编排子代理并行跑批）permission_request 不再被错过。每个
  // request 只通知一次; 非 Electron / 不支持平台静默跳过。
  useEffect(() => {
    if (!currentRequest) return;
    const bridge = window.electronAPI?.notifyApproval;
    if (typeof bridge !== 'function') return;
    const sub = currentRequest.subagent;
    // R108: plugin_name 是后端注入的权威归属 (R95),只拼它,不从工具名猜
    const pluginSuffix = currentRequest.plugin_name ? ` · 插件 ${currentRequest.plugin_name}` : '';
    const body =
      (sub
        ? `${currentRequest.tool_name} · 子任务 ${sub.task_id}（${sub.agent_id}）`
        : currentRequest.tool_name) + pluginSuffix;
    // P2-Z: requestId 供主进程通知协调器按请求去重（同请求只弹一次）。
    bridge({ title: 'Sage 需要你的审批', body, requestId: currentRequest.request_id }).catch(() => {
      // 通知失败不影响审批流程
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestId]);

  if (!currentRequest) return null;

  const risk = RISK_BADGE_CLASSES[currentRequest.risk] ? currentRequest.risk : ('safe' as const);
  const pluginName = currentRequest.plugin_name;
  const pluginPattern = pluginName ? `plugin__${pluginName}__*` : null;

  /* v8 ignore start */

  /* v8 ignore stop */

  const answer = async (
    approved: boolean,
    reason = '',
    scope: RememberScope = rememberScope,
  ): Promise<void> => {
    if (submitting) return;
    setSubmitting(true);
    try {
      const resp = await invoke<AnswerResponse>('permissions_answer', {
        requestId: currentRequest.request_id,
        approved,
        remember,
        rememberScope: scope,
        rememberDuration,
        reason,
      });
      if (!resp || resp.ok !== true) {
        toast.error(`${t('permission.toast.failed')}: ${resp?.error ?? 'unknown'}`);
      }
    } catch (err) {
      toast.error(
        `${t('permission.toast.failed')}: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      // 无论 ok/error 都关闭 — 理由见文件头注
      resolve();
    }
  };

  /**
   * Phase 3.3: "项目级允许"按钮 —— 将目标路径加入当前项目的 allowed_paths，
   * 然后批准请求。规则生成：目录路径追加 `/**`，文件路径原样添加。
   */
  const handleProjectAllow = async (): Promise<void> => {
    if (submitting || !currentRequest?.target_path || !workspacePath) return;
    setSubmitting(true);
    try {
      // 查找当前工作区对应的项目
      const projects = await projectApi.list();
      const project = projects.find((p) => p.path === workspacePath);
      if (!project) {
        toast.error(t('permission.project_allow.no_project'));
        return;
      }
      // 生成规则：目录加 /**，文件原样
      const targetPath = currentRequest.target_path;
      const rule =
        targetPath.endsWith('/') || !targetPath.includes('.')
          ? `${targetPath.replace(/\/$/, '')}/**`
          : targetPath;
      // 追加到现有规则（去重）
      const existingRules = project.allowedPaths ?? [];
      if (existingRules.includes(rule)) {
        // 已存在，直接批准
        await answer(true, '', 'tool');
        return;
      }
      const newRules = [...existingRules, rule];
      await projectApi.updateAllowedPaths(project.id, newRules);
      toast.success(t('permission.project_allow.added').replace('{rule}', rule));
      // 批准请求
      await answer(true, '', 'tool');
    } catch (err) {
      toast.error(
        `${t('permission.project_allow.failed')}: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      resolve();
    }
  };

  return (
    <div
      className="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      role="presentation"
      /* 2026-09 修复: overlay 此前不可聚焦, Esc 处理器只有焦点落入对话框才
         生效 —— 弹出后直接按 Esc 无响应 (与快捷键注册表宣称行为不符)。 */
      tabIndex={-1}
      data-autofocus-overlay=""
      ref={overlayRef}
      onKeyDown={(e) => {
        // Escape = 拒绝（显式决定，不做静默关闭；后端 fail-closed 语义一致）
        if (e.key === 'Escape') {
          void answer(false);
          return;
        }
        // Ctrl/Cmd+Enter：默认允许；焦点在拒绝反馈输入框时提交拒绝（含理由），
        // 避免用户打拒绝理由时快捷键反向批准。IME 组合态不触发。
        if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing) {
          e.preventDefault();
          if (denyExpanded && isTextEntryTarget(e.target)) {
            void answer(false, denyReason.trim().slice(0, 500));
          } else {
            void answer(true);
          }
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={t('permission.title')}
        data-testid="permission-approval-dialog"
        className="bg-surface border border-border rounded-lg w-full max-w-2xl mx-4 p-5 shadow-xl"
      >
        <div className="flex items-center gap-2 mb-3">
          <ShieldAlert className="w-4 h-4 text-warning shrink-0" aria-hidden="true" />
          <h3 className="text-sm font-semibold text-text">{t('permission.title')}</h3>
          <div className="ml-auto flex items-center gap-1.5">
            <span
              data-testid="permission-risk-badge"
              className={`px-2 py-0.5 text-xs rounded border ${RISK_BADGE_CLASSES[risk]}`}
            >
              {t(RISK_LABEL_KEYS[risk])}
            </span>
          </div>
        </div>

        {/* 多会话并行: 标明请求来自哪个会话 —— 用户不必靠侧边栏琥珀点反推 */}
        {currentRequest.session_id ? (
          <div
            data-testid="permission-session-context"
            className="mb-3 flex items-center gap-1.5 text-xs text-text-secondary"
          >
            <MessageSquare className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            <span className="shrink-0">{t('permission.from_session')}:</span>
            <span
              className="truncate font-medium text-text"
              title={sessionTitle ?? currentRequest.session_id}
            >
              {sessionTitle ?? currentRequest.session_id.slice(0, 8)}
            </span>
          </div>
        ) : null}

        <div className="space-y-3">
          {/* live-events P1 (2026-09-06): 子代理审批上下文 —— 该请求来自编排
              子代理时,标明所属任务/角色/目标,避免"不知道谁在要权限"。 */}
          {currentRequest.subagent && (
            <div
              data-testid="permission-subagent-context"
              className="px-2 py-1.5 rounded bg-primary/10 text-xs text-primary leading-relaxed"
            >
              {t('permission.subagent_context')} [{currentRequest.subagent.task_id} ·{' '}
              {currentRequest.subagent.agent_id}]
              {currentRequest.subagent.goal ? `：${currentRequest.subagent.goal}` : ''}
            </div>
          )}
          <div className="flex items-baseline gap-2 text-sm">
            <span className="text-text-secondary shrink-0">{t('permission.tool')}</span>
            <code
              data-testid="permission-tool-name"
              className="font-mono text-text bg-bg-muted px-1.5 py-0.5 rounded text-xs"
            >
              {currentRequest.tool_name}
            </code>
          </div>

          {/* R108: 插件归属上下文 —— 决策前就该看见这个工具属于哪个插件,
              只读后端注入的权威 plugin_name (R95),不按工具名猜。 */}
          {pluginName ? (
            <div
              data-testid="permission-plugin-context"
              className="px-2 py-1.5 rounded bg-primary/10 text-xs text-primary leading-relaxed"
            >
              {t('permission.from_plugin')}: {pluginName}
            </div>
          ) : null}

          <p
            data-testid="permission-message"
            className="text-xs text-text-secondary leading-relaxed"
          >
            {currentRequest.message}
          </p>

          <div>
            <span className="block text-xs text-text-secondary mb-1">{t('permission.args')}</span>
            <pre
              data-testid="permission-args"
              className="text-xs font-mono bg-bg border border-border rounded p-2 max-h-72 overflow-auto whitespace-pre-wrap break-all text-text"
            >
              {currentRequest.args_summary}
            </pre>
          </div>

          {/* U15: 写类工具展示将写入内容的 diff — 用户不再"盲批"。
              生成失败时后端不下发该字段，回退纯 args_summary 展示。 */}
          {currentRequest.diff_preview ? (
            <div>
              <span className="block text-xs text-text-secondary mb-1">{t('permission.diff')}</span>
              <div
                data-testid="permission-diff"
                className="max-h-60 overflow-auto rounded border border-border"
              >
                <ShikiCodeBlock language="diff">{currentRequest.diff_preview}</ShikiCodeBlock>
              </div>
            </div>
          ) : null}

          <label className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer select-none">
            <input
              type="checkbox"
              data-testid="permission-remember"
              checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
              className="w-3.5 h-3.5 accent-primary"
            />
            {t('permission.remember')}
          </label>

          {remember && pluginName ? (
            <fieldset
              data-testid="permission-remember-scope"
              className="space-y-2 rounded border border-border bg-bg-muted/50 p-2"
            >
              <legend className="px-1 text-xs text-text-secondary">
                {t('permission.remember_scope.legend')}
              </legend>
              <label className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer select-none">
                <input
                  type="radio"
                  name="permission-remember-scope"
                  data-testid="permission-remember-scope-tool"
                  checked={rememberScope === 'tool'}
                  onChange={() => setRememberScope('tool')}
                  className="w-3.5 h-3.5 accent-primary"
                />
                <span>{t('permission.remember_scope.tool')}</span>
                <code className="font-mono text-text bg-bg px-1.5 py-0.5 rounded text-ui-xs">
                  {currentRequest.tool_name}
                </code>
              </label>
              <label className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer select-none">
                <input
                  type="radio"
                  name="permission-remember-scope"
                  data-testid="permission-remember-scope-plugin"
                  checked={rememberScope === 'plugin'}
                  onChange={() => setRememberScope('plugin')}
                  className="w-3.5 h-3.5 accent-primary"
                />
                <span>
                  {t('permission.remember_scope.plugin')}: {pluginName}
                </span>
                <code className="font-mono text-text bg-bg px-1.5 py-0.5 rounded text-ui-xs">
                  {pluginPattern}
                </code>
              </label>
              {rememberScope === 'plugin' ? (
                <p
                  data-testid="permission-remember-scope-plugin-warning"
                  className="text-ui-xs text-warning leading-relaxed"
                >
                  {t('permission.remember_scope.plugin_warning')}
                </p>
              ) : null}
            </fieldset>
          ) : null}

          {remember ? (
            <fieldset
              data-testid="permission-remember-duration"
              className="space-y-2 rounded border border-border bg-bg-muted/50 p-2"
            >
              <legend className="px-1 text-xs text-text-secondary">
                {t('permission.remember_duration.legend')}
              </legend>
              <label className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer select-none">
                <input
                  type="radio"
                  name="permission-remember-duration"
                  data-testid="permission-remember-duration-permanent"
                  checked={rememberDuration === 'permanent'}
                  onChange={() => setRememberDuration('permanent')}
                  className="w-3.5 h-3.5 accent-primary"
                />
                <span>{t('permission.remember_duration.permanent')}</span>
              </label>
              <label className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer select-none">
                <input
                  type="radio"
                  name="permission-remember-duration"
                  data-testid="permission-remember-duration-session"
                  checked={rememberDuration === 'session'}
                  onChange={() => setRememberDuration('session')}
                  className="w-3.5 h-3.5 accent-primary"
                />
                <span>{t('permission.remember_duration.session')}</span>
              </label>
            </fieldset>
          ) : null}

          {/* 对标 ZCode freeText：拒绝反馈输入框——点拒绝展开，模型据此调整方案 */}
          {denyExpanded && (
            <div data-testid="permission-deny-feedback">
              <textarea
                data-testid="permission-deny-reason"
                value={denyReason}
                onChange={(e) => setDenyReason(e.target.value)}
                maxLength={500}
                rows={2}
                placeholder={t('permission.deny_reason.placeholder')}
                className="w-full text-xs rounded border border-border bg-bg p-2 focus:border-primary focus:outline-none placeholder:text-muted resize-none"
              />
              <p className="text-ui-xs text-muted">{t('permission.deny_reason.hint')}</p>
            </div>
          )}

          <div className="flex justify-between gap-2 pt-1">
            {/* Phase 3.3: "项目级允许"按钮 —— 仅当有 target_path 且有活跃工作区时显示 */}
            {currentRequest.target_path && workspacePath ? (
              <button
                type="button"
                data-testid="permission-project-allow"
                disabled={submitting}
                onClick={() => void handleProjectAllow()}
                className="px-3 py-1.5 text-xs border border-primary/40 text-primary rounded hover:bg-primary/10 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                title={t('permission.project_allow.tooltip')}
              >
                {t('permission.project_allow.button')}
              </button>
            ) : (
              <span /> // 占位，保持右侧按钮对齐
            )}
            <div className="flex gap-2">
              <button
                type="button"
                data-testid="permission-deny"
                title={t('permission.shortcut.deny')}
                disabled={submitting}
                onClick={() => {
                  // 对标 ZCode freeText：拒绝先展开反馈输入框；已展开时
                  // 再次点击 = 带反馈（可空）提交拒绝。
                  if (!denyExpanded) {
                    setDenyExpanded(true);
                    return;
                  }
                  void answer(false, denyReason.trim().slice(0, 500));
                }}
                className="px-3 py-1.5 text-xs border border-border rounded text-text-secondary hover:text-text hover:bg-bg-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {denyExpanded ? t('permission.deny_confirm') : t('permission.deny')}
                <kbd className="ml-1.5 text-ui-2xs opacity-70" aria-hidden="true">
                  Esc
                </kbd>
              </button>
              <button
                type="button"
                data-testid="permission-approve"
                title={t('permission.shortcut.approve')}
                disabled={submitting}
                onClick={() => void answer(true)}
                className="px-3 py-1.5 text-xs bg-primary text-text-inverse rounded hover:bg-primary-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {t('permission.approve')}
                <kbd className="ml-1.5 text-ui-2xs opacity-70" aria-hidden="true">
                  ⌘/Ctrl+↵
                </kbd>
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
