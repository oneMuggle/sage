// @vitest-environment jsdom
/**
 * 引用接地徽章组件单测（P2-4，2026-12-12）。
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import type { CitationReportPayload } from '../../../shared/api/types';
import { CitationReportChip } from '../CitationReportChip';

afterEach(() => cleanup());

const baseReport: CitationReportPayload = {
  coverage: 0.62,
  sentences: 10,
  covered: 6,
  registered_count: 5,
  cited_count: 2,
  unknown_citations: [],
  unverified_count: 1,
  over_cited: 0,
  warnings: [],
  at: 1700000000000,
};

describe('CitationReportChip', () => {
  it('无报告 / 无检索来源时不渲染', () => {
    const { rerender } = render(<CitationReportChip report={null} />);
    expect(screen.queryByTestId('citation-report-chip')).toBeNull();
    rerender(<CitationReportChip report={{ ...baseReport, registered_count: 0 }} />);
    expect(screen.queryByTestId('citation-report-chip')).toBeNull();
  });

  it('渲染覆盖率并在展开后显示核对明细', () => {
    render(<CitationReportChip report={baseReport} />);
    const toggle = screen.getByTestId('citation-report-toggle');
    expect(toggle).toHaveTextContent('引用接地 62%');
    expect(screen.queryByTestId('citation-report-details')).toBeNull();

    fireEvent.click(toggle);
    const details = screen.getByTestId('citation-report-details');
    expect(details).toHaveTextContent('6/10 句标注了来源或 [unverified]');
    expect(details).toHaveTextContent('引用本轮来源 2/5 个');
    expect(details).toHaveTextContent('1 处 [unverified]');
    expect(details).toHaveTextContent('引用均来自本轮检索来源。');
  });

  it('存在未知引用时警示配色并列出 URL', () => {
    render(
      <CitationReportChip
        report={{
          ...baseReport,
          coverage: 0.4,
          unknown_citations: ['https://ghost.example/x'],
          warnings: ['答案引用了 1 个本轮未检索的 URL'],
        }}
      />,
    );
    const toggle = screen.getByTestId('citation-report-toggle');
    expect(toggle).toHaveTextContent('引用接地 40%');
    expect(toggle).toHaveClass('text-warning');
    fireEvent.click(toggle);
    expect(screen.getByTestId('citation-report-unknown')).toHaveTextContent(
      '未在本轮检索来源中：https://ghost.example/x',
    );
    expect(screen.getByTestId('citation-report-warning')).toHaveTextContent(
      '答案引用了 1 个本轮未检索的 URL',
    );
  });
});
