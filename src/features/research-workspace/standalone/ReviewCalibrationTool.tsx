/**
 * 单环节工具：审稿校准（gold set）。
 *
 * 逐例添加「稿件 + 用户裁决决策」，运行既有审稿面板 + 编辑综合，对照金标给出
 * 决策误差画像：FNR（过严）/ FPR（过宽）/ balanced accuracy / 四标签一致率 +
 * Minor–Major 边界计数；阈值 FNR<0.15 且 FPR<0.10（缺任一侧不可计算）。
 */

import { useRef, useState } from 'react';

import { peerReviewApi } from '../../../shared/api/peerReviewApi';
import type {
  ReviewCalibrationCaseInput,
  ReviewCalibrationDecision,
  ReviewCalibrationResult,
} from '../types';

import { StandaloneDraftInput } from './StandaloneDraftInput';

/** 与后端 normalize_gold_cases 上限一致。 */
const MAX_CASES = 20;

interface CalibrationCaseDraft extends ReviewCalibrationCaseInput {
  id: number;
}

const DECISION_LABEL: Record<string, string> = {
  accept: '接受',
  minor: '小修',
  major: '大修',
  reject: '拒绝',
};

const DIRECTION_LABEL: Record<string, string> = {
  exact: '一致',
  lenient: '过宽',
  harsh: '过严',
};

const DIRECTION_CLASS: Record<string, string> = {
  exact: 'text-success',
  lenient: 'text-warning',
  harsh: 'text-error',
};

const MISSING_SIDE_LABEL: Record<string, string> = {
  acceptable: '可接受侧（accept/minor）',
  reject: '拒稿侧（major/reject）',
};

const DECISION_OPTIONS: ReviewCalibrationDecision[] = ['accept', 'minor', 'major', 'reject'];

function formatRate(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—';
  return `${(value * 100).toFixed(1)}%`;
}

export function ReviewCalibrationTool() {
  const [title, setTitle] = useState('');
  const [expected, setExpected] = useState<ReviewCalibrationDecision>('minor');
  const [content, setContent] = useState('');
  const [cases, setCases] = useState<CalibrationCaseDraft[]>([]);
  const [venue, setVenue] = useState('');
  const [result, setResult] = useState<ReviewCalibrationResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const nextIdRef = useRef(1);
  const atLimit = cases.length >= MAX_CASES;

  const addCase = () => {
    if (!content.trim() || atLimit) return;
    const id = nextIdRef.current;
    nextIdRef.current += 1;
    setCases((prev) => [
      ...prev,
      {
        id,
        paperTitle: title.trim(),
        paperContent: content.trim(),
        expectedDecision: expected,
      },
    ]);
    setTitle('');
    setContent('');
    setResult(null);
    setError(null);
  };

  const removeCase = (id: number) => {
    setCases((prev) => prev.filter((item) => item.id !== id));
    setResult(null);
    setError(null);
  };

  const run = async () => {
    if (cases.length === 0 || running) return;
    setRunning(true);
    setError(null);
    setResult(null);
    try {
      const payload: ReviewCalibrationCaseInput[] = cases.map((item) => ({
        paperTitle: item.paperTitle,
        paperContent: item.paperContent,
        expectedDecision: item.expectedDecision,
      }));
      setResult(await peerReviewApi.calibrate(payload, venue.trim()));
    } catch (err) {
      setError(err instanceof Error ? err.message : '审稿校准失败');
    } finally {
      setRunning(false);
    }
  };

  const metrics = result?.metrics ?? null;

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">审稿校准</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            对照用户裁决的 gold set 测量审稿面板的决策误差：FNR（过严，阈值 15%）/ FPR（过宽，阈值
            10%）/ balanced accuracy / 四标签一致率。逐例运行面板 +
            编辑综合，金标标签不进入审稿提示词。
          </p>
        </div>
        <button
          className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void run()}
          disabled={cases.length === 0 || running}
        >
          {running ? `校准中（${cases.length} 例）...` : result ? '重新校准' : '运行校准'}
        </button>
      </div>

      <div className="flex items-center gap-2 text-xs text-text-muted">
        <label htmlFor="calibration-venue">目标期刊/会议</label>
        <input
          id="calibration-venue"
          className="min-w-0 flex-1 rounded border border-border bg-bg-subtle px-2 py-1 text-xs text-text placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-primary"
          placeholder="可选，透传给 Journal-Fit 审稿人（如 NeurIPS）"
          value={venue}
          onChange={(event) => {
            setVenue(event.target.value);
            setResult(null);
            setError(null);
          }}
          disabled={running}
        />
      </div>

      <div className="flex flex-col gap-2 rounded border border-border bg-surface p-3">
        <h3 className="text-xs font-medium text-text">添加金标案例</h3>
        <div className="flex items-center gap-2">
          <input
            className="min-w-0 flex-1 rounded border border-border bg-bg-subtle px-2 py-1 text-xs text-text placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-primary"
            placeholder="论文标题（可选）"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            disabled={running}
          />
          <label htmlFor="calibration-expected" className="text-xs text-text-muted">
            期望决策
          </label>
          <select
            id="calibration-expected"
            className="rounded border border-border bg-bg-subtle px-2 py-1 text-xs text-text focus:outline-none focus:ring-1 focus:ring-primary"
            value={expected}
            onChange={(event) => setExpected(event.target.value as ReviewCalibrationDecision)}
            disabled={running}
          >
            {DECISION_OPTIONS.map((value) => (
              <option key={value} value={value}>
                {DECISION_LABEL[value]}
              </option>
            ))}
          </select>
        </div>
        <StandaloneDraftInput
          value={content}
          onChange={setContent}
          disabled={running}
          placeholder="粘贴该案例的论文稿件…"
        />
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
            onClick={addCase}
            disabled={!content.trim() || running || atLimit}
          >
            添加案例
          </button>
          {atLimit && <span className="text-xs text-warning">已达 {MAX_CASES} 例上限</span>}
        </div>
      </div>

      {cases.length > 0 && (
        <div className="rounded border border-border bg-surface p-3">
          <h3 className="mb-1 text-xs font-medium text-text">已添加 {cases.length} 例</h3>
          <ul className="space-y-1">
            {cases.map((item, index) => (
              <li key={item.id} className="flex items-center gap-2 text-xs text-text">
                <span className="min-w-0 flex-1 truncate">
                  #{index + 1} {item.paperTitle || `案例 ${index + 1}`} · 期望{' '}
                  {DECISION_LABEL[item.expectedDecision] ?? item.expectedDecision}
                </span>
                <button
                  type="button"
                  className="shrink-0 text-xs text-text-muted hover:text-error"
                  onClick={() => removeCase(item.id)}
                  disabled={running}
                >
                  删除
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}

      {result && metrics ? (
        <div className="flex flex-col gap-3 rounded border border-border bg-surface p-3 text-xs">
          <p className="text-text">
            共 {result.n} 例 · 四标签一致 {metrics.exact_agreement}/{metrics.n}（
            {formatRate(metrics.exact_agreement_rate)}） · FNR {formatRate(metrics.fnr)}（阈值{' '}
            {formatRate(metrics.thresholds.fnr)}） · FPR {formatRate(metrics.fpr)}（阈值{' '}
            {formatRate(metrics.thresholds.fpr)}） · balanced accuracy{' '}
            {formatRate(metrics.balanced_accuracy)}
          </p>
          {metrics.passed === true && (
            <p className="text-success">阈值判定：达标（FNR &lt; 15% 且 FPR &lt; 10%）</p>
          )}
          {metrics.passed === false && (
            <p className="text-error">
              阈值判定：未达标（FNR &lt; 15% 且 FPR &lt; 10% 未同时满足）
            </p>
          )}
          {metrics.passed === null && (
            <p className="text-warning">
              阈值判定：不可计算（缺少{' '}
              {metrics.missing_sides.map((side) => MISSING_SIDE_LABEL[side] ?? side).join('、')}
              金标）
            </p>
          )}
          {metrics.minor_major_boundary && (
            <p className="text-text-muted">
              Minor/Major 边界：小修金标 保持可接受侧 {metrics.minor_major_boundary.minor_kept} ·
              跨入拒稿侧 {metrics.minor_major_boundary.minor_crossed}；大修金标 跨入可接受侧{' '}
              {metrics.minor_major_boundary.major_crossed} · 保持拒稿侧{' '}
              {metrics.minor_major_boundary.major_kept}
            </p>
          )}
          <ul className="space-y-1">
            {result.cases.map((item) => (
              <li key={item.index} className="rounded border border-border p-2">
                <span className="font-medium text-text">
                  #{item.index + 1} {item.paper_title || `案例 ${item.index + 1}`}
                </span>
                ：金标 {DECISION_LABEL[item.expected] ?? item.expected} → 预测{' '}
                {DECISION_LABEL[item.predicted] ?? item.predicted} ·{' '}
                <span className={DIRECTION_CLASS[item.direction] ?? 'text-text-muted'}>
                  {DIRECTION_LABEL[item.direction] ?? item.direction}
                </span>
              </li>
            ))}
          </ul>
          <p className="text-text-muted">
            单轮面板（非重复集成），小样本结论不可外推；金标标签不进入审稿 / 综合提示词。
          </p>
        </div>
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">
          逐例添加稿件与期望决策后点击「运行校准」开始。
        </p>
      ) : null}
    </div>
  );
}
