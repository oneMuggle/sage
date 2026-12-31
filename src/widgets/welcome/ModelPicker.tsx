import { useOptionalT, type TranslationKey } from '../../shared/lib/i18n';
import { EmptyState } from '../../shared/ui';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '../../shared/ui/Select/Select';

/** Task 8: 自动路由哨兵值；仅当全局 routing.mode === 'auto' 时作为选项出现。 */
export const AUTO_MODEL_ID = 'auto';

type ModelTier = 'fast' | 'balanced' | 'powerful';

/** tier 分组的固定顺序（R27）：快速 → 均衡 → 强力 → 未分类。 */
const TIER_GROUPS: readonly { tier: ModelTier | null; labelKey: TranslationKey }[] = [
  { tier: 'fast', labelKey: 'welcome.model.tier_fast' },
  { tier: 'balanced', labelKey: 'welcome.model.tier_balanced' },
  { tier: 'powerful', labelKey: 'welcome.model.tier_powerful' },
  { tier: null, labelKey: 'welcome.model.tier_none' },
];

/** catalog 的 tier 是宽松字符串；未知值归入「未分类」。 */
function normalizeTier(tier: string | null | undefined): ModelTier | null {
  return tier === 'fast' || tier === 'balanced' || tier === 'powerful' ? tier : null;
}

/** `<1000` 原样，`>=1000` 用 `k` 并去掉无意义的小数（128000 → 128k）。 */
function formatContextTokens(tokens: number): string {
  if (tokens < 1000) return String(tokens);
  return `${Number((tokens / 1000).toFixed(1))}k`;
}

function formatGroupedModelLabel(model: ModelOption): string {
  const parts = [`${model.modelId} · ${model.endpointName}`];
  if (model.contextTokens != null) parts.push(formatContextTokens(model.contextTokens));
  if (model.priceLabel) parts.push(model.priceLabel);
  return parts.join(' · ');
}

export interface ModelOption {
  modelId: string;
  endpointName: string;
  tier?: string | null;
  contextTokens?: number | null;
  priceLabel?: string | null;
}

export interface ModelPickerProps {
  value: string | null;
  onChange: (modelId: string | null) => void;
  models: ModelOption[];
  globalModelId: string | null;
  autoAvailable?: boolean;
}

export function ModelPicker({
  value,
  onChange,
  models,
  globalModelId,
  autoAvailable = false,
}: ModelPickerProps) {
  const t = useOptionalT();
  const selectedModel = models.find((m) => m.modelId === value);
  // R27: 至少一个候选项带可识别的 tier 才分组；否则保持平铺（现有用例走这条路径）。
  const hasTierData = models.some((model) => normalizeTier(model.tier) != null);
  const autoModelLabel = t('welcome.model.auto_route');
  const followGlobalLabel = `${t('welcome.model.follow_global')}${
    globalModelId ? ` (${globalModelId})` : t('welcome.model.not_set')
  }`;

  const renderModelItem = (model: ModelOption, grouped: boolean) => (
    <SelectItem key={`${model.endpointName}/${model.modelId}`} value={model.modelId}>
      {grouped ? formatGroupedModelLabel(model) : `${model.modelId} · ${model.endpointName}`}
    </SelectItem>
  );

  return (
    <Select
      value={value ?? 'global'}
      onValueChange={(val: string) => {
        if (val === AUTO_MODEL_ID) {
          onChange(AUTO_MODEL_ID);
          return;
        }
        onChange(val === 'global' ? null : val);
      }}
    >
      <SelectTrigger aria-label={t('welcome.model.select_aria')} className="w-56">
        <SelectValue placeholder={t('welcome.model.select_placeholder')}>
          {autoAvailable && value === AUTO_MODEL_ID
            ? autoModelLabel
            : selectedModel
              ? `${selectedModel.modelId} · ${selectedModel.endpointName}`
              : followGlobalLabel}
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        {autoAvailable && <SelectItem value={AUTO_MODEL_ID}>{autoModelLabel}</SelectItem>}
        <SelectItem value="global">{followGlobalLabel}</SelectItem>
        {models.length > 0 ? (
          hasTierData ? (
            TIER_GROUPS.map((group) => {
              const groupModels = models.filter(
                (model) => normalizeTier(model.tier) === group.tier,
              );
              if (groupModels.length === 0) return null;
              return (
                <SelectGroup key={group.labelKey}>
                  <SelectLabel>{t(group.labelKey)}</SelectLabel>
                  {groupModels.map((model) => renderModelItem(model, true))}
                </SelectGroup>
              );
            })
          ) : (
            models.map((model) => renderModelItem(model, false))
          )
        ) : (
          <EmptyState title={t('welcome.model.empty')} compact />
        )}
      </SelectContent>
    </Select>
  );
}
