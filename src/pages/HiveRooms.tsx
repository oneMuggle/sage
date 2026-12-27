/**
 * 群协作页（/hive，Agent Hive P1-5）：左侧群列表 + 开群表单，右侧群视图板。
 *
 * 状态来自 useHiveRoomStore；所有动作经 store 调 hiveClient（IPC）。
 */
import { useEffect, useState } from 'react';

import {
  parseHiveSeats,
  useHiveRoomStore,
} from '../entities/hive/hiveRoomStore';
import type { HiveOfferResponse, HiveTaskState } from '../shared/api/hiveClient';
import { useI18n } from '../shared/lib/i18n';
import { PageHeader } from '../shared/ui';
import {
  HiveRoomBoard,
  type HiveTaskChangeOpts,
} from '../widgets/hive/HiveRoomBoard';

/** 选中群后的自动刷新间隔（盯 conductor 驱动中的群实时推进）。 */
const HIVE_ROOM_POLL_MS = 5000;

export function HiveRooms() {
  const { t } = useI18n();
  const rooms = useHiveRoomStore((s) => s.rooms);
  const current = useHiveRoomStore((s) => s.current);
  const loading = useHiveRoomStore((s) => s.loading);
  const error = useHiveRoomStore((s) => s.error);
  const load = useHiveRoomStore((s) => s.load);
  const selectRoom = useHiveRoomStore((s) => s.selectRoom);
  const refreshCurrent = useHiveRoomStore((s) => s.refreshCurrent);
  const createRoom = useHiveRoomStore((s) => s.createRoom);
  const addTask = useHiveRoomStore((s) => s.addTask);
  const changeTask = useHiveRoomStore((s) => s.changeTask);
  const say = useHiveRoomStore((s) => s.say);
  const setPaused = useHiveRoomStore((s) => s.setPaused);
  const review = useHiveRoomStore((s) => s.review);
  const finish = useHiveRoomStore((s) => s.finish);
  const nextOffer = useHiveRoomStore((s) => s.nextOffer);

  const [newTitle, setNewTitle] = useState('');
  const [newSeats, setNewSeats] = useState('researcher, writer');
  const [eachMode, setEachMode] = useState(false);
  const [offer, setOffer] = useState<HiveOfferResponse | null>(null);

  useEffect(() => {
    void load();
  }, [load]);

  const currentRoomId = current?.room_id ?? null;
  useEffect(() => {
    if (!currentRoomId) return;
    const timer = window.setInterval(() => {
      void refreshCurrent();
    }, HIVE_ROOM_POLL_MS);
    return () => window.clearInterval(timer);
  }, [currentRoomId, refreshCurrent]);

  const stats = {
    running: rooms.filter((r) => r.status === 'open' && !Number(r.paused)).length,
    paused: rooms.filter(
      (r) => r.status !== 'finished' && !!Number(r.paused),
    ).length,
    finished: rooms.filter((r) => r.status === 'finished').length,
  };

  const handleCreate = async () => {
    const title = newTitle.trim();
    const seats = parseHiveSeats(newSeats);
    if (!title || seats.length === 0) return;
    const roomId = await createRoom(title, seats, eachMode);
    if (roomId) {
      setNewTitle('');
      setEachMode(false);
      setOffer(null);
    }
  };

  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      <PageHeader title={t('hive.title')} subtitle={t('hive.subtitle')} />
      <div className="flex-1 flex min-h-0">
        <aside className="w-72 border-r border-border overflow-y-auto p-3 space-y-3 shrink-0">
          <div className="space-y-1.5">
            <input
              aria-label={t('hive.createTitle')}
              placeholder={t('hive.createTitle')}
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void handleCreate();
              }}
              className="w-full px-2 py-1 rounded border border-border bg-bg text-text text-ui-sm"
            />
            <input
              aria-label={t('hive.createSeats')}
              placeholder={t('hive.createSeats')}
              value={newSeats}
              onChange={(e) => setNewSeats(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void handleCreate();
              }}
              className="w-full px-2 py-1 rounded border border-border bg-bg text-text text-ui-sm"
            />
            <label className="flex items-center gap-1.5 text-ui-xs text-text-secondary">
              <input
                type="checkbox"
                checked={eachMode}
                onChange={(e) => setEachMode(e.target.checked)}
              />
              {t('hive.createEach')}
            </label>
            <button
              type="button"
              onClick={() => void handleCreate()}
              className="px-2 py-1 rounded bg-primary text-text-inverse text-ui-sm hover:bg-primary-hover"
            >
              {t('hive.create')}
            </button>
          </div>

          <div className="text-ui-xs text-text-muted">{t('hive.rooms')}</div>
          <div className="text-ui-xs text-text-secondary">
            {t('hive.stats')}：{t('hive.status.running')} {stats.running} ·{' '}
            {t('hive.status.paused')} {stats.paused} ·{' '}
            {t('hive.status.finished')} {stats.finished}
          </div>
          {loading && <div className="text-ui-xs text-text-muted">…</div>}
          {error && (
            <div role="alert" className="text-ui-xs text-error">
              {t('hive.loadFailed')}: {error}
            </div>
          )}
          {!loading && rooms.length === 0 && (
            <div className="text-ui-xs text-text-muted">
              {t('hive.emptyRooms')}
            </div>
          )}
          <ul className="space-y-1">
            {rooms.map((room) => {
              const active = current?.room_id === room.room_id;
              return (
                <li key={room.room_id}>
                  <button
                    type="button"
                    onClick={() => {
                      setOffer(null);
                      void selectRoom(room.room_id);
                    }}
                    className={`w-full flex items-center gap-2 px-2 py-1.5 rounded border text-ui-sm text-left ${
                      active
                        ? 'border-primary bg-primary/10 text-text'
                        : 'border-border bg-surface text-text-secondary hover:bg-bg-hover'
                    }`}
                  >
                    <span className="truncate flex-1">{room.title}</span>
                    <span className="text-ui-3xs text-text-muted">
                      {room.status}
                      {Number(room.each) ? ' · each' : ''}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </aside>

        <main className="flex-1 overflow-y-auto p-4">
          {current ? (
            <HiveRoomBoard
              key={current.room_id}
              view={current}
              offer={offer}
              onRefresh={() => void refreshCurrent()}
              onAddTask={(title) => void addTask(current.room_id, title)}
              onChangeTask={(
                taskId: string,
                change: HiveTaskState,
                opts?: HiveTaskChangeOpts,
              ) => void changeTask(current.room_id, taskId, change, opts)}
              onSay={(text) => void say(current.room_id, text)}
              onTogglePause={() =>
                void setPaused(current.room_id, !current.paused)
              }
              onReview={(seatId, summary) =>
                void review(current.room_id, seatId, summary)
              }
              onFinish={() => void finish(current.room_id)}
              onNextOffer={() => {
                void (async () => {
                  setOffer(await nextOffer(current.room_id));
                })();
              }}
            />
          ) : (
            <div className="text-ui-sm text-text-muted">
              {t('hive.selectRoom')}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
