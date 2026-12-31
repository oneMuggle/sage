import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import {
  Badge,
  formatBadgeVariantJson,
  formatBadgeVariantSummary,
} from '../Badge';

describe('Badge audit diagnostics', () => {
  it('formats badge variant summary', () => {
    expect(formatBadgeVariantSummary()).toBe('variant=default · pill=true');
    expect(formatBadgeVariantSummary('destructive')).toBe('variant=destructive · pill=true');
  });

  it('serializes badge variant audit JSON', () => {
    const parsed = JSON.parse(formatBadgeVariantJson('outline'));
    expect(parsed).toEqual({
      variant: 'outline',
      pill: true,
    });
  });
});

describe('Badge 语义词表渲染', () => {
  it.each<[string, string[]]>([
    ['default', ['bg-primary/10', 'text-primary']],
    ['secondary', ['bg-bg-muted', 'text-text-secondary']],
    ['outline', ['border', 'border-border', 'text-text']],
    ['destructive', ['bg-error/10', 'text-error']],
    ['success', ['bg-success/10', 'text-success']],
    ['warning', ['bg-warning/10', 'text-warning']],
    ['info', ['bg-info/10', 'text-info']],
  ])('%s 变体渲染对应语义 token 类', (variant, classes) => {
    render(
      <Badge variant={variant as Parameters<typeof Badge>[0]['variant']}>{`标签-${variant}`}</Badge>,
    );
    const el = screen.getByText(`标签-${variant}`);
    for (const cls of classes) {
      expect(el).toHaveClass(cls);
    }
  });
});
