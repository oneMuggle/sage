import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../orchestration/FactLedgerPanel', () => ({
  FactLedgerPanel: ({ scope, onClose }: { scope?: string; onClose: () => void }) => (
    <div data-testid="mock-fact-ledger-panel" data-scope={scope}>
      <button type="button" data-testid="mock-ledger-close" onClick={onClose}>
        关闭
      </button>
    </div>
  ),
}));

import { useChatStreamStore } from '../../../features/send-message/chatStreamStore';
import type { ScoutFactsMeta } from '../../../shared/api/types/chatAndEventTypes';
import { FactReconBlock, classifySource } from '../FactReconBlock';

const PERSISTED: ScoutFactsMeta = {
  facts: [
    { text: '落库事实甲的完整正文', source: '文档 A' },
    { text: '落库事实乙的完整正文', source: '' },
  ],
  fact_count: 2,
  truncated: false,
};

function seedLive(
  messageId = 'm1',
  opts: { status?: 'started' | 'progress' | 'done'; facts?: unknown[]; lines?: number } = {},
) {
  const store = useChatStreamStore.getState();
  store.startStream('s1', messageId);
  if (opts.lines) {
    for (let i = 0; i < opts.lines; i += 1) {
      store.setPlanProgress('s1', {
        stage: 'scout',
        status: 'progress',
        kind: 'thinking',
        text: `过程行 ${i}`,
      });
    }
  }
  store.setPlanProgress('s1', {
    stage: 'scout',
    status: opts.status ?? 'done',
    kind: 'message',
    text: '侦察完成',
    elapsed_ms: 12300,
    ...(opts.facts ? { detail: { facts: opts.facts, fact_count: opts.facts.length } } : {}),
  });
}

describe('FactReconBlock', () => {
  beforeEach(() => {
    useChatStreamStore.setState({ sessions: {} });
  });

  it('无任何数据时不渲染', () => {
    const { container } = render(<FactReconBlock sessionId="s1" messageId="m1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('落库清单渲染折叠头与条数', () => {
    render(<FactReconBlock sessionId="s1" messageId="m1" persistedFacts={PERSISTED} />);
    expect(screen.getByTestId('fact-recon-block')).toBeInTheDocument();
    expect(screen.getByTestId('fact-recon-count')).toHaveTextContent('2 条事实');
    // 落库态默认折叠
    expect(screen.getByTestId('fact-recon-toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('fact-recon-list')).not.toBeInTheDocument();
  });

  it('展开后逐条显示事实全文（不截断，4000 字上限内完整保留）', () => {
    // 4000 = 后端 SCOUT_FACT_MAX_CHARS = 上游 raw 上限 —— 合法载荷的最大长度。
    const long = '事实'.repeat(2000);
    expect(long).toHaveLength(4000);
    render(
      <FactReconBlock
        sessionId="s1"
        messageId="m1"
        persistedFacts={{ facts: [{ text: long, source: '' }], fact_count: 1 }}
      />,
    );
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    const item = screen.getByTestId('fact-recon-item-0');
    expect(item.textContent).toContain(long);
  });

  it('来源以 chip 形式展示；无来源则不渲染 chip', () => {
    render(<FactReconBlock sessionId="s1" messageId="m1" persistedFacts={PERSISTED} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    const sources = screen.getAllByTestId('fact-recon-source');
    expect(sources).toHaveLength(1);
    expect(sources[0]).toHaveTextContent('来源：文档 A');
  });

  it('侦察进行中自动展开，完成后保持展开（facts 只在 done 时到达）', () => {
    seedLive('m1', { status: 'progress', facts: [{ text: '实时事实', source: '' }] });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    expect(screen.getByTestId('fact-recon-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('fact-recon-list')).toBeInTheDocument();

    // scout 阶段 done → 保持展开（若此刻收起，用户会看到"刚填满就收起"）
    act(() => {
      useChatStreamStore.getState().setPlanProgress('s1', {
        stage: 'scout',
        status: 'done',
        kind: 'message',
        text: '侦察完成',
      });
    });
    expect(screen.getByTestId('fact-recon-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('fact-recon-list')).toBeInTheDocument();
  });

  it('done 后用户可手动收起', () => {
    seedLive('m1', { status: 'progress', facts: [{ text: '实时事实', source: '' }] });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    act(() => {
      useChatStreamStore.getState().setPlanProgress('s1', {
        stage: 'scout',
        status: 'done',
        kind: 'message',
        text: '侦察完成',
      });
    });
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('fact-recon-list')).not.toBeInTheDocument();
  });

  it('用户手动展开后不被自动策略覆盖', () => {
    seedLive('m1', { status: 'done', facts: [{ text: '实时事实', source: '' }] });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('fact-recon-list')).toBeInTheDocument();
  });

  it('实时清单优先于落库清单', () => {
    seedLive('m1', { facts: [{ text: '实时事实唯一', source: '' }] });
    render(<FactReconBlock sessionId="s1" messageId="m1" persistedFacts={PERSISTED} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-list').textContent).toContain('实时事实唯一');
    expect(screen.getByTestId('fact-recon-list').textContent).not.toContain('落库事实甲');
    expect(screen.getByTestId('fact-recon-count')).toHaveTextContent('1 条事实');
  });

  it('非流式气泡不吃实时数据（避免历史气泡重复渲染）', () => {
    seedLive('m1', { facts: [{ text: '实时事实唯一', source: '' }] });
    render(<FactReconBlock sessionId="s1" messageId="other" persistedFacts={PERSISTED} />);
    expect(screen.getByTestId('fact-recon-count')).toHaveTextContent('2 条事实');
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-list').textContent).not.toContain('实时事实唯一');
  });

  it('侦察过程是二级折叠，默认随侦察进行中展开', () => {
    seedLive('m1', { status: 'progress', lines: 3 });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    const toggle = screen.getByTestId('fact-recon-process-toggle');
    // 3 条 seed 过程行 + 收尾的「侦察完成」消息行 = 4
    expect(toggle).toHaveTextContent('侦察过程（4）');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getAllByTestId('fact-recon-process-line')).toHaveLength(4);
  });

  it('侦察过程可独立折叠', () => {
    seedLive('m1', { status: 'progress', lines: 2 });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    fireEvent.click(screen.getByTestId('fact-recon-process-toggle'));
    expect(screen.queryByTestId('fact-recon-process')).not.toBeInTheDocument();
  });

  it('后端截断时给出提示', () => {
    render(
      <FactReconBlock
        sessionId="s1"
        messageId="m1"
        persistedFacts={{
          facts: [{ text: '事实', source: '' }],
          fact_count: 1,
          truncated: true,
        }}
      />,
    );
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-truncated')).toBeInTheDocument();
  });

  it('来源 chip 按 source 关键字归类到 data-source-kind 属性', () => {
    render(
      <FactReconBlock
        sessionId="s1"
        messageId="m1"
        persistedFacts={{
          facts: [
            { text: 'a', source: 'src/foo.py' },
            { text: 'b', source: 'https://example.com/x' },
            { text: 'c', source: 'memory / 用户偏好' },
            { text: 'd', source: 'tool: read_file' },
            { text: 'e', source: '来自用户输入' },
          ],
          fact_count: 5,
        }}
      />,
    );
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    const chips = screen.getAllByTestId('fact-recon-source');
    expect(chips.map((c) => c.dataset.sourceKind)).toEqual([
      'file',
      'web',
      'memory',
      'tool',
      'other',
    ]);
  });

  it('有 sessionId 时展开态出现「事实账本」入口按钮', () => {
    render(<FactReconBlock sessionId="s1" messageId="m1" persistedFacts={PERSISTED} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-ledger-open')).toBeInTheDocument();
  });

  it('无 sessionId 时不渲染「事实账本」入口（账本以 sessionId 为 scope）', () => {
    render(<FactReconBlock sessionId={null} messageId="m1" persistedFacts={PERSISTED} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.queryByTestId('fact-recon-ledger-open')).not.toBeInTheDocument();
  });

  it('点击入口打开账本面板并透传 scope；关闭后卸载', () => {
    render(<FactReconBlock sessionId="s1" messageId="m1" persistedFacts={PERSISTED} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    fireEvent.click(screen.getByTestId('fact-recon-ledger-open'));
    const panel = screen.getByTestId('mock-fact-ledger-panel');
    expect(panel).toHaveAttribute('data-scope', 's1');
    fireEvent.click(screen.getByTestId('mock-ledger-close'));
    expect(screen.queryByTestId('mock-fact-ledger-panel')).not.toBeInTheDocument();
  });
});

describe('classifySource', () => {
  it('web: URL / web / 网页关键字', () => {
    expect(classifySource('https://arxiv.org/abs/2026.0101')).toBe('web');
    expect(classifySource('http://www.cnki.net/')).toBe('web');
    expect(classifySource('www.google.com')).toBe('web');
    expect(classifySource('网页来源')).toBe('web');
    expect(classifySource('internet search')).toBe('web');
  });

  it('memory: 记忆 / 用户偏好关键字', () => {
    expect(classifySource('memory')).toBe('memory');
    expect(classifySource('用户偏好')).toBe('memory');
    expect(classifySource('memories/user-profile')).toBe('memory');
  });

  it('tool: tool 关键字 / 工具名', () => {
    expect(classifySource('tool: grep')).toBe('tool');
    expect(classifySource('read_file(src/main.ts)')).toBe('tool');
    expect(classifySource('browser navigate to page')).toBe('tool');
  });

  it('file: 带扩展名或路径特征', () => {
    expect(classifySource('src/foo.py')).toBe('file');
    expect(classifySource('/abs/path.tsx')).toBe('file');
    expect(classifySource('docs/architecture.md')).toBe('file');
    expect(classifySource('config.json')).toBe('file');
  });

  it('other: 无法归类时', () => {
    expect(classifySource('')).toBe('other');
    expect(classifySource('unknown source')).toBe('other');
    expect(classifySource('来自用户输入')).toBe('other');
  });
});

// P1-4（2026-12-10）：结构化小节按组渲染。
describe('FactReconBlock — structured sections', () => {
  it('renders persisted sections grouped and hides the flat list', () => {
    const sectioned: ScoutFactsMeta = {
      facts: [
        { text: '甲', source: 'a' },
        { text: '入口', source: 'x.py:1' },
      ],
      fact_count: 2,
      sections: [
        { title: '关键事实', items: [{ text: '甲', source: 'a' }] },
        { title: '相关文件', items: [{ text: '入口', source: 'x.py:1' }] },
      ],
    };
    render(<FactReconBlock sessionId="s1" persistedFacts={sectioned} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-sections')).toBeInTheDocument();
    expect(screen.getByTestId('fact-recon-section-0')).toHaveTextContent('关键事实（1）');
    expect(screen.getByTestId('fact-recon-section-item-1-0')).toHaveTextContent('入口');
    expect(screen.queryByTestId('fact-recon-list')).toBeNull();
    expect(screen.getByTestId('fact-recon-count')).toHaveTextContent('2 条事实');
  });

  it('uses section totals in the header and hides the flat truncation banner', () => {
    const sectioned: ScoutFactsMeta = {
      // 扁平 facts 被后端截到 2 条并标记 truncated；sections 保留全量 3 条。
      facts: [
        { text: '甲', source: '' },
        { text: '乙', source: '' },
      ],
      fact_count: 2,
      truncated: true,
      sections: [
        {
          title: '关键事实',
          items: [
            { text: '甲', source: '' },
            { text: '乙', source: '' },
          ],
        },
        { title: '相关文件', items: [{ text: '入口', source: 'x.py:1' }] },
      ],
    };
    render(<FactReconBlock sessionId="s1" persistedFacts={sectioned} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-count')).toHaveTextContent('3 条事实');
    expect(screen.queryByTestId('fact-recon-truncated')).toBeNull();
  });
});

// P2-Y（2026-12-17）：影响简报结构化子块。
describe('FactReconBlock — impact brief', () => {
  beforeEach(() => {
    useChatStreamStore.setState({ sessions: {} });
  });

  it('renders persisted impact brief fields under Chinese labels', () => {
    const brief: ScoutFactsMeta = {
      facts: [{ text: '甲', source: 'a' }],
      fact_count: 1,
      impact_brief: {
        change_layer: ['commit-effect'],
        invariants: ['web 后端输出逐字不变', '不得改动 web 后端'],
        unresolved_questions: ['是否需要 UI 折叠'],
      },
      impact_seed: {
        tech_stack: ['Python'],
        build_commands: ['pytest'],
        test_frameworks: ['pytest'],
        terms: ['plan_preflight'],
        candidate_files: [
          {
            path: 'backend/orchestration/plan_preflight.py',
            language: 'python',
            lines: 823,
            matched_terms: ['plan_preflight'],
          },
        ],
        candidate_tests: ['backend/tests/unit/test_plan_preflight.py'],
      },
    };
    render(<FactReconBlock sessionId="s1" persistedFacts={brief} />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    const block = screen.getByTestId('fact-recon-impact-brief');
    expect(block).toHaveTextContent('影响简报');
    expect(block).toHaveTextContent('改动层级');
    expect(block).toHaveTextContent('commit-effect');
    expect(block).toHaveTextContent('不变量');
    expect(block).toHaveTextContent('web 后端输出逐字不变');
    expect(block).toHaveTextContent('未决问题');
    expect(block).toHaveTextContent('是否需要 UI 折叠');
  });

  it('renders impact brief from live scout detail', () => {
    seedLive('m1', { status: 'done', facts: [{ text: '实时事实', source: '' }] });
    act(() => {
      useChatStreamStore.getState().setPlanProgress('s1', {
        stage: 'scout',
        status: 'done',
        kind: 'message',
        text: '侦察完成',
        detail: {
          facts: [{ text: '实时事实', source: '' }],
          fact_count: 1,
          impact_brief: { change_layer: ['commit-effect'], objective: ['实时简报'] },
        },
      });
    });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-impact-brief')).toHaveTextContent('实时简报');
  });

  it('impact brief block absent when no brief exists', () => {
    render(
      <FactReconBlock
        sessionId="s1"
        messageId="m1"
        persistedFacts={{ facts: [{ text: '事实', source: '' }], fact_count: 1 }}
      />,
    );
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.queryByTestId('fact-recon-impact-brief')).toBeNull();
  });

  it('renders unchecked negative evidence from persisted facts', () => {
    const meta: ScoutFactsMeta = {
      facts: [{ text: '事实', source: '' }],
      fact_count: 1,
      unchecked: [{ text: '未能核实缓存 TTL', source: '未覆盖' }],
    };
    render(<FactReconBlock sessionId="s1" persistedFacts={meta} />);
    expect(screen.getByTestId('fact-recon-unchecked-count')).toHaveTextContent('1 项未检查');
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    const block = screen.getByTestId('fact-recon-unchecked');
    expect(block).toHaveTextContent('UNKNOWN_NOT_CHECKED');
    expect(screen.getByTestId('fact-recon-unchecked-item-0')).toHaveTextContent('未能核实缓存 TTL');
  });

  it('renders unchecked from live scout detail', () => {
    seedLive('m1', { status: 'done', facts: [{ text: '实时事实', source: '' }] });
    act(() => {
      useChatStreamStore.getState().setPlanProgress('s1', {
        stage: 'scout',
        status: 'done',
        kind: 'message',
        text: '侦察完成',
        detail: {
          facts: [{ text: '实时事实', source: '' }],
          fact_count: 1,
          unchecked: [{ text: '未覆盖的实时范围', source: '' }],
        },
      });
    });
    render(<FactReconBlock sessionId="s1" messageId="m1" />);
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-unchecked')).toHaveTextContent('未覆盖的实时范围');
  });

  it('unchecked-only persisted detail still renders block', () => {
    render(
      <FactReconBlock
        sessionId="s1"
        persistedFacts={{
          facts: [],
          fact_count: 0,
          unchecked: [{ text: '全部未检查', source: '' }],
        }}
      />,
    );
    expect(screen.getByTestId('fact-recon-block')).toBeInTheDocument();
    expect(screen.getByTestId('fact-recon-unchecked-count')).toHaveTextContent('1 项未检查');
    fireEvent.click(screen.getByTestId('fact-recon-toggle'));
    expect(screen.getByTestId('fact-recon-unchecked')).toHaveTextContent('全部未检查');
  });
});
