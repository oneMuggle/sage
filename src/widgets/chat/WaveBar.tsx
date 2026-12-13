import { selectSessionSlots, useChatStreamStore } from '../../features/send-message/chatStreamStore';

interface WaveBarProps {
  sessionId: string | null | undefined;
}

export function WaveBar({ sessionId }: WaveBarProps) {
  const waveProgress = useChatStreamStore((s) => selectSessionSlots(s, sessionId).waveProgress);

  if (!waveProgress) return null;

  const { waveIndex, totalWaves, phase } = waveProgress;
  const label = phase === 'completed' ? '已完成' : '进行中';

  return (
    <div
      data-testid="wave-bar"
      className="mx-auto max-w-3xl mb-1.5 px-3 py-1.5 rounded-radius-sm border border-border bg-bg-subtle text-ui-2xs leading-relaxed flex items-center gap-2"
    >
      <span className="text-text-muted">阶段</span>
      <span className="text-text-secondary font-medium">
        第 {waveIndex + 1} / {totalWaves} 波
      </span>
      <span className={`ml-auto ${phase === 'completed' ? 'text-success' : 'text-warning animate-pulse'}`}>
        {label}
      </span>
    </div>
  );
}
