import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { I18nProvider } from '../../../../shared/lib/i18n';
import type { ToolCall } from '../../../../shared/lib/store';
import { FetchToolRenderer } from '../FetchToolRenderer';
import { FileReadToolRenderer } from '../FileReadToolRenderer';
import { SearchToolRenderer } from '../SearchToolRenderer';
import {
  listRegisteredToolRenderers,
  registerToolRenderer,
  resolveToolRenderer,
  unregisterToolRenderer,
} from '../registry';

function FakeRenderer({ tc }: { tc: ToolCall }) {
  return <div data-testid="fake-renderer">{tc.name}</div>;
}

afterEach(() => {
  unregisterToolRenderer(['custom_tool', 'custom_a', 'custom_b', 'spaced_tool']);
});

describe('tool renderer registry (P2-P)', () => {
  it('resolves built-in renderers for the extended tool set', () => {
    for (const name of [
      'read_file',
      'list_dir',
      'grep_search',
      'glob_search',
      'symbol_search',
      'web_fetch',
      'http_download',
    ]) {
      expect(resolveToolRenderer(name)).not.toBeNull();
    }
    expect(resolveToolRenderer('no_such_tool')).toBeNull();
  });

  it('registers and unregisters custom renderers at runtime', () => {
    registerToolRenderer('custom_tool', FakeRenderer);
    expect(resolveToolRenderer('custom_tool')).toBe(FakeRenderer);
    expect(listRegisteredToolRenderers()).toContain('custom_tool');

    unregisterToolRenderer('custom_tool');
    expect(resolveToolRenderer('custom_tool')).toBeNull();
    expect(listRegisteredToolRenderers()).not.toContain('custom_tool');
  });

  it('supports multiple names, trims blanks, and ignores empty entries', () => {
    registerToolRenderer(['custom_a', '  ', 'custom_a', '  custom_b  '], FakeRenderer);
    expect(resolveToolRenderer('custom_a')).toBe(FakeRenderer);
    expect(resolveToolRenderer('custom_b')).toBe(FakeRenderer);
    expect(listRegisteredToolRenderers()).not.toContain('');
  });

  it('later registrations override earlier ones', () => {
    const Override = ({ tc }: { tc: ToolCall }) => <div>{tc.name}</div>;
    registerToolRenderer('custom_tool', FakeRenderer);
    registerToolRenderer('custom_tool', Override);
    expect(resolveToolRenderer('custom_tool')).toBe(Override);
  });

  it('returns null after unregister for custom names', () => {
    registerToolRenderer('custom_tool', FakeRenderer);
    unregisterToolRenderer('custom_tool');
    expect(resolveToolRenderer('custom_tool')).toBeNull();
  });
});

describe('new built-in renderers (P2-P)', () => {
  it('FileReadToolRenderer shows line count for read_file', () => {
    render(
      <I18nProvider>
        <FileReadToolRenderer
          tc={{
            id: 'c1',
            name: 'read_file',
            args: { path: '/repo/src/main.py' },
            result: JSON.stringify({ total_lines: 42, content: 'x\ny' }),
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getByText('Read')).toBeInTheDocument();
    expect(screen.getByTestId('file-read-path').textContent).toBe('main.py');
    expect(screen.getByTestId('file-read-badge').textContent).toBe('42 lines');
  });

  it('FileReadToolRenderer shows item count for list_dir', () => {
    render(
      <I18nProvider>
        <FileReadToolRenderer
          tc={{
            id: 'c2',
            name: 'list_dir',
            args: { path: '/repo' },
            result: JSON.stringify({ items: ['a.py', 'b.py', 'c.py'] }),
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getByText('List')).toBeInTheDocument();
    expect(screen.getByTestId('file-read-badge').textContent).toBe('3 items');
  });

  it('SearchToolRenderer shows match count for grep_search', () => {
    render(
      <I18nProvider>
        <SearchToolRenderer
          tc={{
            id: 'c3',
            name: 'grep_search',
            args: { pattern: 'def target' },
            result: JSON.stringify({ num_matches: 5, matches: [] }),
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getByText('def target')).toBeInTheDocument();
    expect(screen.getByTestId('search-tool-badge').textContent).toBe('5 matches');
  });

  it('SearchToolRenderer shows total for symbol_search', () => {
    render(
      <I18nProvider>
        <SearchToolRenderer
          tc={{
            id: 'c4',
            name: 'symbol_search',
            args: { query: 'checkpoint' },
            result: JSON.stringify({ total: 2, matches: [] }),
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getByTestId('search-tool-badge').textContent).toBe('2 matches');
  });

  it('FetchToolRenderer shows host for web_fetch and verb for http_download', () => {
    const { unmount } = render(
      <I18nProvider>
        <FetchToolRenderer
          tc={{
            id: 'c5',
            name: 'web_fetch',
            args: { url: 'https://docs.example.com/guide?x=1' },
            result: '{"success": true}',
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getByText('Fetch')).toBeInTheDocument();
    expect(screen.getByText('docs.example.com')).toBeInTheDocument();
    unmount();

    render(
      <I18nProvider>
        <FetchToolRenderer
          tc={{
            id: 'c6',
            name: 'http_download',
            args: { url: 'https://files.example.com/a.pdf' },
            result: '{"success": true}',
          }}
        />
      </I18nProvider>,
    );
    expect(screen.getByText('Download')).toBeInTheDocument();
    expect(screen.getByText('files.example.com')).toBeInTheDocument();
  });
});
