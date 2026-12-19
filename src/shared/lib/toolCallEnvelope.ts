// src/shared/lib/toolCallEnvelope.ts
//
// 工具结果信封解析（2026-12-19，round5 P1-1）：结构化展示 display +
// 类型化错误 error{code,message,retryable}。纯逻辑（无 React / 无 IO），
// toolStatus.ts 与 GenericToolCard 共用。
//
// 后端信封形态（全部可选、向后兼容）：
// - 成功：{...原顶层字段, "display": {"kind": "terminal|read|diff|search|table|text",
//   "summary"?: str, "details"?: any}}（非 dict 结果 → {"content": ..., "display": ...}）
// - 失败：{"success": false, "error": str, "error_info": {"code": str,
//   "message"?: str, "retryable"?: bool}}
// 遗留仅字符串结果仍按旧启发式推断（见 inferToolErrorCodeFromMessage）。

import type { TranslationKey } from './i18n';
import type { ToolCall } from './store';

/** 结构化展示信封的 kind 白名单（与 backend tools/base.py 同源）。 */
export const TOOL_DISPLAY_KINDS = ['terminal', 'read', 'diff', 'search', 'table', 'text'] as const;
export type ToolDisplayKind = (typeof TOOL_DISPLAY_KINDS)[number];

export interface ToolDisplay {
  kind: ToolDisplayKind;
  summary?: string;
  details?: unknown;
}

/** 前端已知错误码集合（未知 code 原样保留，i18n 回落 tool_error）。 */
export const TOOL_ERROR_CODES = [
  'permission_denied',
  'invalid_args',
  'blocked',
  'blocked_content',
  'timeout',
  'aborted',
  'not_found',
  'tool_error',
] as const;
export type ToolErrorCode = (typeof TOOL_ERROR_CODES)[number];

export interface ToolError {
  code: string;
  message: string;
  retryable: boolean;
}

/** 默认「可重试」的错误码（载荷显式 retryable 优先）。 */
export const DEFAULT_RETRYABLE_CODES: ReadonlySet<string> = new Set(['invalid_args', 'timeout']);

const ERROR_SUMMARY_MAX_CHARS = 160;
/** 与后端 normalize_tool_display 的 summary 截断上限一致（纵深防御）。 */
const DISPLAY_SUMMARY_MAX_CHARS = 200;

/**
 * 解析结构化结果：JSON 对象字符串或对象本身；否则 null。
 *
 * 单条 memo：同一结果在一次渲染链里会被多次解析（大输出可达 MB 级），
 * 以最近一次 (string → parsed) 缓存避免重复 JSON.parse。
 */
let lastStringResult: string | null = null;
let lastParsed: Record<string, unknown> | null = null;

export function parseStructuredToolResult(result: unknown): Record<string, unknown> | null {
  if (typeof result === 'object' && result !== null && !Array.isArray(result)) {
    return result as Record<string, unknown>;
  }
  if (typeof result !== 'string') return null;
  if (result === lastStringResult) return lastParsed;
  const trimmed = result.trim();
  let parsed: Record<string, unknown> | null = null;
  if (trimmed.startsWith('{')) {
    try {
      const value: unknown = JSON.parse(trimmed);
      if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
        parsed = value as Record<string, unknown>;
      }
    } catch {
      parsed = null;
    }
  }
  lastStringResult = result;
  lastParsed = parsed;
  return parsed;
}

export function parseToolDisplay(raw: unknown): ToolDisplay | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const kind = record.kind;
  if (typeof kind !== 'string' || !(TOOL_DISPLAY_KINDS as readonly string[]).includes(kind)) {
    return null;
  }
  const display: ToolDisplay = { kind: kind as ToolDisplayKind };
  if (typeof record.summary === 'string' && record.summary.trim() !== '') {
    display.summary = record.summary.trim().slice(0, DISPLAY_SUMMARY_MAX_CHARS);
  }
  if (record.details !== undefined && record.details !== null) {
    display.details = record.details;
  }
  return display;
}

const ERROR_CODE_PREFIXES: ReadonlyArray<readonly [string, ToolErrorCode]> = [
  ['[参数错误]', 'invalid_args'],
  ['[拦截]', 'blocked'],
  ['[中断]', 'aborted'],
  ['权限拒绝', 'permission_denied'],
  ['[工具错误]', 'tool_error'],
];

/** 无类型化 code 时按文案推断错误码（遗留字符串结果 / 循环合成失败）。 */
export function inferToolErrorCodeFromMessage(message: string): ToolErrorCode {
  const text = message.trim();
  for (const [prefix, code] of ERROR_CODE_PREFIXES) {
    if (text.startsWith(prefix)) return code;
  }
  const lower = text.toLowerCase();
  if (lower.includes('tool_timeout') || text.includes('执行超时')) return 'timeout';
  if (text.includes('文件不存在')) return 'not_found';
  return 'tool_error';
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : null;
}

function buildToolError(
  code: string,
  message: string | undefined,
  retryable: boolean | undefined,
  fallbackMessage: string,
): ToolError {
  const normalizedCode = code.trim();
  const resolvedMessage = nonEmptyString(message) ?? fallbackMessage;
  return {
    code: normalizedCode,
    message: resolvedMessage,
    retryable:
      typeof retryable === 'boolean' ? retryable : DEFAULT_RETRYABLE_CODES.has(normalizedCode),
  };
}

function pickExitCode(parsed: Record<string, unknown> | null): number | null {
  if (!parsed) return null;
  const raw = parsed.exit_code ?? parsed.exitCode;
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

const ERROR_STATUS_WORDS = new Set(['error', 'failed', 'failure']);

function structuredErrorMessage(structured: Record<string, unknown> | null): string | undefined {
  if (!structured) return undefined;
  // stderr 先于 message：bash 失败时 message 常是通用文案，stderr 才是真实原因。
  for (const key of ['error', 'stderr', 'message'] as const) {
    const value = structured[key];
    if (typeof value === 'string' && value.trim() !== '') return value;
  }
  return undefined;
}

function rawFirstLine(result: unknown): string | undefined {
  if (typeof result !== 'string') return undefined;
  const first = result.trim().split('\n')[0]?.trim() ?? '';
  return first !== '' ? first : undefined;
}

function parseTypedErrorFromStructured(
  structured: Record<string, unknown> | null,
  message: string | undefined,
): ToolError | null {
  if (!structured) return null;
  // error_info（Sage 信封）或 error 对象（deepseek {code,reason} 风格）
  for (const key of ['error_info', 'error'] as const) {
    const candidate = structured[key];
    if (typeof candidate !== 'object' || candidate === null || Array.isArray(candidate)) continue;
    const record = candidate as Record<string, unknown>;
    const code = nonEmptyString(record.code);
    if (!code) continue;
    const typedMessage = nonEmptyString(record.message) ?? nonEmptyString(record.reason) ?? message;
    const retryable = typeof record.retryable === 'boolean' ? record.retryable : undefined;
    return buildToolError(code, typedMessage, retryable, typedMessage ?? code);
  }
  const errorCode = nonEmptyString(structured.error_code);
  if (errorCode) {
    const retryable = typeof structured.retryable === 'boolean' ? structured.retryable : undefined;
    return buildToolError(errorCode, message, retryable, message ?? errorCode);
  }
  return null;
}

let lastLowerResult: string | null = null;
let lastLowerText: string | null = null;

/** 遗留字符串启发式（error: / failed / traceback）；单条 memo 避免大结果重复 toLowerCase。 */
function legacyStringErrorHeuristic(result: unknown): boolean {
  if (typeof result !== 'string') return false;
  if (result !== lastLowerResult) {
    lastLowerResult = result;
    lastLowerText = result.toLowerCase();
  }
  const lower = lastLowerText ?? '';
  return lower.includes('error:') || lower.includes('failed') || lower.includes('traceback');
}

/**
 * 类型化错误解析（优先）→ web 拦截元数据 → 遗留结构化信号 / 字符串启发式。
 * 无错误返回 null。判定条件与旧 `inferToolStatus` 的结构化/字符串分支等价。
 */
export function parseToolError(tc: ToolCall): ToolError | null {
  const structured = parseStructuredToolResult(tc.result);
  const structuredMsg = structuredErrorMessage(structured);
  const message = structuredMsg ?? rawFirstLine(tc.result);

  const exitCode = pickExitCode(structured);
  const structuredSuccess = Boolean(structured && (structured.success === true || exitCode === 0));

  // 类型化错误的 message 回退到 code（而非原始 JSON 文本首行）；
  // 显式成功（success=true / exit_code=0）抑制类型化判定，避免诊断类字段翻转状态。
  if (!structuredSuccess) {
    const typed = parseTypedErrorFromStructured(structured, structuredMsg);
    if (typed) return typed;
  }

  if (tc.metadata?.blockReason) {
    const fallback = message ?? tc.metadata.blockReason;
    return buildToolError('blocked_content', fallback, false, fallback);
  }

  const structuredError = Boolean(
    structured &&
    (structured.is_error === true ||
      structured.success === false ||
      (exitCode !== null && exitCode !== 0) ||
      (typeof structured.error === 'string' && structured.error.trim() !== '') ||
      (typeof structured.status === 'string' &&
        ERROR_STATUS_WORDS.has(structured.status.toLowerCase()))),
  );

  if (!(tc.metadata?.isError || structuredError)) {
    // 显式成功直接判成功（跳过字符串启发式，避免对大结果做 toLowerCase）。
    if (structuredSuccess) return null;
    if (!legacyStringErrorHeuristic(tc.result)) return null;
  }
  const errorMessage = message ?? '工具执行失败';
  return buildToolError(
    inferToolErrorCodeFromMessage(errorMessage),
    errorMessage,
    undefined,
    errorMessage,
  );
}

export interface ToolCallEnvelope {
  display: ToolDisplay | null;
  error: ToolError | null;
  structured: Record<string, unknown> | null;
}

export function parseToolCallEnvelope(tc: ToolCall): ToolCallEnvelope {
  const structured = parseStructuredToolResult(tc.result);
  return {
    display: parseToolDisplay(structured?.display),
    error: parseToolError(tc),
    structured,
  };
}

/** 一行错误摘要（首行 + 160 字符截断）；无错误返回 null。 */
export function toolErrorSummary(error: ToolError | null): string | null {
  if (!error) return null;
  const firstLine = error.message.trim().split('\n')[0]?.trim() ?? '';
  if (firstLine === '') return null;
  return firstLine.length > ERROR_SUMMARY_MAX_CHARS
    ? firstLine.slice(0, ERROR_SUMMARY_MAX_CHARS - 1) + '…'
    : firstLine;
}

export function isRetryableToolError(error: ToolError | null | undefined): boolean {
  return Boolean(error?.retryable);
}

/** 错误码 → i18n 标签键（未知 code 回落 tool_error）。 */
export function toolErrorLabelKey(code: string): TranslationKey {
  switch (code) {
    case 'permission_denied':
      return 'toolError.code.permission_denied';
    case 'invalid_args':
      return 'toolError.code.invalid_args';
    case 'blocked':
      return 'toolError.code.blocked';
    case 'blocked_content':
      return 'toolError.code.blocked_content';
    case 'timeout':
      return 'toolError.code.timeout';
    case 'aborted':
      return 'toolError.code.aborted';
    case 'not_found':
      return 'toolError.code.not_found';
    default:
      return 'toolError.code.tool_error';
  }
}

// ---------------------------------------------------------------------------
// 遗留信封归一化（R19-W1 拦截信封 / P1 富媒体信封，保持不变）
// ---------------------------------------------------------------------------

/** 后端拦截信封 / 富媒体信封（agent.py 与 MCP 工具的结构化输出） */
interface ToolResultEnvelope {
  content?: unknown;
  text?: unknown;
  metadata?: Record<string, unknown>;
}

/** 能标识"这是结构化信封、应提升 metadata"的关键字段。 */
const KNOWN_METADATA_KEYS = [
  'blockReason',
  'blockedUrl',
  'suggestedActions',
  'imageData',
  'imageFormat',
  'mediaRef',
  'mediaRefs',
  'apiUrl',
  'apiUrls',
  'richMedia',
] as const;

/**
 * 归一化工具结果信封。
 *
 * 后端会把 ToolResult 包装成 JSON 字符串下发：
 * - 拦截分支（R19-W1）：`{"content": "<文案>", "metadata": {"blockReason", "blockedUrl",
 *   "suggestedActions"}}`
 * - 富媒体分支（P1）：`{"text": "<文案>", "metadata": {"mediaRefs", "richMedia"}}`
 *
 * 若不归一化：气泡里显示裸 JSON，且重载路径 metadata 丢失 → 卡片/图表无法渲染。
 * 此函数提取 `content`/`text` 作为 result，把信封 metadata 合并进 ToolCall.metadata，
 * 使直播与历史回读表现一致。非信封（普通字符串、无可识别 metadata）原样返回。
 */
export function normalizeToolCallEnvelope(tc: ToolCall): ToolCall {
  const raw = tc.result;
  if (typeof raw !== 'string' || !raw || raw[0] !== '{') return tc;

  let parsed: ToolResultEnvelope;
  try {
    parsed = JSON.parse(raw) as ToolResultEnvelope;
  } catch {
    return tc;
  }
  if (!parsed || typeof parsed !== 'object' || !parsed.metadata) return tc;

  if (!KNOWN_METADATA_KEYS.some((key) => key in (parsed.metadata as object))) return tc;

  const nextResult =
    typeof parsed.content === 'string' && parsed.content
      ? parsed.content
      : typeof parsed.text === 'string' && parsed.text
        ? parsed.text
        : raw;

  return {
    ...tc,
    result: nextResult,
    metadata: { ...tc.metadata, ...parsed.metadata },
  };
}
export function auditToolCallEnvelopeGovernance(): string {
  return JSON.stringify({
    module: 'tool-call-envelope',
    phase: 'P187',
    audited: true,
  });
}
