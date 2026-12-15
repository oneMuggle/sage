/**
 * 导入已有稿件对话框：粘贴 Markdown/纯文本或读取 .md/.txt 文件，
 * 写入工作区当前稿（store.draft）。
 *
 * - 后端写作可用：先创建 assembled 写作会话（持久化 draft，定稿导出可用）；
 * - 本地回退模式（后端写作不可用）：仅写入 store.draft。
 */

import { type ChangeEvent, useEffect, useRef, useState } from 'react';

import { projectApi } from '../../../shared/api/projectApi';
import { researchWritingApi } from '../../../shared/api/researchWritingApi';
import { Button, Input } from '../../../shared/ui';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../../shared/ui/Dialog/Dialog';
import { useResearchWorkspaceStore } from '../researchWorkspaceStore';

interface DraftImportDialogProps {
  open: boolean;
  onClose: () => void;
  /** 导入成功回调；persisted=已写入后端写作会话（本地回退模式为 false）。 */
  onImported?: (persisted: boolean) => void;
}

export function DraftImportDialog({ open, onClose, onImported }: DraftImportDialogProps) {
  const activeProjectId = useResearchWorkspaceStore((s) => s.activeProjectId);
  const setDraft = useResearchWorkspaceStore((s) => s.setDraft);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setTitle('');
    setContent('');
    setError(null);
    setBusy(false);
  }, [open]);

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const text = typeof reader.result === 'string' ? reader.result : '';
      setContent(text);
      setTitle((prev) => prev.trim() || file.name.replace(/\.[^.]+$/, ''));
    };
    reader.onerror = () => setError('文件读取失败');
    reader.readAsText(file);
    event.target.value = '';
  };

  const handleSubmit = async () => {
    const draft = content.trim();
    if (!draft || busy) return;
    setBusy(true);
    setError(null);
    try {
      let backendAvailable = false;
      try {
        await researchWritingApi.listTemplates();
        backendAvailable = true;
      } catch {
        backendAvailable = false;
      }
      let persisted = false;
      if (backendAvailable && activeProjectId) {
        const workspacePath = await projectApi.getLocation(activeProjectId);
        await researchWritingApi.importDraft({
          workspacePath,
          workspaceId: activeProjectId,
          title: title.trim() || undefined,
          draft,
        });
        persisted = true;
      }
      setDraft(draft);
      onImported?.(persisted);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '导入失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>导入已有稿件</DialogTitle>
          <DialogDescription>
            将已有论文稿写入工作区当前稿，用于完整性自检 / 模拟审稿 / 定稿。引用标记沿用 [cite:key]
            写法。
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-2">
          <Input
            placeholder="稿件标题（可选，默认取正文首个标题）"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            disabled={busy}
          />
          <textarea
            className="h-48 w-full resize-y rounded-lg border border-border bg-bg-subtle px-3 py-2 text-sm text-text placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/50 disabled:opacity-50"
            placeholder="粘贴 Markdown / 纯文本稿件…"
            value={content}
            onChange={(event) => setContent(event.target.value)}
            disabled={busy}
          />
          <label className="flex items-center gap-2 text-xs text-text-muted">
            <input
              ref={fileInputRef}
              type="file"
              accept=".md,.markdown,.txt,text/markdown,text/plain"
              className="text-xs"
              onChange={handleFileChange}
              disabled={busy}
            />
            或选择 .md / .txt 文件读取
          </label>
        </div>
        {error && (
          <p className="rounded border border-error/30 bg-error/5 p-2 text-xs text-error">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button
            variant="primary"
            onClick={() => void handleSubmit()}
            disabled={busy || !content.trim()}
          >
            {busy ? '导入中...' : '导入稿件'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
