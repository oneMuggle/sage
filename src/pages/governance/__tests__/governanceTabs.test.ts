import { describe, expect, it } from 'vitest';

import { GOVERNANCE_TABS, governanceHref, parseGovernanceTab } from '../governanceTabs';

describe('parseGovernanceTab', () => {
  it('returns conversations for missing or unknown values', () => {
    expect(parseGovernanceTab(null)).toBe('conversations');
    expect(parseGovernanceTab('nope')).toBe('conversations');
  });

  it('accepts the four canonical tabs', () => {
    for (const tab of GOVERNANCE_TABS) expect(parseGovernanceTab(tab.id)).toBe(tab.id);
  });

  it('maps legacy deep links', () => {
    expect(parseGovernanceTab('playbook')).toBe('rules');
    expect(parseGovernanceTab('references')).toBe('knowledge');
    expect(parseGovernanceTab('files')).toBe('knowledge');
    expect(parseGovernanceTab('overview')).toBe('conversations');
  });
});

describe('governanceHref', () => {
  it('builds an encoded deep link', () => {
    expect(governanceHref('p 1', 'rules')).toBe('/projects/governance/p%201?tab=rules');
  });
});

describe('GOVERNANCE_TABS', () => {
  it('exposes exactly four tabs in order', () => {
    expect(GOVERNANCE_TABS.map((tab) => tab.id)).toEqual([
      'conversations',
      'knowledge',
      'rules',
      'settings',
    ]);
  });
});
