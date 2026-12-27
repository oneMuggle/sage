/**
 * 群视图板（Agent Hive P1-5）：成员 / 任务板 / 发言 / 复核 / 收口操作面板。
 *
 * 纯展示组件：所有动作经 props 回调上抛（页面/ store 负责调 API）。
 */
import { useState } from 'react';

import type {
  HiveOfferResponse,
  HiveRoomView,
  HiveTaskState,
} from '../../shared/api/hiveClient';
import { useI18n } from '../../shared/lib/i18n';

export interface HiveTaskChangeOpts {
  onRev?: string;
  by?: string;
}

export interface HiveRoomBoardProps {
  view: HiveRoomView;
  offer?: HiveOfferResponse | null;
  onRefresh: () => void;
  onAddTask: (title: string) => void;
  onChangeTask: (
    taskId: string,
    change: HiveTaskState,
    opts?: HiveTaskChangeOpts,
  ) => void;
  onSay: (text: string) => void;
  onTogglePause: () => void;
  onReview: (seatId: string, summary: string) => void;
  onFinish: () => void;
  onNextOffer: () => void;
}

const STATE_BADGE: Record<string, string> = {
  open: 'bg-bg-muted text-text-secondary',
  doing: 'bg-primary/15 text-primary',
  need: 'bg-warning/15 text-warning',
  done: 'bg-success/15 text-success',
};

const BTN =
  'px-2 py-0.5 rounded border border-border bg-bg-muted hover:bg-bg-hover text-text text-ui-2xs';
const INPUT =
  'px-2 py-1 rounded border border-border bg-bg text-text text-ui-sm';

export function HiveRoomBoard({
  view,
  offer,
  onRefresh,
  onAddTask,
  onChangeTask,
  onSay,
  onTogglePause,
  onReview,
  onFinish,
  onNextOffer,
}: HiveRoomBoardProps) {
  const { t } = useI18n();
  const [taskTitle, setTaskTitle] = useState('');
  const [sayText, setSayText] = useState('');
  const [reviewSeat, setReviewSeat] = useState(view.seat_order[0] ?? '');
  const [reviewSummary, setReviewSummary] = useState('');

  const statusLabel = view.finished
    ? t('hive.status.finished')
    : view.paused
      ? t('hive.status.paused')
      : t('hive.status.running');
  const firstSeat = view.seat_order[0] ?? '';
  const rounds = view.rounds ?? 0;
  const budget = view.round_budget ?? 0;

  const submitTask = () => {
    const title = taskTitle.trim();
    if (!title) return;
    onAddTask(title);
    setTaskTitle('');
  };
  const submitSay = () => {
    const text = sayText.trim();
    if (!text) return;
    onSay(text);
    setSayText('');
  };
  const submitReview = () => {
    const summary = reviewSummary.trim();
    if (!summary || !reviewSeat) return;
    onReview(reviewSeat, summary);
    setReviewSummary('');
  };

  return (
    <div className="space-y-4">
      <header className="flex items-center gap-2 flex-wrap">
        <h2 className="text-ui-lg font-semibold text-text">{view.title}</h2>
        <span className="px-2 py-0.5 rounded-full text-ui-2xs bg-bg-muted text-text-secondary">
          {statusLabel}
        </span>
        {budget > 0 && (
          <span className="text-ui-2xs text-text-muted">
            {t('hive.rounds')} {rounds}/{budget}
          </span>
        )}
        {view.review_complete && !view.finished && (
          <span className="px-2 py-0.5 rounded-full text-ui-2xs bg-success/15 text-success">
            {t('hive.reviewed')}
          </span>
        )}
        <div className="ml-auto flex items-center gap-1.5">
          <button type="button" onClick={onRefresh} className={BTN}>
            {t('hive.refresh')}
          </button>
          <button type="button" onClick={onTogglePause} className={BTN}>
            {view.paused ? t('hive.resume') : t('hive.pause')}
          </button>
          <button type="button" onClick={onNextOffer} className={BTN}>
            {t('hive.nextOffer')}
          </button>
          <button type="button" onClick={onFinish} className={BTN}>
            {t('hive.finish')}
          </button>
        </div>
      </header>

      {offer && (
        <div className="text-ui-xs text-text-secondary">
          {offer.offer
            ? `${offer.offer.task_id} → ${offer.offer.seat_id}（${offer.offer.why}）`
            : `${t('hive.noOffer')}${offer.reason ? `（${offer.reason}）` : ''}`}
        </div>
      )}

      <section>
        <h3 className="text-ui-xs font-medium text-text-muted mb-1.5">
          {t('hive.seats')}
        </h3>
        <ul className="flex flex-wrap gap-2">
          {view.seat_order.map((sid) => {
            const seat = view.seats[sid];
            return (
              <li
                key={sid}
                className="px-2 py-1 rounded border border-border bg-surface text-ui-xs text-text"
              >
                {sid} {seat?.name}（{seat?.agent_id}）
              </li>
            );
          })}
        </ul>
      </section>

      <section className="space-y-2">
        <h3 className="text-ui-xs font-medium text-text-muted">
          {t('hive.board')}
        </h3>
        {view.task_order.length === 0 ? (
          <div className="text-ui-xs text-text-muted">{t('hive.boardEmpty')}</div>
        ) : (
          <ul className="space-y-1.5">
            {view.task_order.map((tid) => {
              const task = view.tasks[tid];
              if (!task) return null;
              return (
                <li
                  key={tid}
                  className="flex items-center gap-2 px-2 py-1.5 rounded border border-border bg-surface text-ui-sm"
                >
                  <span
                    className={`px-1.5 py-0.5 rounded text-ui-3xs ${
                      STATE_BADGE[task.state] ?? 'bg-bg-muted text-text-secondary'
                    }`}
                  >
                    {task.state}
                  </span>
                  <span className="text-text">
                    {tid} {task.title}
                  </span>
                  {task.assignee && (
                    <span className="text-ui-2xs text-text-muted">
                      @{task.assignee}
                    </span>
                  )}
                  <span className="ml-auto flex items-center gap-1">
                    {task.state !== 'done' && (
                      <button
                        type="button"
                        className={BTN}
                        onClick={() =>
                          onChangeTask(tid, 'doing', {
                            onRev: task.rev,
                            by: firstSeat ? `seat:${firstSeat}` : undefined,
                          })
                        }
                      >
                        {t('hive.start')}
                      </button>
                    )}
                    {task.state !== 'done' && (
                      <button
                        type="button"
                        className={BTN}
                        onClick={() =>
                          onChangeTask(tid, 'done', {
                            onRev: task.rev,
                            by: task.assignee
                              ? `seat:${task.assignee}`
                              : undefined,
                          })
                        }
                      >
                        {t('hive.done')}
                      </button>
                    )}
                    {task.state === 'done' && (
                      <button
                        type="button"
                        className={BTN}
                        onClick={() =>
                          onChangeTask(tid, 'open', { onRev: task.rev })
                        }
                      >
                        {t('hive.reopen')}
                      </button>
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
        <div className="flex items-center gap-1.5">
          <input
            aria-label={t('hive.addTaskPlaceholder')}
            placeholder={t('hive.addTaskPlaceholder')}
            value={taskTitle}
            onChange={(e) => setTaskTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') submitTask();
            }}
            className={`${INPUT} flex-1`}
          />
          <button type="button" className={BTN} onClick={submitTask}>
            {t('hive.add')}
          </button>
        </div>
      </section>

      <section className="space-y-2">
        <h3 className="text-ui-xs font-medium text-text-muted">
          {t('hive.messages')}
        </h3>
        <ul className="space-y-1">
          {view.messages.slice(-20).map((msg, idx) => (
            <li
              key={msg.event_id ?? `${idx}-${msg.by}`}
              className="text-ui-xs text-text-secondary"
            >
              <span className="text-text-muted">{msg.by}：</span>
              {msg.text}
            </li>
          ))}
        </ul>
        <div className="flex items-center gap-1.5">
          <input
            aria-label={t('hive.sayPlaceholder')}
            placeholder={t('hive.sayPlaceholder')}
            value={sayText}
            onChange={(e) => setSayText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') submitSay();
            }}
            className={`${INPUT} flex-1`}
          />
          <button type="button" className={BTN} onClick={submitSay}>
            {t('hive.send')}
          </button>
        </div>
      </section>

      <section className="space-y-1.5">
        <div className="flex items-center gap-1.5">
          <select
            aria-label="review-seat"
            value={reviewSeat}
            onChange={(e) => setReviewSeat(e.target.value)}
            className={INPUT}
          >
            {view.seat_order.map((sid) => (
              <option key={sid} value={sid}>
                {sid} {view.seats[sid]?.name}
              </option>
            ))}
          </select>
          <input
            aria-label={t('hive.reviewPlaceholder')}
            placeholder={t('hive.reviewPlaceholder')}
            value={reviewSummary}
            onChange={(e) => setReviewSummary(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') submitReview();
            }}
            className={`${INPUT} flex-1`}
          />
          <button type="button" className={BTN} onClick={submitReview}>
            {t('hive.submitReview')}
          </button>
        </div>
      </section>
    </div>
  );
}
