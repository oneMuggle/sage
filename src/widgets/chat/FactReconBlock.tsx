/**
 * `FactReconBlock` — 「事实侦察」可折叠区块（2026-11-27）。
 *
 * 背景：此前事实侦察只以三行滚动文本混在规划时间线里，用户无法核对
 * 侦察到的事实是否正确、完整。本块把侦察结果提升为独立区块：
 *
 * - 折叠头：`事实侦察 · N 条事实 · 12.3s`（参考 Claude Code「Thought for 8s」
 *   与 Perplexity 的 Steps 手风琴）；
 * - 展开体：逐条列出事实正文（**完整换行显示，不截断**）+ 来源 chip，
 *   用户可逐条核对；
 * - 二级折叠：`侦察过程（N）` —— 思考 / 工具调用 / 结果的过程轨迹
 *   （参考 ChatGPT Deep Research 的 activity steps）。
 *
 * 数据源优先级：实时 store（scout 阶段 facts + lines）> 落库回读的
 * `client_meta.scout_facts`（刷新会话后仍可见）。
 */
import { Brain, ChevronDown, Eye, FileText, Globe, Link2, ListChecks, Wrench } from 'lucide-react';
import { useEffect, useState, type ComponentType } from 'react';

import {
  selectSessionSlots,
  useChatStreamStore,
} from '../../features/send-message/chatStreamStore';
import type { PlanStageState } from '../../features/send-message/planProgress';
import type {
  ImpactBriefMeta,
  ScoutFact,
  ScoutFactSection,
  ScoutFactsMeta,
} from '../../shared/api/types/chatAndEventTypes';
import { FactLedgerPanel } from '../orchestration/FactLedgerPanel';

export interface FactReconBlockProps {
  sessionId: string | null | undefined;
  /** 当前气泡的消息 id —— 只有正在流式输出的那条气泡才吃实时数据。 */
  messageId?: string;
  /** 落库回读的事实清单（`message.client_meta.scout_facts`）。 */
  persistedFacts?: ScoutFactsMeta | null;
}

type SourceKind = 'file' | 'web' | 'memory' | 'tool' | 'other';

const SOURCE_ICONS: Record<SourceKind, ComponentType<{ className?: string }>> = {
  file: FileText,
  web: Globe,
  memory: Brain,
  tool: Wrench,
  other: Link2,
};

/** P2-Y：影响简报键的展示顺序与中文标签（与后端规范化键对齐）。 */
const IMPACT_BRIEF_LABELS: { key: keyof ImpactBriefMeta; label: string }[] = [
  { key: 'change_layer', label: '改动层级' },
  { key: 'objective', label: '目标' },
  { key: 'scope', label: '范围' },
  { key: 'out_of_scope', label: '范围外' },
  { key: 'state_owners', label: '状态归属' },
  { key: 'commit_sinks', label: '提交汇点' },
  { key: 'invariants', label: '不变量' },
  { key: 'affected_files', label: '受影响文件' },
  { key: 'affected_tests', label: '受影响测试' },
  { key: 'acceptance_criteria', label: '验收标准' },
  { key: 'unresolved_questions', label: '未决问题' },
  { key: 'notes', label: '其他记录' },
];

/**
 * 从来源文本推断来源类型 —— 侦察事实的来源标注是自由文本（后端解析自
 * 行尾的 "(source: X)"），这里按关键字归类，纯展示用途，判不准时落到 other。
 */
export function classifySource(source: string): SourceKind {
  const s = source.toLowerCase();
  if (/(https?:\/\/|www\.|web|网页|网站|internet)/.test(s)) return 'web';
  if (/(memory|记忆|memories|用户偏好|preference)/.test(s)) return 'memory';
  if (/(tool|工具|read_file|grep|search|browser)/.test(s)) return 'tool';
  if (/(\.py|\.ts|\.tsx|\.js|\.md|\.json|\.ya?ml|\.txt|\.csv|src\/|docs\/|\/)/.test(s)) {
    return 'file';
  }
  return 'other';
}

function SourceChip({ source }: { source: string }) {
  const kind = classifySource(source);
  const SourceIcon = SOURCE_ICONS[kind];
  return (
    <span
      data-testid="fact-recon-source"
      data-source-kind={kind}
      className="mt-0.5 inline-flex items-center gap-1 max-w-full px-1 py-0.5 rounded bg-bg-hover text-ui-2xs text-text-muted"
    >
      <SourceIcon className="w-3 h-3 shrink-0" aria-hidden="true" />
      <span className="break-words">来源：{source}</span>
    </span>
  );
}

function isScoutActive(stage: PlanStageState | undefined): boolean {
  if (!stage) return false;
  return stage.status === 'started' || stage.status === 'progress';
}

export function FactReconBlock({ sessionId, messageId, persistedFacts }: FactReconBlockProps) {
  const stages = useChatStreamStore((s) => selectSessionSlots(s, sessionId).planProgress);
  const streamingMessageId = useChatStreamStore(
    (s) => selectSessionSlots(s, sessionId).streaming?.messageId ?? null,
  );

  // 用户手动切换优先于自动展开策略（manual !== null ? manual : auto）。
  const [manualExpanded, setManualExpanded] = useState<boolean | null>(null);
  const [manualProcessExpanded, setManualProcessExpanded] = useState<boolean | null>(null);
  // 「事实账本」侧面板开关 —— 仅当本会话有 sessionId 时可打开
  // （ledger 以 sessionId 为 scope，没 sessionId 就无处可查）。
  const [ledgerOpen, setLedgerOpen] = useState(false);

  // 实时数据只挂在当前流式消息上 —— 否则每条历史气泡都会重复渲染。
  const isStreamingMessage = Boolean(messageId) && streamingMessageId === messageId;
  const liveStage = isStreamingMessage
    ? stages?.find((stage) => stage.stage === 'scout')
    : undefined;

  const liveFacts = liveStage?.facts ?? [];
  const persistedList = persistedFacts?.facts ?? [];
  // 实时优先；实时为空时回落落库清单。
  const facts: ScoutFact[] = liveFacts.length > 0 ? liveFacts : persistedList;
  // P1-4：结构化小节（有则按组渲染，平铺 facts 仅作回退）。
  const liveSections: ScoutFactSection[] = liveStage?.sections ?? [];
  const persistedSections: ScoutFactSection[] = persistedFacts?.sections ?? [];
  const sections = liveSections.length > 0 ? liveSections : persistedSections;
  const sectionFactCount = sections.reduce((sum, section) => sum + section.items.length, 0);
  // 分组视图渲染的是小节全量条目（后端不截断 sections）——计数与截断
  // 提示必须同口径，不能沿用被截断到 12 条的扁平 facts（评审 HIGH）。
  const grouped = sections.length > 0;
  const factCount = grouped
    ? sectionFactCount
    : liveFacts.length > 0
      ? liveFacts.length
      : persistedList.length;
  const truncated = grouped
    ? false
    : (liveStage?.factsTruncated ?? persistedFacts?.truncated ?? false);
  const processLines = liveStage?.lines ?? [];
  const elapsedMs = liveStage?.elapsedMs;
  const scoutActive = isScoutActive(liveStage);

  // P2-Y：影响简报（实时优先，回落落库 client_meta）。
  const impactBrief: ImpactBriefMeta | undefined =
    liveStage?.impactBrief ?? persistedFacts?.impact_brief;
  const briefEntries = impactBrief
    ? IMPACT_BRIEF_LABELS.flatMap(({ key, label }) => {
        const items = impactBrief[key];
        return items && items.length > 0 ? [{ key, label, items }] : [];
      })
    : [];

  // 2026-12-18：未检查负证据（UNKNOWN_NOT_CHECKED，实时优先回落落库）。
  const liveUnchecked = liveStage?.unchecked ?? [];
  const persistedUnchecked = persistedFacts?.unchecked ?? [];
  const unchecked = liveUnchecked.length > 0 ? liveUnchecked : persistedUnchecked;

  // 侦察一旦开始过就保持自动展开：facts 只在 DONE 事件才带出，若在 DONE
  // 瞬间自动收起，用户会看到"刚填满就收起"—— 与核对事实的目标相悖。
  // 落库态（刷新后回看）不触发自动展开，默认折叠。
  const [autoOpened, setAutoOpened] = useState(() => scoutActive);
  useEffect(() => {
    if (scoutActive) setAutoOpened(true);
  }, [scoutActive]);

  const autoExpand = scoutActive || autoOpened;
  const expanded = manualExpanded ?? autoExpand;
  const processExpanded = manualProcessExpanded ?? autoExpand;

  if (
    !liveStage &&
    facts.length === 0 &&
    sections.length === 0 &&
    briefEntries.length === 0 &&
    unchecked.length === 0
  ) {
    return null;
  }

  return (
    <div
      data-testid="fact-recon-block"
      className="mb-2 px-3 py-2 rounded-radius-sm border border-border bg-bg-subtle text-ui-xs leading-relaxed"
    >
      <button
        type="button"
        data-testid="fact-recon-toggle"
        aria-expanded={expanded}
        aria-label={expanded ? '折叠事实侦察' : '展开事实侦察'}
        onClick={() => setManualExpanded(!expanded)}
        className="w-full flex items-center justify-between gap-2 text-left hover:text-text transition-colors"
      >
        <span className="flex items-center gap-1.5 min-w-0">
          <ListChecks className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
          <span className="font-medium">事实侦察</span>
          {factCount > 0 && (
            <span data-testid="fact-recon-count" className="text-text-muted">
              · {factCount} 条事实
            </span>
          )}
          {unchecked.length > 0 && (
            <span data-testid="fact-recon-unchecked-count" className="text-warning">
              · {unchecked.length} 项未检查
            </span>
          )}
          {scoutActive && (
            <span data-testid="fact-recon-running" className="text-text-muted">
              · 侦察中
            </span>
          )}
          {typeof elapsedMs === 'number' && elapsedMs > 0 && (
            <span className="text-text-muted">· {(elapsedMs / 1000).toFixed(1)}s</span>
          )}
        </span>
        <ChevronDown
          className={`w-3.5 h-3.5 shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {expanded && (
        <div className="mt-1.5 space-y-2">
          {sections.length > 0 ? (
            <div className="space-y-2" data-testid="fact-recon-sections">
              {sections.map((section, sectionIndex) => (
                <div key={`${sectionIndex}-${section.title}`}>
                  <div
                    data-testid={`fact-recon-section-${sectionIndex}`}
                    className="text-text-muted font-medium"
                  >
                    {section.title}（{section.items.length}）
                  </div>
                  <ol className="space-y-1.5 mt-1">
                    {section.items.map((fact, index) => (
                      <li
                        key={`${sectionIndex}-${index}-${fact.text.slice(0, 24)}`}
                        data-testid={`fact-recon-section-item-${sectionIndex}-${index}`}
                        className="flex gap-1.5"
                      >
                        <span className="text-text-muted shrink-0 tabular-nums">{index + 1}.</span>
                        <div className="min-w-0 flex-1">
                          <div className="whitespace-pre-wrap break-words text-ui-sm text-text">
                            {fact.text}
                          </div>
                          {fact.source && <SourceChip source={fact.source} />}
                        </div>
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </div>
          ) : facts.length > 0 ? (
            <ol className="space-y-1.5" data-testid="fact-recon-list">
              {facts.map((fact, index) => (
                <li
                  key={`${index}-${fact.text.slice(0, 24)}`}
                  data-testid={`fact-recon-item-${index}`}
                  className="flex gap-1.5"
                >
                  <span className="text-text-muted shrink-0 tabular-nums">{index + 1}.</span>
                  <div className="min-w-0 flex-1">
                    {/* 正文完整换行显示 —— 用户要核对事实是否被截断/遗漏 */}
                    <div className="whitespace-pre-wrap break-words text-ui-sm text-text">
                      {fact.text}
                    </div>
                    {fact.source && <SourceChip source={fact.source} />}
                  </div>
                </li>
              ))}
            </ol>
          ) : null}

          {unchecked.length > 0 && (
            <div className="space-y-1" data-testid="fact-recon-unchecked">
              <div className="text-warning font-medium">未检查（UNKNOWN_NOT_CHECKED）</div>
              <ul className="list-disc pl-4 space-y-1">
                {unchecked.map((item, index) => (
                  <li
                    key={`${index}-${item.text.slice(0, 24)}`}
                    data-testid={`fact-recon-unchecked-item-${index}`}
                  >
                    <div className="whitespace-pre-wrap break-words text-ui-sm text-text">
                      {item.text}
                    </div>
                    {item.source && <SourceChip source={item.source} />}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {briefEntries.length > 0 && (
            <div className="space-y-1.5" data-testid="fact-recon-impact-brief">
              <div className="text-text-muted font-medium">影响简报</div>
              <dl className="space-y-1">
                {briefEntries.map(({ key, label, items }) => (
                  <div key={key} data-testid={`fact-recon-impact-brief-${key}`}>
                    <dt className="text-text-muted">{label}</dt>
                    <dd>
                      <ul className="list-disc pl-4 space-y-0.5">
                        {items.map((item, index) => (
                          <li
                            key={`${key}-${index}-${item.slice(0, 16)}`}
                            className="whitespace-pre-wrap break-words text-ui-sm text-text"
                          >
                            {item}
                          </li>
                        ))}
                      </ul>
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          )}

          {truncated && (
            <div data-testid="fact-recon-truncated" className="text-text-muted">
              事实条数超过展示上限，仅显示前 {factCount} 条。
            </div>
          )}

          {processLines.length > 0 && (
            <div>
              <button
                type="button"
                data-testid="fact-recon-process-toggle"
                aria-expanded={processExpanded}
                onClick={() => setManualProcessExpanded(!processExpanded)}
                className="inline-flex items-center gap-1 px-1 py-0.5 rounded text-text-muted hover:text-text hover:bg-bg-hover transition-colors"
              >
                <span>侦察过程（{processLines.length}）</span>
                <ChevronDown
                  className={`w-3 h-3 transition-transform ${processExpanded ? 'rotate-180' : ''}`}
                  aria-hidden="true"
                />
              </button>
              {processExpanded && (
                <ul
                  data-testid="fact-recon-process"
                  className="ml-3 mt-0.5 space-y-0.5 text-text-muted"
                >
                  {processLines.map((line, index) => (
                    <li
                      key={`${line.kind}-${index}`}
                      data-testid="fact-recon-process-line"
                      className="truncate"
                    >
                      {line.text}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {sessionId && (
            <div className="pt-1 border-t border-border">
              <button
                type="button"
                data-testid="fact-recon-ledger-open"
                onClick={() => setLedgerOpen(true)}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-text-muted hover:text-text hover:bg-bg-hover transition-colors text-ui-2xs"
              >
                <Eye className="w-3 h-3" aria-hidden="true" />
                <span>事实账本</span>
              </button>
            </div>
          )}
        </div>
      )}

      {ledgerOpen && sessionId && (
        <FactLedgerPanel scope={sessionId} onClose={() => setLedgerOpen(false)} />
      )}
    </div>
  );
}
