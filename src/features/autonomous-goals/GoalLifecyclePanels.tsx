/**
 * Goal 生命周期面板组件（v56，从 GoalDetailPage 拆出以守 800 行棘轮）。
 *
 * - GoalAcceptancePanel：待验收面板（交付摘要 + 通过 / 驳回带反馈）
 * - GoalContractCard：完成契约五字段
 * - GoalConditionsCard：conditional 执行条件展示
 * - GoalGatesCard：质量门禁展示
 * - GoalAcceptanceFeedbackBanner：最近一次验收驳回反馈
 */
import type {
  ExecutionCondition,
  GoalContract,
  QualityGate,
} from '../../entities/autonomous-goals/types';
import { Badge } from '../../shared/ui/Badge';
import { Button } from '../../shared/ui/Button';
import { Card, CardContent, CardHeader, CardTitle } from '../../shared/ui/Card';

export function GoalAcceptancePanel({
  deliverySummary,
  feedback,
  busy,
  onFeedbackChange,
  onAccept,
  onReject,
}: {
  deliverySummary?: string | null;
  feedback: string;
  busy: boolean;
  onFeedbackChange: (value: string) => void;
  onAccept: () => void;
  onReject: () => void;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>待验收</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {deliverySummary && (
          <pre className="text-ui-xs whitespace-pre-wrap bg-bg-subtle rounded-md p-3 max-h-72 overflow-y-auto font-sans">
            {deliverySummary}
          </pre>
        )}
        <textarea
          value={feedback}
          onChange={(e) => onFeedbackChange(e.target.value)}
          placeholder="驳回反馈（驳回时必填，将注入下一轮执行请求）"
          rows={2}
          className="w-full border border-border rounded-md px-3 py-2 text-sm bg-surface focus:outline-none focus:border-primary resize-none"
        />
        <div className="flex items-center gap-2">
          <Button size="sm" variant="primary" disabled={busy} onClick={onAccept}>
            {busy ? '处理中...' : '通过验收'}
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={busy || !feedback.trim()}
            onClick={onReject}
          >
            驳回并继续执行
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

export function GoalAcceptanceFeedbackBanner({ feedback }: { feedback: string }) {
  return (
    <Card>
      <CardContent className="pt-4">
        <div className="text-sm bg-warning/10 text-warning rounded-md px-3 py-2">
          最近一次验收驳回反馈：{feedback}
        </div>
      </CardContent>
    </Card>
  );
}

export function GoalContractCard({ contract }: { contract: GoalContract }) {
  const entries = (
    [
      ['成果', contract.outcome],
      ['验收依据', contract.verification],
      ['约束', contract.constraints],
      ['边界', contract.boundaries],
      ['停损条件', contract.stop_when],
    ] as Array<[string, string]>
  ).filter(([, value]) => typeof value === 'string' && value.trim().length > 0);
  if (entries.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>完成契约</CardTitle>
      </CardHeader>
      <CardContent>
        <div className="grid gap-2 text-sm">
          {entries.map(([label, value]) => (
            <div key={label}>
              <span className="text-text-muted">{label}</span>
              <p className="whitespace-pre-wrap">{value}</p>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

export function GoalConditionsCard({ conditions }: { conditions: ExecutionCondition[] }) {
  if (conditions.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>执行条件</CardTitle>
      </CardHeader>
      <CardContent>
        <ul className="space-y-1 text-sm">
          {conditions.map((cond, idx) => (
            <li key={idx} className="flex items-center gap-2">
              <Badge variant="outline">{cond.type}</Badge>
              <span className="text-ui-xs text-text-muted truncate">
                {JSON.stringify(cond.params)}
              </span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

export function GoalGatesCard({ gates }: { gates: QualityGate[] }) {
  if (gates.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>质量门禁 ({gates.length})</CardTitle>
      </CardHeader>
      <CardContent>
        <ul className="space-y-1 text-sm font-mono">
          {gates.map((gate, idx) => (
            <li key={idx} className="flex items-center gap-2">
              <span className="truncate">{gate.command}</span>
              {gate.cwd && <span className="text-ui-xs text-text-muted">@ {gate.cwd}</span>}
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
