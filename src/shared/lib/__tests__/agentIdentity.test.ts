import { describe, expect, it } from 'vitest';

import { agentColorHex, getStatusLampClass } from '../agentIdentity';

describe('agentColorHex', () => {
  it('returns same color for same agent_id', () => {
    expect(agentColorHex('coder')).toBe(agentColorHex('coder'));
  });

  it('returns different colors for different agent_ids (most cases)', () => {
    const colors = new Set(['coder', 'tester', 'researcher', 'writer'].map(agentColorHex));
    expect(colors.size).toBeGreaterThan(1);
  });

  it('returns valid 7-char HEX', () => {
    expect(agentColorHex('any-agent')).toMatch(/^#[0-9a-f]{6}$/i);
  });
});

describe('getStatusLampClass', () => {
  it('running includes animate-pulse and bg-warning', () => {
    const cls = getStatusLampClass('running');
    expect(cls).toContain('bg-warning');
    expect(cls).toContain('animate-pulse');
  });

  it('done maps to bg-success', () => {
    expect(getStatusLampClass('done')).toContain('bg-success');
  });

  it('failed maps to bg-error', () => {
    expect(getStatusLampClass('failed')).toContain('bg-error');
  });

  it('queued maps to bg-info', () => {
    expect(getStatusLampClass('queued')).toContain('bg-info');
  });

  it('cancelled/skipped map to bg-faint', () => {
    expect(getStatusLampClass('cancelled')).toContain('bg-faint');
    expect(getStatusLampClass('skipped')).toContain('bg-faint');
  });
});
