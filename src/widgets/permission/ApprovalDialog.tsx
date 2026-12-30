/**
 * ApprovalDialog — 工具审批全局浮动兜底卡（2026-12-26 由全屏模态降级）。
 *
 * 呈现分层（与 QuestionDialog / QuestionDock 同构）：
 *   - Chat 页：审批由 composer 上方的 ApprovalDock（非模态）渲染；本组件
 *     通过 permissionState.dockSessionId 让位，避免双显。
 *   - 非 Chat 页面 / Dock 未挂载：右下角非模态浮动卡兜底 —— 无遮罩、
 *     不抢焦点（对齐 deepseek-harness ApprovalPanel 的 composer 接管哲学）。
 *
 * 提交语义不变：允许/拒绝 → invoke('permissions_answer', …) → 无论成败
 * resolve() 全清（ok=false 说明后端 gate 已自行超时 fail-closed，挂着只会
 * 误导用户；invoke 抛错同理）。错误通过 sonner toast 暴露。
 *
 * OS 通知（notifyApproval）在本组件 effect 触发（全局挂载），Dock 不重复发；
 * 即使浮动卡让位给 Dock，通知照常触发。
 */
import { useEffect } from 'react';

import { usePermissionState } from '../../entities/permission/permissionState';

import { ApprovalForm } from './ApprovalForm';

export function ApprovalDialog() {
  const currentRequest = usePermissionState((s) => s.currentRequest);
  const dockSessionId = usePermissionState((s) => s.dockSessionId);
  const requestId = currentRequest?.request_id ?? null;

  // live-events P1 附带 (2026-09-07): 审批等待 OS 通知 —— 用户不在窗口前
  // 时（尤其编排子代理并行跑批）permission_request 不再被错过。每个
  // request 只通知一次; 非 Electron / 不支持平台静默跳过。
  useEffect(() => {
    if (!currentRequest) return;
    // P0-2 (2026-12-30): 窗口已聚焦时用户就在屏前（Dock/横幅可见），
    // 不再发 OS 通知 —— 只对「不在窗口前」的场景通知，避免打扰。
    if (typeof document !== 'undefined' && document.hasFocus()) return;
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
  // Chat 页 ApprovalDock 正渲染同一会话的审批 → 浮动卡让位（避免双显）
  if (dockSessionId != null && (currentRequest.session_id ?? null) === dockSessionId) {
    return null;
  }
  return (
    <ApprovalForm
      request={currentRequest}
      escapeBehavior="deny"
      outerClassName="fixed bottom-4 right-4 z-50 w-full max-w-2xl"
      cardClassName="bg-surface border border-border rounded-lg p-4 shadow-xl"
      testId="permission-approval-dialog"
      role="dialog"
    />
  );
}
