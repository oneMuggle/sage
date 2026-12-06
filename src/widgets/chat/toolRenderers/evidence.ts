/**
 * 工具结果证据摘要（2026-12-06，工具卡展示重构 M1）。
 *
 * 后端工具结果是结构化 JSON（bash：`exit_code/stdout/stderr/truncated`、
 * read_file：`total_lines/content/truncated` 等），此前卡片原样展示 JSON。
 * 本模块按 tool family 生成有信息量的预览行：
 * - shell：运行中取尾部 8 行；失败取 stderr 尾部 6 行；成功取头 3 + 尾 3；
 * - read：总行数徽章 + 内容头部 4 行 + 截断提示；
 * - search：结果条数徽章 + 预览；
 * - edit：`- old` / `+ new` 行级预览；
 * - generic：结果头 3 + 尾 3，省略处标记。
 * 纯函数，不触网络/文件。
 */
import type { ToolCall } from '../../../shared/lib/store';

import { parseStructuredResult, type ToolStatus } from './toolStatus';

export type ToolFamily = 'shell' | 'read' | 'search' | 'edit' | 'generic';

export type ToolEvidenceLineKind = 'stdout' | 'stderr' | 'content' | 'add' | 'remove' | 'plain';

export interface ToolEvidenceLine {
  text: string;
  kind: ToolEvidenceLineKind;
}

export interface ToolEvidence {
  family: ToolFamily;
  /** 折叠行右侧徽章（如 `exit 1` / `12 行` / `5 条结果`）。 */
  badge: string | null;
  /** 结构化退出码（shell family）。 */
  exitCode: number | null;
  /** 预览行（已按状态裁剪）。 */
  lines: ToolEvidenceLine[];
  /** 预览中省略的行数。 */
  omittedLines: number;
  /** 结构化结果声明截断（bash/read_file 的 truncated 字段）。 */
  truncated: boolean;
}

export const SHELL_RUNNING_TAIL_LINES = 8;
export const SHELL_FAILED_TAIL_LINES = 6;
export const SHELL_SUCCESS_HEAD_LINES = 3;
export const SHELL_SUCCESS_TAIL_LINES = 3;
export const READ_PREVIEW_LINES = 4;
export const SEARCH_PREVIEW_LINES = 3;
export const EDIT_DIFF_MAX_LINES = 6;
export const EDIT_DIFF_LINE_MAX_CHARS = 120;
export const GENERIC_HEAD_LINES = 3;
export const GENERIC_TAIL_LINES = 3;
export const EVIDENCE_LINE_MAX_CHARS = 300;

const SHELL_TOOLS = new Set(['bash', 'terminal', 'run_shell']);
const READ_TOOLS = new Set(['read_file', 'file_summary']);
const SEARCH_TOOLS = new Set(['codebase_search', 'web_search', 'search_web']);
const EDIT_TOOLS = new Set(['write_file', 'edit_file', 'apply_patch']);

function splitLines(text: string): string[] {
  if (text === '') return [];
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  // 去掉尾随换行产生的空行，避免 omitted 计数偏大 1。
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop();
  return lines;
}

function truncateLine(text: string, max: number): string {
  return text.length > max ? text.slice(0, max - 1) + '…' : text;
}

function makeLine(text: string, kind: ToolEvidenceLineKind): ToolEvidenceLine {
  return { text: truncateLine(text, EVIDENCE_LINE_MAX_CHARS), kind };
}

function pickTail(
  text: string,
  limit: number,
  kind: ToolEvidenceLineKind,
): { lines: ToolEvidenceLine[]; omittedLines: number } {
  const lines = splitLines(text);
  const omittedLines = Math.max(0, lines.length - limit);
  return {
    lines: lines.slice(-limit).map((line) => makeLine(line, kind)),
    omittedLines,
  };
}

function pickHeadTail(
  text: string,
  head: number,
  tail: number,
  kind: ToolEvidenceLineKind,
): { lines: ToolEvidenceLine[]; omittedLines: number } {
  const lines = splitLines(text);
  const omittedLines = Math.max(0, lines.length - head - tail);
  // slice(-0) === slice(0) 会返回整组 —— tail=0 时必须取空尾段。
  const tailSlice = tail > 0 ? lines.slice(-tail) : [];
  const picked = omittedLines > 0 ? [...lines.slice(0, head), ...tailSlice] : lines;
  return {
    lines: picked.map((line) => makeLine(line, kind)),
    omittedLines,
  };
}

function pickExitCode(parsed: Record<string, unknown> | null): number | null {
  if (!parsed) return null;
  const raw = parsed.exit_code ?? parsed.exitCode;
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

function readString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function buildShellEvidence(tc: ToolCall, status: ToolStatus): ToolEvidence {
  const parsed = parseStructuredResult(tc.result);
  const stdout = readString(parsed?.stdout);
  const stderr = readString(parsed?.stderr);
  const raw = readString(tc.result);
  const exitCode = pickExitCode(parsed);
  const truncated = parsed?.truncated === true;
  const failed = status === 'error' || (exitCode !== null && exitCode !== 0);

  let feed: string;
  let kind: ToolEvidenceLineKind;
  let picked: { lines: ToolEvidenceLine[]; omittedLines: number };
  if (status === 'running') {
    // 结构化解析成功时绝不回退到 raw（raw 是 JSON 外壳，不是输出）。
    feed = parsed ? stdout || stderr : raw;
    kind = 'stdout';
    picked = pickTail(feed, SHELL_RUNNING_TAIL_LINES, kind);
  } else if (failed) {
    feed = parsed ? stderr || stdout : raw;
    kind = parsed && stderr.trim() !== '' ? 'stderr' : 'stdout';
    picked = pickTail(feed, SHELL_FAILED_TAIL_LINES, kind);
  } else {
    feed = parsed ? stdout : raw;
    kind = 'stdout';
    picked = pickHeadTail(feed, SHELL_SUCCESS_HEAD_LINES, SHELL_SUCCESS_TAIL_LINES, kind);
  }

  return {
    family: 'shell',
    badge: exitCode !== null ? `exit ${exitCode}` : null,
    exitCode,
    lines: picked.lines,
    omittedLines: picked.omittedLines,
    truncated,
  };
}

function buildReadEvidence(tc: ToolCall, status: ToolStatus): ToolEvidence {
  const parsed = parseStructuredResult(tc.result);
  if (!parsed) return buildGenericEvidence(tc, status);
  const content = readString(parsed.content);
  const totalLines =
    typeof parsed.total_lines === 'number' && Number.isFinite(parsed.total_lines)
      ? parsed.total_lines
      : null;
  const contentLines = splitLines(content);
  const omittedLines = Math.max(0, contentLines.length - READ_PREVIEW_LINES);
  return {
    family: 'read',
    badge: totalLines !== null ? `${totalLines} 行` : null,
    exitCode: null,
    lines: contentLines.slice(0, READ_PREVIEW_LINES).map((line) => makeLine(line, 'content')),
    omittedLines,
    truncated: parsed.truncated === true,
  };
}

function countSearchResults(parsed: Record<string, unknown> | null, raw: string): number | null {
  if (parsed) {
    for (const key of ['results', 'matches', 'items', 'hits']) {
      const value = parsed[key];
      if (Array.isArray(value)) return value.length;
    }
  }
  const match = raw.match(/(\d+)\s+(?:results?|matches?)/i);
  return match ? Number.parseInt(match[1], 10) : null;
}

function buildSearchEvidence(tc: ToolCall, _status: ToolStatus): ToolEvidence {
  const parsed = parseStructuredResult(tc.result);
  const raw = readString(tc.result);
  const count = countSearchResults(parsed, raw);
  const picked = pickHeadTail(raw, SEARCH_PREVIEW_LINES, 0, parsed ? 'content' : 'plain');
  return {
    family: 'search',
    badge: count !== null ? `${count} 条结果` : null,
    exitCode: null,
    lines: picked.lines,
    omittedLines: picked.omittedLines,
    truncated: false,
  };
}

function buildEditEvidence(tc: ToolCall, _status: ToolStatus): ToolEvidence {
  if (tc.name === 'edit_file') {
    const oldText = readString(tc.args.old_string);
    const newText = readString(tc.args.new_string);
    const allOldLines = splitLines(oldText);
    const allNewLines = splitLines(newText);
    const oldLines = allOldLines.slice(0, EDIT_DIFF_MAX_LINES);
    const newLines = allNewLines.slice(0, EDIT_DIFF_MAX_LINES);
    const lines: ToolEvidenceLine[] = [];
    for (const line of oldLines) {
      lines.push(makeLine(`- ${truncateLine(line, EDIT_DIFF_LINE_MAX_CHARS)}`, 'remove'));
    }
    for (const line of newLines) {
      lines.push(makeLine(`+ ${truncateLine(line, EDIT_DIFF_LINE_MAX_CHARS)}`, 'add'));
    }
    const omitted =
      Math.max(0, allOldLines.length - EDIT_DIFF_MAX_LINES) +
      Math.max(0, allNewLines.length - EDIT_DIFF_MAX_LINES);
    return {
      family: 'edit',
      // 徽章用真实行数（不是预览裁剪后的行数）。
      badge: `+${allNewLines.length} −${allOldLines.length}`,
      exitCode: null,
      lines,
      omittedLines: omitted,
      truncated: false,
    };
  }

  if (tc.name === 'apply_patch') {
    const patches = Array.isArray(tc.args.patches) ? tc.args.patches : [];
    return {
      family: 'edit',
      badge: `${patches.length} 个文件`,
      exitCode: null,
      lines: [],
      omittedLines: 0,
      truncated: false,
    };
  }

  const content = readString(tc.args.content);
  const contentLines = splitLines(content);
  return {
    family: 'edit',
    badge: contentLines.length > 0 ? `${contentLines.length} 行` : null,
    exitCode: null,
    lines: contentLines.slice(0, GENERIC_HEAD_LINES).map((line) => makeLine(line, 'content')),
    omittedLines: Math.max(0, contentLines.length - GENERIC_HEAD_LINES),
    truncated: false,
  };
}

function buildGenericEvidence(tc: ToolCall, _status: ToolStatus): ToolEvidence {
  // 兼容后端历史 bug：result 可能是 dict（非字符串）——按 JSON 序列化预览
  // （与旧 ToolCallResult 的 typeof 守卫行为一致，避免 React #31）。
  const raw =
    typeof tc.result === 'string'
      ? tc.result
      : tc.result !== undefined && tc.result !== null
        ? JSON.stringify(tc.result, null, 2)
        : '';
  const picked = pickHeadTail(raw, GENERIC_HEAD_LINES, GENERIC_TAIL_LINES, 'plain');
  return {
    family: 'generic',
    badge: null,
    exitCode: null,
    lines: picked.lines,
    omittedLines: picked.omittedLines,
    truncated: raw.length > 2000,
  };
}

/** 按工具族构造证据摘要；未知工具走 generic。 */
export function buildToolEvidence(tc: ToolCall, status: ToolStatus): ToolEvidence {
  if (SHELL_TOOLS.has(tc.name)) return buildShellEvidence(tc, status);
  if (READ_TOOLS.has(tc.name)) return buildReadEvidence(tc, status);
  if (SEARCH_TOOLS.has(tc.name)) return buildSearchEvidence(tc, status);
  if (EDIT_TOOLS.has(tc.name)) return buildEditEvidence(tc, status);
  return buildGenericEvidence(tc, status);
}
