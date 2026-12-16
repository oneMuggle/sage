import { useEffect, useState } from 'react';

import { projectApi, type ProjectSummary } from '../../../shared/api/projectApi';
import { Button } from '../../../shared/ui/Button';
import { Modal } from '../../../shared/ui/Modal';

interface CascadeCounts {
  constraints: number | null;
  materials: number | null;
  milestones: number | null;
}

export interface DeleteProjectDialogProps {
  project: ProjectSummary | null;
  onClose: () => void;
  onConfirm: (project: ProjectSummary) => Promise<void>;
}

/**
 * 项目硬删除确认。project 删除会级联清掉资料/规则/里程碑/规程，
 * 归档才是“隐藏但保留”；这里把会消失的数量说清楚，避免误点。
 */
export function DeleteProjectDialog({ project, onClose, onConfirm }: DeleteProjectDialogProps) {
  const [counts, setCounts] = useState<CascadeCounts>({
    constraints: null,
    materials: null,
    milestones: null,
  });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!project) return;
    let cancelled = false;
    setCounts({ constraints: null, materials: null, milestones: null });
    void Promise.all([
      projectApi.listConstraints(project.id),
      projectApi.listMaterials(project.id),
      projectApi.listMilestones(project.id),
    ])
      .then(([constraints, materials, milestones]) => {
        if (cancelled) return;
        setCounts({
          constraints: constraints.length,
          materials: materials.length,
          milestones: milestones.length,
        });
      })
      .catch(() => {
        if (cancelled) return;
        setCounts({ constraints: null, materials: null, milestones: null });
      });
    return () => {
      cancelled = true;
    };
  }, [project]);

  if (!project) return null;

  const countText = (value: number | null) => (value === null ? '若干' : String(value));

  return (
    <Modal
      isOpen={Boolean(project)}
      onClose={onClose}
      title={`删除项目「${project.name}」？`}
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="ghost" size="sm" onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button
            variant="danger"
            size="sm"
            disabled={busy}
            data-testid="delete-project-confirm"
            onClick={async () => {
              setBusy(true);
              try {
                await onConfirm(project);
                onClose();
              } finally {
                setBusy(false);
              }
            }}
          >
            确认删除
          </Button>
        </div>
      }
    >
      <div className="space-y-2 text-xs text-text-secondary" data-testid="delete-project-dialog">
        <p>
          将同时删除这个项目的 {countText(counts.constraints)} 条规则、
          {countText(counts.materials)} 条资料、{countText(counts.milestones)} 个里程碑，以及项目规程版本。
        </p>
        <p>磁盘上的文件不会被删除，会话及其工作目录绑定会保留。此操作无法撤销。</p>
        <p className="rounded-md bg-muted/40 px-3 py-2">
          只想暂时隐藏项目，请返回并使用「归档项目」。
        </p>
      </div>
    </Modal>
  );
}
