/**
 * 风格校准面板（写作会话级）：
 * 粘贴历史稿件样本（独占一行 --- 分隔多篇）→ 确定性画像（句长 / 段长 / 衔接词 /
 * 谨慎措辞 / 引述动词）存入会话，后续章节生成作为软性指引注入提示词。
 * 优先级：学科规范（硬性）> 目标期刊惯例（强）> 个人风格（软性）。
 */

import { useState } from 'react';

import {
  researchWritingApi,
  type WritingSessionView,
} from '../../../../shared/api/researchWritingApi';

interface StyleCalibrationPanelProps {
  session: WritingSessionView;
  busy: boolean;
  onApply: (action: () => Promise<WritingSessionView>) => Promise<void>;
}

const SAMPLE_SPLIT_RE = /^\s*---\s*$/m;

export function StyleCalibrationPanel({ session, busy, onApply }: StyleCalibrationPanelProps) {
  const [open, setOpen] = useState(false);
  const [samplesText, setSamplesText] = useState('');
  const profile = session.style_profile ?? null;
  const samples = samplesText
    .split(SAMPLE_SPLIT_RE)
    .map((part) => part.trim())
    .filter(Boolean);

  const apply = () => {
    if (samples.length === 0) return;
    void onApply(() => researchWritingApi.setStyleProfile(session.id, samples));
  };

  const clear = () => {
    void onApply(() => researchWritingApi.clearStyleProfile(session.id));
  };

  return (
    <div className="rounded border border-border bg-surface p-3">
      <div className="flex items-center gap-2">
        <button
          type="button"
          className="text-xs font-medium text-text hover:underline"
          onClick={() => setOpen((prev) => !prev)}
          aria-expanded={open}
        >
          风格校准
          {profile ? `（已应用 · ${profile.sample_count} 篇样本）` : '（可选）'}
        </button>
        {profile && (
          <button
            type="button"
            className="ml-auto rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
            onClick={clear}
            disabled={busy}
          >
            清除风格校准
          </button>
        )}
      </div>
      {profile && (
        <p className="mt-1 text-xs text-text-muted">
          平均句长 {profile.avg_sentence_words} 词（标准差 {profile.sentence_length_std}） · 每段{' '}
          {profile.avg_sentences_per_paragraph} 句
          {profile.transition_terms.length > 0 &&
            ` · 衔接词 ${profile.transition_terms.map((item) => item.term).join('、')}`}
          {profile.hedging_terms.length > 0 &&
            ` · 谨慎措辞 ${profile.hedging_terms.map((item) => item.term).join('、')}`}
          {profile.sample_count < 3 && ' · 建议 3 篇以上样本'}
        </p>
      )}
      {open && (
        <div className="mt-2 flex flex-col gap-2">
          <p className="text-xs text-text-muted">
            粘贴你的历史论文/段落样本（建议 3 篇以上；独占一行 --- 分隔多篇）。画像作为软性指引：
            学科规范（硬性）&gt; 目标期刊惯例（强）&gt; 个人风格（软性）。
          </p>
          <textarea
            className="h-24 w-full resize-y rounded border border-border bg-bg p-2 text-xs text-text placeholder:text-text-muted focus:outline-none focus:ring-1 focus:ring-primary"
            placeholder="粘贴历史稿件样本…"
            aria-label="写作样本"
            value={samplesText}
            onChange={(event) => setSamplesText(event.target.value)}
            disabled={busy}
          />
          <div>
            <button
              type="button"
              className="rounded bg-primary px-3 py-1 text-xs text-white disabled:opacity-50"
              onClick={apply}
              disabled={busy || samples.length === 0}
            >
              分析写作风格
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
