/**
 * r112: useFileUpload 单元测试——图片/文件分流、删除、粘贴。
 * 2026-11-15: 拖放入口统一到 useGlobalFileDrop，本 hook 不再持有拖放状态，
 * handleDrop / handleDragOver 用例随之移除（事件分流由 ChatInput.globalDrop 覆盖）。
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  CHAT_DOCUMENT_ACCEPT,
  CHAT_DOCUMENT_EXTENSIONS,
  CHAT_IMAGE_MIME_TYPES,
  LONG_PASTE_CHAR_THRESHOLD,
  MAX_ATTACHMENT_COUNT,
  MAX_ATTACHMENT_SIZE,
  buildPastedTextFileName,
  formatFileUploadJson,
  formatFileUploadSummary,
  preflightAttachment,
  shouldConvertPasteToAttachment,
  useFileUpload,
} from '../useFileUpload';

function makeFile(name: string, type: string, size = 100) {
  return { name, size, type } as File;
}

/** FileReader 在 jsdom 读 data URL 异步且依赖实现——mock 之，同步触发 onload */
function mockFileReader(readAs: 'dataurl' = 'dataurl') {
  const readers: Array<{ onload: (() => void) | null; result: string | null }> = [];
  const OriginalFileReader = global.FileReader;
  class FakeFileReader {
    onload: (() => void) | null = null;
    result: string | null = null;
    readAsDataURL() {
      readers.push(this);
      this.result = 'data:fake';
    }
    readAsText() {
      readers.push(this);
      this.result = 'text';
    }
  }
  vi.stubGlobal('FileReader', FakeFileReader);
  return () => {
    for (const r of readers) r.onload?.();
    void OriginalFileReader;
    void readAs;
  };
}

describe('useFileUpload', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it('addFile 走 files 通道并带上 dataUrl', async () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('a.txt', 'text/plain'));
    });
    act(() => {
      flush();
    });
    expect(result.current.files).toHaveLength(1);
    expect(result.current.files[0].name).toBe('a.txt');
    expect(result.current.files[0].dataUrl).toBe('data:fake');
  });

  it('addImage 走 images 通道', async () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addImage(makeFile('pic.png', 'image/png'));
    });
    act(() => {
      flush();
    });
    expect(result.current.images).toHaveLength(1);
    expect(result.current.files).toHaveLength(0);
  });

  it('addImage 拒绝非图片类型', () => {
    mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addImage(makeFile('a.txt', 'text/plain'));
    });
    expect(result.current.images).toHaveLength(0);
  });

  it('handlePaste 同时接收图片与文档文件', async () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    const imgItem = {
      kind: 'file',
      type: 'image/png',
      getAsFile: () => makeFile('p.png', 'image/png'),
    };
    const docItem = {
      kind: 'file',
      type: 'text/plain',
      getAsFile: () => makeFile('d.txt', 'text/plain'),
    };
    const textItem = { kind: 'string', type: 'text/plain', getAsFile: () => null };
    const clipboardData = { items: [imgItem, docItem, textItem] };
    const evt = { preventDefault: vi.fn(), clipboardData } as unknown as React.ClipboardEvent;
    act(() => {
      result.current.handlePaste(evt);
    });
    act(() => {
      flush();
    });
    expect(result.current.images.map((f) => f.name)).toEqual(['p.png']);
    expect(result.current.files.map((f) => f.name)).toEqual(['d.txt']);
    expect(evt.preventDefault).toHaveBeenCalled();
  });

  it('removeFile / removeImage 按下标删除', async () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('a.txt', 'text/plain'));
      result.current.addFile(makeFile('b.txt', 'text/plain'));
      result.current.addImage(makeFile('p.png', 'image/png'));
    });
    act(() => {
      flush();
    });
    act(() => {
      result.current.removeFile(0);
      result.current.removeImage(0);
    });
    expect(result.current.files.map((f) => f.name)).toEqual(['b.txt']);
    expect(result.current.images).toHaveLength(0);
  });

  it('clearAll 清空文件与图片', async () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('a.txt', 'text/plain'));
      result.current.addImage(makeFile('p.png', 'image/png'));
    });
    act(() => {
      flush();
    });
    act(() => {
      result.current.clearAll();
    });
    expect(result.current.files).toHaveLength(0);
    expect(result.current.images).toHaveLength(0);
  });

  // ── P2 (2026-11-04): 预检 ──────────────────────────────────────────────

  it('addFile 超过大小上限 → status=failed, reason=oversize', () => {
    mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('huge.py', 'text/plain', MAX_ATTACHMENT_SIZE + 1));
    });
    expect(result.current.files).toHaveLength(1);
    expect(result.current.files[0].status).toBe('failed');
    expect(result.current.files[0].reason).toBe('oversize');
  });

  it('addFile 不支持的扩展名 → status=failed, reason=unsupported', () => {
    mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('evil.exe', 'application/octet-stream'));
    });
    expect(result.current.files).toHaveLength(1);
    expect(result.current.files[0].status).toBe('failed');
    expect(result.current.files[0].reason).toBe('unsupported');
  });

  it('addFile 超过数量上限 → status=failed, reason=count_exceeded', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      for (let i = 0; i < MAX_ATTACHMENT_COUNT; i += 1) {
        result.current.addFile(makeFile(`a${i}.txt`, 'text/plain'));
      }
    });
    act(() => {
      flush();
    });
    expect(result.current.files).toHaveLength(MAX_ATTACHMENT_COUNT);
    act(() => {
      result.current.addFile(makeFile('overflow.txt', 'text/plain'));
    });
    expect(result.current.files).toHaveLength(MAX_ATTACHMENT_COUNT + 1);
    const overflow = result.current.files[MAX_ATTACHMENT_COUNT];
    expect(overflow.status).toBe('failed');
    expect(overflow.reason).toBe('count_exceeded');
  });

  it('同一批次内连续 addFile 也能执行数量上限（不依赖 effect 同步 ref）', () => {
    // 回归：filesRef 的 effect 同步要等渲染，批次内 addFile 串行调用会读到
    // 陈旧计数 → 绕过 MAX_ATTACHMENT_COUNT。修复后 ref 在每条 addFile 内
    // 同步更新，批次中第 11 条起应被拒绝。
    mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      for (let i = 0; i < MAX_ATTACHMENT_COUNT + 5; i += 1) {
        result.current.addFile(makeFile(`batch${i}.txt`, 'text/plain'));
      }
    });
    // 10 个 ok + 5 个 count_exceeded，总共 15 条（失败条目也占位以便用户看到原因）
    expect(result.current.files).toHaveLength(MAX_ATTACHMENT_COUNT + 5);
    const okCount = result.current.files.filter((f) => f.status !== 'failed').length;
    const failedCount = result.current.files.filter((f) => f.reason === 'count_exceeded').length;
    expect(okCount).toBe(MAX_ATTACHMENT_COUNT);
    expect(failedCount).toBe(5);
  });

  it('addFile 同名文件替换旧条目（静默）', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('dup.txt', 'text/plain'));
    });
    act(() => {
      flush();
    });
    const firstId = result.current.files[0].id;
    act(() => {
      result.current.addFile(makeFile('dup.txt', 'text/plain'));
    });
    expect(result.current.files).toHaveLength(1);
    expect(result.current.files[0].id).not.toBe(firstId);
    expect(result.current.files[0].status).not.toBe('failed');
  });

  it('images 和 files 共享计数上限', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      // 9 张图片 + 1 个文档 = 10
      for (let i = 0; i < MAX_ATTACHMENT_COUNT - 1; i += 1) {
        result.current.addImage(makeFile(`p${i}.png`, 'image/png'));
      }
      result.current.addFile(makeFile('d.txt', 'text/plain'));
    });
    act(() => {
      flush();
    });
    expect(result.current.images).toHaveLength(MAX_ATTACHMENT_COUNT - 1);
    expect(result.current.files).toHaveLength(1);
    act(() => {
      result.current.addFile(makeFile('extra.txt', 'text/plain'));
    });
    expect(result.current.files).toHaveLength(2);
    expect(result.current.files[1].status).toBe('failed');
    expect(result.current.files[1].reason).toBe('count_exceeded');
  });

  // H4 回归：FileReader.onerror 应把条目标为 failed + read_failed，
  // 而不是让 chip 永远停在 ready 状态。
  it('FileReader 读取出错 → status=failed, reason=read_failed', () => {
    // FileReader mock：同步触发 onerror 而非 onload
    class ErrorFileReader {
      onerror: (() => void) | null = null;
      onload: (() => void) | null = null;
      result: null = null;
      readAsDataURL() {
        // 异步触发 onerror，模拟真实 FileReader 行为
        queueMicrotask(() => this.onerror?.());
      }
    }
    vi.stubGlobal('FileReader', ErrorFileReader);

    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.addFile(makeFile('broken.txt', 'text/plain'));
    });
    // 初始状态：stub 已加入，status='ready'
    expect(result.current.files).toHaveLength(1);
    expect(result.current.files[0].status).toBe('ready');

    // 等待 queueMicrotask flush（readAsDataURL 内 onerror 异步触发）
    return new Promise<void>((resolve) => {
      setTimeout(() => {
        // 让 React 状态更新 flush
        act(() => {});
        expect(result.current.files[0].status).toBe('failed');
        expect(result.current.files[0].reason).toBe('read_failed');
        resolve();
      }, 0);
    });
  });
});

describe('preflightAttachment', () => {
  it('oversize / unsupported / duplicate / count_exceeded 各返回对应 reason', () => {
    const big = makeFile('big.txt', 'text/plain', MAX_ATTACHMENT_SIZE + 1);
    expect(preflightAttachment(big, [], 'file', 0)).toMatchObject({
      ok: false,
      reason: 'oversize',
    });
    const bad = makeFile('a.exe', 'application/octet-stream');
    expect(preflightAttachment(bad, [], 'file', 0)).toMatchObject({
      ok: false,
      reason: 'unsupported',
    });
    const dup = makeFile('a.txt', 'text/plain');
    expect(preflightAttachment(dup, [{ name: 'a.txt' }], 'file', 0)).toMatchObject({
      ok: false,
      reason: 'duplicate',
    });
    expect(preflightAttachment(dup, [], 'file', MAX_ATTACHMENT_COUNT)).toMatchObject({
      ok: false,
      reason: 'count_exceeded',
    });
    expect(preflightAttachment(dup, [], 'file', 0)).toEqual({ ok: true });
  });

  it('接受 pptx，并按 MIME 白名单拒绝不支持的图片格式', () => {
    const pptx = makeFile(
      'deck.pptx',
      'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    );
    expect(preflightAttachment(pptx, [], 'file', 0)).toEqual({ ok: true });
    expect(preflightAttachment(makeFile('pic.png', 'image/png'), [], 'image', 0)).toEqual({
      ok: true,
    });
    expect(preflightAttachment(makeFile('pic.bmp', 'image/bmp'), [], 'image', 0)).toMatchObject({
      ok: false,
      reason: 'unsupported',
    });
  });
});

describe('CHAT_DOCUMENT_EXTENSIONS', () => {
  it('包含基础文本格式', () => {
    for (const ext of ['txt', 'md', 'csv']) {
      expect(CHAT_DOCUMENT_EXTENSIONS.has(ext)).toBe(true);
    }
  });

  it('包含常见编程语言', () => {
    for (const ext of ['py', 'js', 'ts', 'java', 'go', 'rs', 'cpp']) {
      expect(CHAT_DOCUMENT_EXTENSIONS.has(ext)).toBe(true);
    }
  });

  it('包含二进制文档格式', () => {
    for (const ext of ['pdf', 'docx', 'xlsx', 'pptx']) {
      expect(CHAT_DOCUMENT_EXTENSIONS.has(ext)).toBe(true);
    }
  });

  it('文件选择器 accept 覆盖全部支持扩展名', () => {
    const accepted = new Set(CHAT_DOCUMENT_ACCEPT.split(','));
    for (const ext of CHAT_DOCUMENT_EXTENSIONS) {
      expect(accepted.has(`.${ext}`)).toBe(true);
    }
  });

  it('图片 MIME 白名单与后端同口径', () => {
    expect(Array.from(CHAT_IMAGE_MIME_TYPES).sort()).toEqual([
      'image/gif',
      'image/jpeg',
      'image/png',
      'image/webp',
    ]);
  });

  it('不包含图片格式（图片走 images 通道）', () => {
    for (const ext of ['png', 'jpg', 'gif', 'webp']) {
      expect(CHAT_DOCUMENT_EXTENSIONS.has(ext)).toBe(false);
    }
  });
});

describe('formatFileUploadSummary / formatFileUploadJson', () => {
  it('formats file upload state summary and JSON payload', () => {
    expect(formatFileUploadSummary([], [], false)).toBe('upload: 0 files · 0 images · 0 B · idle');
    const files = [{ name: 'doc.md', size: 120, type: 'text/markdown' }];
    const images = [{ name: 'pic.png', size: 380, type: 'image/png' }];
    expect(formatFileUploadSummary(files, images, true)).toBe(
      'upload: 1 files · 1 images · 500 B · drag-over',
    );
    const payload = JSON.parse(formatFileUploadJson(files, images, true));
    expect(payload).toEqual({
      fileCount: 1,
      imageCount: 1,
      totalBytes: 500,
      isDragOver: true,
      supportedExtensionCount: CHAT_DOCUMENT_EXTENSIONS.size,
    });
  });
});

describe('粘贴转换纯函数', () => {
  it('shouldConvertPasteToAttachment: 字数或行数超阈值才转附件', () => {
    expect(shouldConvertPasteToAttachment('a'.repeat(LONG_PASTE_CHAR_THRESHOLD - 1))).toBe(false);
    expect(shouldConvertPasteToAttachment('a'.repeat(LONG_PASTE_CHAR_THRESHOLD))).toBe(true);
    expect(shouldConvertPasteToAttachment('line\n'.repeat(18) + 'line')).toBe(false);
    expect(shouldConvertPasteToAttachment('line\n'.repeat(20))).toBe(true);
    expect(shouldConvertPasteToAttachment('   ')).toBe(false);
  });
  it('buildPastedTextFileName: 撞名时追加 -2/-3 后缀', () => {
    expect(buildPastedTextFileName([], '粘贴文本')).toBe('粘贴文本.txt');
    expect(buildPastedTextFileName([{ name: '粘贴文本.txt' }], '粘贴文本')).toBe('粘贴文本-2.txt');
    expect(
      buildPastedTextFileName([{ name: '粘贴文本.txt' }, { name: '粘贴文本-2.txt' }], '粘贴文本'),
    ).toBe('粘贴文本-3.txt');
  });
});

describe('长文本粘贴转附件', () => {
  function pasteEvent(text: string, withFile = false) {
    const preventDefault = vi.fn();
    const items = withFile
      ? [
          {
            kind: 'file',
            type: 'text/plain',
            getAsFile: () => makeFile('clip.txt', 'text/plain'),
          },
        ]
      : [];
    return {
      preventDefault,
      clipboardData: { items, getData: () => text },
    } as never;
  }

  it('超过阈值的长文本粘贴 → 转成 .txt 附件（走既有 files 通道）并阻止默认粘贴', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    const evt = pasteEvent('line\n'.repeat(300));
    act(() => {
      result.current.handlePaste(evt);
      flush();
    });
    expect((evt as { preventDefault: ReturnType<typeof vi.fn> }).preventDefault).toHaveBeenCalled();
    expect(result.current.files).toHaveLength(1);
    expect(result.current.files[0].type).toBe('text/plain');
    expect(result.current.files[0].name.endsWith('.txt')).toBe(true);
    expect(result.current.files[0].status).toBe('ready');
  });

  it('短文本粘贴保持默认行为（不拦截、不产生附件）', () => {
    const { result } = renderHook(() => useFileUpload());
    const evt = pasteEvent('hello world');
    act(() => {
      result.current.handlePaste(evt);
    });
    expect((evt as { preventDefault: ReturnType<typeof vi.fn> }).preventDefault).not.toHaveBeenCalled();
    expect(result.current.files).toHaveLength(0);
  });

  it('连续粘贴长文本 → 文件名自动去重（-2 后缀）', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      result.current.handlePaste(pasteEvent('x'.repeat(2001)));
      flush();
    });
    act(() => {
      result.current.handlePaste(pasteEvent('y'.repeat(2001)));
      flush();
    });
    expect(result.current.files).toHaveLength(2);
    expect(result.current.files[0].name).not.toBe(result.current.files[1].name);
    expect(result.current.files[1].name).toMatch(/-2\.txt$/);
  });

  it('剪贴板含文件时仍走原文件通道（不受长文本分支影响）', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    const evt = pasteEvent('x'.repeat(3000), true);
    act(() => {
      result.current.handlePaste(evt);
      flush();
    });
    expect(result.current.files.map((f) => f.name)).toEqual(['clip.txt']);
  });

  it('附件达到数量上限时超长粘贴不拦截（回退默认文本粘贴，不丢内容）', () => {
    const flush = mockFileReader();
    const { result } = renderHook(() => useFileUpload());
    act(() => {
      for (let i = 0; i < MAX_ATTACHMENT_COUNT; i += 1) {
        result.current.addFile(makeFile(`f${i}.txt`, 'text/plain'));
      }
      flush();
    });
    expect(result.current.files).toHaveLength(MAX_ATTACHMENT_COUNT);
    const evt = pasteEvent('z'.repeat(2001));
    act(() => {
      result.current.handlePaste(evt);
    });
    expect(
      (evt as { preventDefault: ReturnType<typeof vi.fn> }).preventDefault,
    ).not.toHaveBeenCalled();
    expect(result.current.files).toHaveLength(MAX_ATTACHMENT_COUNT);
  });

  it('clipboardData 缺少 getData 时不抛错', () => {
    const { result } = renderHook(() => useFileUpload());
    const evt = { preventDefault: vi.fn(), clipboardData: { items: [] } } as never;
    expect(() => {
      act(() => {
        result.current.handlePaste(evt);
      });
    }).not.toThrow();
  });
});
