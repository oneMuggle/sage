/**
 * SystemStatusRegion — 全局系统状态单槽（P0-3, 2026-12-30）。
 *
 * 收口此前并排堆叠的三条全局横幅（BackendStatusBanner 挂在 App 全局、
 * EndpointStatusBanner / StartupStatusIndicator 挂在 Layout 标题栏下方）：
 * 三源按严重度只展示最高级一条，其余折叠进「另有 N 条状态提示」toggle。
 *
 * 判级（高 → 低）：
 *   100 backend auth_failed / failed
 *    90 backend starting / reconnecting
 *    80 endpoint 断网（!online）或 issue 相关且未 dismiss
 *    70 startup degraded（L3 有降级模块）
 *    60 startup warming
 *    50 backend recovered（2s 短暂提示）
 */
import { useState } from 'react';

import { fillTemplate } from '../../shared/lib/fillTemplate';
import { useI18n } from '../../shared/lib/i18n';

import {
  BackendBannerView,
  useBackendBannerState,
  type BackendBannerModel,
} from './BackendStatusBanner';
import {
  EndpointBannerView,
  useEndpointBannerState,
  type EndpointBannerModel,
} from './EndpointStatusBanner';
import {
  StartupStatusView,
  useStartupStatusState,
  type StartupStatusModel,
} from './StartupStatusIndicator';

interface StatusCandidate {
  key: string;
  severity: number;
  node: React.ReactNode;
}

function backendSeverity(state: BackendBannerModel['state']): number | null {
  switch (state) {
    case 'auth_failed':
    case 'failed':
      return 100;
    case 'starting':
    case 'reconnecting':
      return 90;
    case 'recovered':
      return 50;
    default:
      return null;
  }
}

function endpointSeverity(model: EndpointBannerModel): number | null {
  if (!model.online) return 80;
  if (model.issue && !model.dismissed && model.relevant) return 80;
  return null;
}

function startupSeverity(model: StartupStatusModel): number | null {
  if (model.level === 'degraded') return 70;
  if (model.level === 'warming') return 60;
  return null;
}

export function SystemStatusRegion() {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const backend = useBackendBannerState();
  const endpoint = useEndpointBannerState();
  const startup = useStartupStatusState();

  const candidates: StatusCandidate[] = [];
  const backendScore = backendSeverity(backend.state);
  if (backendScore != null) {
    candidates.push({
      key: 'backend',
      severity: backendScore,
      node: <BackendBannerView model={backend} />,
    });
  }
  const endpointScore = endpointSeverity(endpoint);
  if (endpointScore != null) {
    candidates.push({
      key: 'endpoint',
      severity: endpointScore,
      node: <EndpointBannerView model={endpoint} />,
    });
  }
  const startupScore = startupSeverity(startup);
  if (startupScore != null) {
    candidates.push({
      key: 'startup',
      severity: startupScore,
      node: <StartupStatusView model={startup} />,
    });
  }

  if (candidates.length === 0) return null;
  const ranked = [...candidates].sort((a, b) => b.severity - a.severity);
  const [primary, ...rest] = ranked;

  return (
    <div data-testid="system-status-region" className="shrink-0">
      {primary.node}
      {rest.length > 0 && (
        <button
          type="button"
          data-testid="system-status-region-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
          className="w-full border-b border-border bg-bg-subtle px-3 py-1 text-center text-ui-2xs text-muted hover:bg-bg-hover"
        >
          {expanded
            ? t('statusRegion.collapse')
            : fillTemplate(t('statusRegion.more'), { count: String(rest.length) })}
        </button>
      )}
      {expanded && rest.map((item) => <div key={item.key}>{item.node}</div>)}
    </div>
  );
}
