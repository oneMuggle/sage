/**
 * 9 阶段选择弹层（起始阶段选择 / 重新开始流水线共用）。
 */

import { useState } from 'react';

import { STAGE_NAMES } from '../StagePlaceholder';
import { PIPELINE_STAGES, type PipelineStageValue } from '../types';

interface StageSelectModalProps {
  title: string;
  description: string;
  hint?: string;
  confirmLabel?: string;
  defaultStage?: PipelineStageValue;
  onConfirm: (stage: PipelineStageValue) => void;
  onClose: () => void;
}

export function StageSelectModal({
  title,
  description,
  hint,
  confirmLabel = '开始',
  defaultStage = 'ideation',
  onConfirm,
  onClose,
}: StageSelectModalProps) {
  const [stage, setStage] = useState<PipelineStageValue>(defaultStage);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4">
      <div className="w-full max-w-md rounded-xl border border-line bg-bg p-5 shadow-xl">
        <h2 className="mb-1 text-sm font-medium text-text">{title}</h2>
        <p className="mb-3 text-xs text-text-muted">{description}</p>
        <div className="mb-4 grid grid-cols-1 gap-1">
          {PIPELINE_STAGES.map((value) => (
            <button
              key={value}
              type="button"
              className={`flex items-center justify-between rounded border px-3 py-1.5 text-left text-sm ${
                stage === value
                  ? 'border-primary bg-primary/10 text-primary'
                  : 'border-border text-text hover:bg-bg-hover'
              }`}
              onClick={() => setStage(value)}
            >
              <span>{STAGE_NAMES[value]}</span>
              {value === 'ideation' ? <span className="text-xs text-text-muted">默认</span> : null}
            </button>
          ))}
        </div>
        {hint ? <p className="mb-4 text-xs text-text-muted">{hint}</p> : null}
        <div className="flex justify-end gap-2">
          <button
            className="rounded border border-border px-3 py-1.5 text-sm text-text hover:bg-bg-hover"
            onClick={onClose}
          >
            取消
          </button>
          <button
            className="rounded bg-primary px-3 py-1.5 text-sm text-white"
            onClick={() => onConfirm(stage)}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
