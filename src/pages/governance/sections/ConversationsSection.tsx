import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, MessageSquarePlus, Search } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';

import {
  flattenSessionPages,
  projectQueryKeys,
  useProjectSessionsQuery,
} from '../../../features/project-type/useProjectQueries';
import { sessionApi } from '../../../shared/api/sessionApi';
import { useStore, type Session } from '../../../shared/lib/store';
import { formatRelativeTime } from '../../../shared/lib/utils';
import { Button } from '../../../shared/ui/Button';
import { Modal } from '../../../shared/ui/Modal';
import { TwoStepDelete } from '../../../widgets/sidebar/TwoStepDelete';
import type { GovernanceData } from '../useGovernanceProject';

import { OverviewSection } from './OverviewSection';

export interface ConversationsSectionProps {
  data: GovernanceData;
  onStartSession: () => void;
  onChangeTab: (tab: string) => void;
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

interface ConversationRowProps {
  session: Session;
  editing: boolean;
  draft: string;
  busy: boolean;
  onOpen: () => void;
  onStartRename: () => void;
  onDraftChange: (value: string) => void;
  onRename: () => void;
  onCancelRename: () => void;
  onTogglePin: () => void;
  onArchive: () => void;
  onMoveOut: () => void;
  onDelete: () => void;
}

function ConversationRow({
  session,
  editing,
  draft,
  busy,
  onOpen,
  onStartRename,
  onDraftChange,
  onRename,
  onCancelRename,
  onTogglePin,
  onArchive,
  onMoveOut,
  onDelete,
}: ConversationRowProps) {
  const skipBlurSave = useRef(false);
  return (
    <li
      data-testid="project-conversation-row"
      className="group flex items-center gap-2 rounded-md border border-transparent px-2.5 py-2 transition-colors hover:border-border hover:bg-muted/30"
    >
      {editing ? (
        <input
          autoFocus
          value={draft}
          onChange={(e) => onDraftChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur();
            if (e.key === 'Escape') {
              skipBlurSave.current = true;
              onCancelRename();
            }
          }}
          onBlur={() => {
            if (skipBlurSave.current) {
              skipBlurSave.current = false;
              return;
            }
            onRename();
          }}
          aria-label="会话标题"
          className="min-w-0 flex-1 rounded border border-input bg-background px-2 py-1 text-xs"
        />
      ) : (
        <button
          type="button"
          onClick={onOpen}
          className="min-w-0 flex-1 text-left"
          title={session.title || '未命名对话'}
        >
          <span className="flex items-center gap-1.5">
            {session.is_pinned && (
              <span className="shrink-0 rounded bg-primary/10 px-1 text-ui-2xs text-primary">
                置顶
              </span>
            )}
            <span className="truncate text-xs font-medium text-foreground">
              {session.title || '未命名对话'}
            </span>
          </span>
          <span className="mt-0.5 block text-ui-2xs text-muted-foreground">
            {formatRelativeTime(session.updated_at)}
            {session.message_count > 0 ? ` · ${session.message_count} 条消息` : ''}
          </span>
        </button>
      )}
      <div className="hidden shrink-0 items-center gap-1 group-hover:flex">
        {!editing && (
          <button
            type="button"
            onClick={onStartRename}
            disabled={busy}
            className="rounded px-1.5 py-0.5 text-ui-2xs text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            重命名
          </button>
        )}
        <button
          type="button"
          onClick={onTogglePin}
          disabled={busy}
          className="rounded px-1.5 py-0.5 text-ui-2xs text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          {session.is_pinned ? '取消置顶' : '置顶'}
        </button>
        <button
          type="button"
          onClick={onArchive}
          disabled={busy}
          className="rounded px-1.5 py-0.5 text-ui-2xs text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          归档
        </button>
        <button
          type="button"
          onClick={onMoveOut}
          disabled={busy}
          data-testid="project-conversation-move-out"
          className="rounded px-1.5 py-0.5 text-ui-2xs text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          移出项目
        </button>
        <TwoStepDelete
          data-testid="project-conversation-delete"
          label="删除"
          armedLabel="确认删除？"
          disabled={busy}
          onConfirm={onDelete}
          className="!h-5 !w-5 !px-1 [&>svg]:!h-3 [&>svg]:!w-3"
        />
      </div>
    </li>
  );
}

/**
 * 项目首页的“对话”章：项目内会话列表 + 新对话入口。
 * 治理类内容（原概览）折叠为“项目状态”，按需挂载，避免进入项目就触发
 * 健康检查等自动任务。
 */
export function ConversationsSection({
  data,
  onStartSession,
  onChangeTab,
}: ConversationsSectionProps) {
  const project = data.project;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const setCurrentSessionId = useStore((s) => s.setCurrentSessionId);
  const currentSessionId = useStore((s) => s.currentSessionId);
  const [search, setSearch] = useState('');
  const [statusOpen, setStatusOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [busySessionId, setBusySessionId] = useState<string | null>(null);
  const [attachOpen, setAttachOpen] = useState(false);
  const [attachLoading, setAttachLoading] = useState(false);
  const [attachSessions, setAttachSessions] = useState<Session[]>([]);
  const [attachQuery, setAttachQuery] = useState('');
  const [attachingId, setAttachingId] = useState<string | null>(null);

  const sessionsQuery = useProjectSessionsQuery(project?.id ?? '', search.trim());
  const sessions = flattenSessionPages(sessionsQuery.data);
  const total = sessionsQuery.data?.pages[0]?.total ?? sessions.length;

  useEffect(() => {
    if (!attachOpen || !project) return;
    let cancelled = false;
    setAttachLoading(true);
    setAttachQuery('');
    void sessionApi
      .list({ limit: 100 })
      .then((items) => {
        if (!cancelled) setAttachSessions(items);
      })
      .catch((err) => {
        if (!cancelled) {
          setAttachSessions([]);
          toast.error(`加载对话失败：${errorText(err)}`);
        }
      })
      .finally(() => {
        if (!cancelled) setAttachLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [attachOpen, project]);

  if (!project) return null;

  const refreshProjects = () =>
    queryClient.invalidateQueries({ queryKey: projectQueryKeys.all });

  const openSession = (session: Session) => {
    setCurrentSessionId(session.id);
    navigate('/chat');
  };

  const mutateSession = async (session: Session, action: () => Promise<unknown>, error: string) => {
    if (busySessionId) return;
    setBusySessionId(session.id);
    try {
      await action();
      await refreshProjects();
    } catch (err) {
      toast.error(`${error}：${errorText(err)}`);
    } finally {
      setBusySessionId(null);
    }
  };

  const saveRename = async (session: Session) => {
    const title = renameDraft.trim();
    setEditingId(null);
    if (!title || title === session.title) return;
    await mutateSession(session, () => sessionApi.rename(session.id, title), '重命名失败');
  };

  const attachSession = async (session: Session) => {
    if (attachingId) return;
    setAttachingId(session.id);
    try {
      await sessionApi.setProject(session.id, project.id);
      await refreshProjects();
      void useStore.getState().loadSessions(true);
      toast.success(`已将「${session.title || '未命名对话'}」移入项目`);
      setAttachOpen(false);
    } catch (err) {
      toast.error(`移入项目失败：${errorText(err)}`);
    } finally {
      setAttachingId(null);
    }
  };

  const attachCandidates = attachSessions.filter(
    (session) =>
      session.project_id !== project.id &&
      (!attachQuery.trim() ||
        session.title.toLowerCase().includes(attachQuery.trim().toLowerCase())),
  );

  return (
    <div className="space-y-3" data-testid="project-conversations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-sm font-semibold text-foreground">项目对话</div>
          <p className="text-xs text-muted-foreground">
            {total > 0 ? `共 ${total} 个对话` : '这个项目还没有对话'}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            onClick={() => setAttachOpen(true)}
            data-testid="project-conversations-attach"
          >
            移入已有对话
          </Button>
          <Button size="sm" onClick={onStartSession} data-testid="project-conversations-new">
            <MessageSquarePlus className="mr-1.5 h-3.5 w-3.5" />
            新对话
          </Button>
        </div>
      </div>

      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="搜索项目对话标题"
          data-testid="project-conversations-search"
          className="input w-full pl-8"
        />
      </div>

      {sessionsQuery.isLoading ? (
        <p className="py-6 text-center text-xs text-muted-foreground">正在加载对话...</p>
      ) : sessionsQuery.isError ? (
        <p className="py-6 text-center text-xs text-error">
          加载失败：{errorText(sessionsQuery.error)}
        </p>
      ) : sessions.length === 0 ? (
        <p className="py-6 text-center text-xs text-muted-foreground">
          {search.trim() ? '没有匹配的对话。' : '点击「新对话」开始这个项目的第一段对话。'}
        </p>
      ) : (
        <ul className="space-y-1" data-testid="project-conversation-list">
          {sessions.map((session) => (
            <ConversationRow
              key={session.id}
              session={session}
              editing={editingId === session.id}
              draft={renameDraft}
              busy={busySessionId === session.id}
              onOpen={() => openSession(session)}
              onStartRename={() => {
                setEditingId(session.id);
                setRenameDraft(session.title);
              }}
              onDraftChange={setRenameDraft}
              onRename={() => void saveRename(session)}
              onCancelRename={() => setEditingId(null)}
              onTogglePin={() =>
                void mutateSession(
                  session,
                  () => sessionApi.setPinned(session.id, !session.is_pinned),
                  '置顶状态更新失败',
                )
              }
              onArchive={() =>
                void mutateSession(
                  session,
                  () => sessionApi.setArchived(session.id, true),
                  '归档失败',
                )
              }
              onMoveOut={() =>
                void mutateSession(
                  session,
                  () => sessionApi.setProject(session.id, null),
                  '移出项目失败',
                )
              }
              onDelete={() =>
                void mutateSession(
                  session,
                  () => sessionApi.delete(session.id),
                  '删除失败',
                )
              }
            />
          ))}
        </ul>
      )}

      {sessionsQuery.hasNextPage && (
        <div className="flex justify-center">
          <Button
            size="sm"
            variant="ghost"
            disabled={sessionsQuery.isFetchingNextPage}
            onClick={() => void sessionsQuery.fetchNextPage()}
            data-testid="project-conversations-load-more"
          >
            {sessionsQuery.isFetchingNextPage ? '加载中…' : '加载更多对话'}
          </Button>
        </div>
      )}

      {currentSessionId && sessions.length === 0 && !search.trim() && !sessionsQuery.isLoading && (
        <p className="text-ui-2xs text-muted-foreground">当前对话不在这个项目下。</p>
      )}

      <div className="border-t border-border pt-3">
        <button
          type="button"
          onClick={() => setStatusOpen((open) => !open)}
          className="flex w-full items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
          data-testid="project-status-toggle"
          aria-expanded={statusOpen}
        >
          {statusOpen ? (
            <ChevronDown className="h-3.5 w-3.5" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" />
          )}
          项目状态与治理
        </button>
        {statusOpen && (
          <div className="mt-3" data-testid="project-status-panel">
            <OverviewSection
              data={data}
              onStartSession={onStartSession}
              onChangeTab={onChangeTab}
            />
          </div>
        )}
      </div>
      <Modal
        isOpen={attachOpen}
        onClose={() => setAttachOpen(false)}
        title="移入已有对话"
        footer={
          <div className="flex justify-end">
            <Button variant="ghost" size="sm" onClick={() => setAttachOpen(false)}>
              关闭
            </Button>
          </div>
        }
      >
        <div className="space-y-3" data-testid="attach-conversation-dialog">
          <input
            value={attachQuery}
            onChange={(e) => setAttachQuery(e.target.value)}
            placeholder="搜索对话标题"
            className="input w-full"
          />
          {attachLoading ? (
            <p className="py-4 text-center text-xs text-muted-foreground">正在加载对话...</p>
          ) : attachCandidates.length === 0 ? (
            <p className="py-4 text-center text-xs text-muted-foreground">
              没有可移入的对话。
            </p>
          ) : (
            <ul className="max-h-72 space-y-1 overflow-y-auto">
              {attachCandidates.map((session) => (
                <li
                  key={session.id}
                  className="flex items-center justify-between gap-2 rounded-md border border-border px-2.5 py-2"
                >
                  <div className="min-w-0">
                    <div className="truncate text-xs font-medium text-foreground">
                      {session.title || '未命名对话'}
                    </div>
                    <div className="text-ui-2xs text-muted-foreground">
                      {session.project_id ? '已在其他项目' : '未归属项目'}
                    </div>
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={attachingId === session.id}
                    onClick={() => void attachSession(session)}
                    data-testid="attach-conversation-confirm"
                  >
                    移入
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Modal>
    </div>
  );
}
