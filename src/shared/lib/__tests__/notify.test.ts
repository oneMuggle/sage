import { toast } from 'sonner';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MAX_VISIBLE_TOASTS, notify, type NotifyTone } from '../notify';

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
  },
}));

describe('notify() 统一通知封装', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('四档 tone 分派到对应的 sonner toast 方法', () => {
    const tones: NotifyTone[] = ['success', 'error', 'info', 'warning'];
    for (const tone of tones) {
      notify[tone](`${tone} 消息`);
    }
    expect(toast.success).toHaveBeenCalledWith('success 消息', {});
    expect(toast.error).toHaveBeenCalledWith('error 消息', {});
    expect(toast.info).toHaveBeenCalledWith('info 消息', {});
    expect(toast.warning).toHaveBeenCalledWith('warning 消息', {});
  });

  it('dedupeKey 映射为 sonner id（同键替换）', () => {
    notify.error('保存失败', { dedupeKey: 'save-fail' });
    expect(toast.error).toHaveBeenCalledWith('保存失败', { id: 'save-fail' });
  });

  it('description 与 duration 透传', () => {
    notify.info('已同步', { description: '3 条记录', duration: 6000 });
    expect(toast.info).toHaveBeenCalledWith('已同步', { description: '3 条记录', duration: 6000 });
  });

  it('未传的 option 键不出现在第二参里', () => {
    notify.warning('注意', { duration: 2000 });
    expect(toast.warning).toHaveBeenCalledWith('注意', { duration: 2000 });
  });

  it('MAX_VISIBLE_TOASTS 为 4', () => {
    expect(MAX_VISIBLE_TOASTS).toBe(4);
  });
});
