/** 摘要视图的会话选择器（2026-12-10 P0，从 MemoryBrowser 抽出）。 */
import type { RecentSummarySession } from '../../shared/api/memoryApi';

interface SummarySessionPickerProps {
  sessions: RecentSummarySession[];
  value: string;
  onChange: (sessionId: string) => void;
}

export function SummarySessionPicker({ sessions, value, onChange }: SummarySessionPickerProps) {
  return (
    <select
      data-testid="summary-session-select"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="px-2 py-1 border border-border rounded-radius-sm text-xs bg-surface text-text max-w-64"
    >
      <option value="">选择会话…</option>
      {sessions.map((s) => (
        <option key={s.sessionId} value={s.sessionId}>
          {(s.title || s.sessionId).slice(0, 24)} · {s.summaryCount} 条摘要
        </option>
      ))}
    </select>
  );
}
