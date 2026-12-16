import { useMemo } from 'react';

import type { BranchEntry, SessionWorktree } from '../../shared/api/worktreeApi';
import { useOptionalT } from '../../shared/lib/i18n';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../../shared/ui/Select/Select';

export type WorktreeMode = 'none' | 'new' | 'open';

export interface WorktreePickerValue {
  mode: WorktreeMode;
  branch: string | null;
  worktreeId: string | null;
}

export interface WorktreePickerProps {
  mode: WorktreeMode;
  branch: string | null;
  worktreeId: string | null;
  onChange: (value: WorktreePickerValue) => void;
  branches: BranchEntry[];
  worktrees: SessionWorktree[];
}

export function WorktreePicker({
  mode,
  branch,
  worktreeId,
  onChange,
  branches,
  worktrees,
}: WorktreePickerProps) {
  const t = useOptionalT();
  // 过滤掉已被 worktree 检出的分支（不能重复检出）
  const availableBranches = useMemo(() => {
    return branches.filter((b) => !b.worktreePath);
  }, [branches]);

  const activeWorktrees = useMemo(() => {
    return worktrees.filter((wt) => wt.status === 'active');
  }, [worktrees]);

  const handleModeChange = (newMode: string) => {
    onChange({
      mode: newMode as WorktreeMode,
      branch: null,
      worktreeId: null,
    });
  };

  const handleBranchChange = (newBranch: string) => {
    onChange({
      mode: 'new',
      branch: newBranch,
      worktreeId: null,
    });
  };

  const handleWorktreeChange = (newWorktreeId: string) => {
    onChange({
      mode: 'open',
      branch: null,
      worktreeId: newWorktreeId,
    });
  };

  return (
    <div className="flex items-center gap-2 shrink-0">
      <Select value={mode} onValueChange={handleModeChange}>
        <SelectTrigger aria-label={t('welcome.worktree.mode_aria')} className="w-40">
          <SelectValue placeholder={t('welcome.worktree.mode_placeholder')} />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="none">{t('welcome.worktree.mode_none')}</SelectItem>
          <SelectItem value="new">{t('welcome.worktree.mode_new')}</SelectItem>
          <SelectItem value="open">{t('welcome.worktree.mode_open')}</SelectItem>
        </SelectContent>
      </Select>

      {mode === 'new' && (
        <Select value={branch ?? ''} onValueChange={handleBranchChange}>
          <SelectTrigger aria-label={t('welcome.worktree.branch_aria')} className="w-48">
            <SelectValue placeholder={t('welcome.worktree.branch_placeholder')} />
          </SelectTrigger>
          <SelectContent>
            {availableBranches.length > 0 ? (
              availableBranches.map((b) => (
                <SelectItem key={b.name} value={b.name}>
                  {b.name}
                </SelectItem>
              ))
            ) : (
              <div className="px-2 py-1.5 text-sm text-muted">
                {t('welcome.worktree.branch_empty')}
              </div>
            )}
          </SelectContent>
        </Select>
      )}

      {mode === 'open' && (
        <Select value={worktreeId ?? ''} onValueChange={handleWorktreeChange}>
          <SelectTrigger aria-label={t('welcome.worktree.pick_aria')} className="w-48">
            <SelectValue placeholder={t('welcome.worktree.pick_placeholder')} />
          </SelectTrigger>
          <SelectContent>
            {activeWorktrees.length > 0 ? (
              activeWorktrees.map((wt) => (
                <SelectItem key={wt.id} value={wt.id}>
                  {wt.branchName ?? wt.worktreePath.split('/').pop()}
                </SelectItem>
              ))
            ) : (
              <div className="px-2 py-1.5 text-sm text-muted">{t('welcome.worktree.empty')}</div>
            )}
          </SelectContent>
        </Select>
      )}
    </div>
  );
}
