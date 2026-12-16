/**
 * 单环节工具：只根据研究问题生成论文大纲（不依赖 ideation 会话 / 写作会话）。
 *
 * 可选模板（缺省由 LLM / 规则自动选择）；关联项目时用其文献池做
 * source_keys 强校验（池外 key 进 rejected_keys）。
 */

import { useEffect, useState } from 'react';

import {
  researchWritingApi,
  type StandaloneOutlineResult,
  type WritingTemplateView,
} from '../../../shared/api/researchWritingApi';

export function OutlineTool({ projectId }: { projectId: string | null }) {
  const [question, setQuestion] = useState('');
  const [templates, setTemplates] = useState<WritingTemplateView[]>([]);
  const [templateId, setTemplateId] = useState('');
  const [result, setResult] = useState<StandaloneOutlineResult | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    researchWritingApi
      .listTemplates()
      .then((list) => {
        if (!cancelled) setTemplates(list);
      })
      .catch(() => {
        /* 模板列表仅用于选择，失败时走自动选择 */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const run = async () => {
    if (!question.trim() || running) return;
    setRunning(true);
    setError(null);
    try {
      setResult(
        await researchWritingApi.standaloneOutline({
          researchQuestion: question.trim(),
          templateId: templateId || null,
          projectId,
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : '大纲生成失败');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-medium text-text">生成大纲</h2>
          <p className="mt-0.5 text-xs text-text-muted">
            输入研究问题，直接生成论文大纲（章节 / 要点 / 文献绑定）。关联项目时用其文献池校验
            source_keys。
          </p>
        </div>
        <button
          className="shrink-0 rounded border border-border px-2 py-1 text-xs text-text hover:bg-bg-hover disabled:opacity-50"
          onClick={() => void run()}
          disabled={!question.trim() || running}
        >
          {running ? '生成中...' : result ? '重新生成' : '开始生成'}
        </button>
      </div>
      <div className="flex flex-col gap-2">
        <label className="text-xs font-medium text-text-muted">研究问题</label>
        <textarea
          className="h-24 w-full resize-y rounded-lg border border-border bg-bg-subtle px-3 py-2 text-sm text-text placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/50 disabled:opacity-50"
          placeholder="一句话描述你的研究问题/主题…"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          disabled={running}
        />
        <label className="flex items-center gap-2 text-xs text-text-muted">
          写作模板
          <select
            className="rounded border border-border bg-bg-subtle px-2 py-1 text-xs text-text focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
            value={templateId}
            onChange={(event) => setTemplateId(event.target.value)}
            disabled={running}
          >
            <option value="">自动选择（LLM / 规则）</option>
            {templates.map((template) => (
              <option key={template.id} value={template.id}>
                {template.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      {error && (
        <p className="rounded border border-error/30 bg-error/5 p-2 text-sm text-error">{error}</p>
      )}
      {result ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <span className="font-medium text-text">{result.title}</span>
            <span className="text-xs text-text-muted">模板 {result.template_id}</span>
            <span className="text-xs text-text-muted">参与文献 {result.paper_count} 篇</span>
          </div>
          {result.rejected_keys.length > 0 && (
            <p className="rounded border border-warning/30 bg-warning/10 p-2 text-xs text-warning">
              文献池外引用键已剔除：{result.rejected_keys.join(', ')}
            </p>
          )}
          <ol className="space-y-2">
            {result.sections.map((section) => (
              <li key={section.id} className="rounded border border-border bg-surface p-3">
                <div className="flex items-center gap-2">
                  <span className="rounded bg-bg px-1.5 py-0.5 font-mono text-xs text-text-muted">
                    {section.id}
                  </span>
                  <span className="text-sm font-medium text-text">{section.title}</span>
                  {section.source_keys.length > 0 && (
                    <span className="ml-auto text-xs text-text-muted">
                      来源 {section.source_keys.join(', ')}
                    </span>
                  )}
                </div>
                {section.summary && (
                  <p className="mt-1 text-xs text-text-muted">{section.summary}</p>
                )}
              </li>
            ))}
          </ol>
        </div>
      ) : !running ? (
        <p className="py-4 text-center text-sm text-text-muted">
          输入研究问题后点击「开始生成」开始。
        </p>
      ) : null}
    </div>
  );
}
