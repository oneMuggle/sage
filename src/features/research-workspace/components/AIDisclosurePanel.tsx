/**
 * AI 使用声明面板（定稿阶段）：按目标 venue 的披露政策，用会话 + 流水线产物里
 * 实际发生的 AI 使用记录确定性渲染一份声明草稿（不调 LLM）。
 *
 * - venue 下拉（GET /research-writing/ai-disclosure/venues）+ 可选工具名输入
 * - 「生成 AI 使用声明」→ POST /research-writing/sessions/{id}/ai-disclosure
 * - 展示声明正文 / 已检测到的 AI 使用 / 建议放置位置 / 必需要素 / 作者规则 / 政策快照
 * - 「复制声明」写入剪贴板；在途请求按请求序号守卫（切会话不串结果）
 */

import { useEffect, useRef, useState } from 'react';

import {
  researchWritingApi,
  type AIDisclosureResult,
  type AIDisclosureVenue,
} from '../../../shared/api/researchWritingApi';

const FALLBACK_VENUE: AIDisclosureVenue = {
  key: 'generic',
  name: '通用（未指定期刊）',
  language: 'en',
  placement: '',
};

interface AIDisclosurePanelProps {
  sessionId: string;
  disabled?: boolean;
}

export function AIDisclosurePanel({ sessionId, disabled }: AIDisclosurePanelProps) {
  const [venues, setVenues] = useState<AIDisclosureVenue[]>([]);
  const [venue, setVenue] = useState('generic');
  const [toolName, setToolName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AIDisclosureResult | null>(null);
  const [copied, setCopied] = useState(false);
  const requestSeqRef = useRef(0);

  useEffect(() => {
    let cancelled = false;
    researchWritingApi
      .listAIDisclosureVenues()
      .then((list) => {
        if (!cancelled && Array.isArray(list) && list.length > 0) {
          setVenues(list);
        }
      })
      .catch(() => {
        /* venue 列表加载失败时仍可按默认 key 生成 */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 切换会话时清空陈旧声明 / 错误，并作废在途请求（避免旧会话迟到响应覆盖新会话）。
  useEffect(() => {
    requestSeqRef.current += 1;
    setResult(null);
    setError(null);
    setCopied(false);
    setBusy(false);
  }, [sessionId]);

  const generate = async () => {
    if (busy || disabled) return;
    const seq = (requestSeqRef.current += 1);
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      const trimmed = toolName.trim();
      const next = trimmed
        ? await researchWritingApi.generateAIDisclosure(sessionId, venue, trimmed)
        : await researchWritingApi.generateAIDisclosure(sessionId, venue);
      if (requestSeqRef.current === seq) {
        setResult(next);
      }
    } catch (err) {
      if (requestSeqRef.current === seq) {
        setResult(null);
        setError(err instanceof Error ? err.message : '生成 AI 使用声明失败');
      }
    } finally {
      if (requestSeqRef.current === seq) {
        setBusy(false);
      }
    }
  };

  const copy = async () => {
    if (!result) return;
    if (!navigator.clipboard?.writeText) {
      setError('当前环境不支持剪贴板，请手动选择声明文本复制');
      return;
    }
    try {
      await navigator.clipboard.writeText(result.statement);
      setCopied(true);
      setError(null);
    } catch {
      setError('复制失败，请手动选择声明文本复制');
    }
  };

  const options = venues.length > 0 ? venues : [FALLBACK_VENUE];

  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="flex items-center gap-2">
        <span className="text-xs font-medium text-text">AI 使用声明</span>
        <select
          aria-label="目标期刊 / 会议"
          className="ml-auto min-w-0 max-w-[11rem] rounded border border-border bg-bg px-2 py-1 text-xs text-text disabled:opacity-50"
          value={venue}
          onChange={(event) => setVenue(event.target.value)}
          disabled={busy || disabled}
        >
          {options.map((item) => (
            <option key={item.key} value={item.key}>
              {item.name}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void generate()}
          disabled={busy || disabled}
        >
          {busy ? '生成中...' : '生成 AI 使用声明'}
        </button>
      </div>
      <input
        type="text"
        aria-label="AI 工具名称（可选）"
        className="mt-2 w-full rounded border border-border bg-bg px-2 py-1 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
        placeholder="工具名称（可选，默认 Sage）"
        value={toolName}
        onChange={(event) => setToolName(event.target.value)}
        disabled={busy || disabled}
      />
      {!result && !error && (
        <p className="mt-1 text-xs text-text-muted">
          按所选期刊 / 会议的披露政策，用本流水线实际发生的 AI 使用记录生成声明草稿（确定性，不调
          LLM）；正文仅为草稿，请按下方必需要素清单核对补全后使用。
        </p>
      )}
      {error && <p className="mt-2 text-xs text-error">{error}</p>}
      {result && (
        <div className="mt-2 space-y-2">
          <pre className="whitespace-pre-wrap rounded border border-border bg-bg p-2 text-xs text-text">
            {result.statement}
          </pre>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              className="rounded border border-border px-2 py-0.5 text-xs text-text hover:bg-bg-hover"
              onClick={() => void copy()}
            >
              {copied ? '已复制' : '复制声明'}
            </button>
            {result.uses.map((use) => (
              <span
                key={use.key}
                className="rounded bg-bg-hover px-1.5 py-0.5 text-xs text-text-muted"
              >
                {use.label}
              </span>
            ))}
          </div>
          <p className="text-xs text-text-muted">建议放置位置：{result.placement}</p>
          <div className="space-y-0.5 text-xs text-text-muted">
            <p>必需要素：{result.required_elements.join('；')}</p>
            <p>作者规则：{result.authorship_rule}</p>
            {result.policy_note && <p>{result.policy_note}</p>}
            <p>
              政策快照：{result.access_date || '—'}
              {result.source_url ? ` · ${result.source_url}` : ''}
              （投稿前请对照期刊最新要求核对）
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
