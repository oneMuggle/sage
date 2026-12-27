/**
 * Tests for media:upload-attachment IPC handler.
 *
 * Verifies that backend errors (4xx/5xx with error_code + error fields)
 * are properly propagated to the renderer as thrown Error messages,
 * and (2026-12-24 regression) that the request is a well-formed multipart
 * body — the previous formdata-node v6 + node-fetch v2 combination
 * serialized to "[object FormData]" and every upload got HTTP 422.
 */

import {
  createServer,
  type IncomingHttpHeaders,
  type IncomingMessage,
  type ServerResponse,
} from 'http';
import type { AddressInfo, Socket } from 'net';
import { describe, expect, it, vi, beforeEach } from 'vitest';

// Mock node-fetch before importing the module under test. The once-
// implementations in the mocked unit tests below override this default;
// tests with no queued implementation forward to the REAL node-fetch so
// the multipart serialization is exercised end-to-end.
vi.mock('node-fetch', async (importOriginal) => {
  const actual = await importOriginal<typeof import('node-fetch')>();
  const actualDefault = actual.default as unknown as (...args: unknown[]) => unknown;
  return {
    ...actual,
    default: vi.fn((...args: unknown[]) => actualDefault(...args)),
  };
});

import fetch from 'node-fetch';
import { registerMediaIpc } from '../mediaIpc';

/** Helper to create a mock Response-like object */
function mockResponse(body: string | object, status: number) {
  const bodyStr = typeof body === 'string' ? body : JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => JSON.parse(bodyStr),
    text: async () => bodyStr,
  };
}

describe('mediaIpc — media:upload-attachment', () => {
  let handler: (...args: unknown[]) => unknown;
  let mockFetch: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.clearAllMocks();
    mockFetch = vi.mocked(fetch);

    // Capture the handler registered by registerMediaIpc
    const mockRegister = vi.fn((channel: string, h: (...args: unknown[]) => unknown) => {
      handler = h;
    });

    registerMediaIpc(
      mockRegister,
      () => 'http://127.0.0.1:8765',
      () => 'test-auth-token',
    );
  });

  const makePayload = () => ({
    buffer: new ArrayBuffer(100),
    filename: 'test.txt',
    contentType: 'text/plain',
  });

  it('returns media_ref on success (HTTP 200)', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          media_ref: { id: 'abc123' },
          api_url: '/api/v1/media/abc123',
          text: 'file content',
        },
        200,
      ) as unknown as import('node-fetch').Response,
    );

    const result = (await handler({}, makePayload())) as { media_ref: { id: string } };
    expect(result.media_ref.id).toBe('abc123');
  });

  it('throws error with backend message on HTTP 415 (unsupported_type)', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          error_code: 'unsupported_type',
          error: '不支持的文件类型: exe',
        },
        415,
      ) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('不支持的文件类型: exe');
  });

  it('throws error with backend message on HTTP 413 (too_large)', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          error_code: 'too_large',
          error: '文件过大 (30000000 bytes)，上限 25MB',
        },
        413,
      ) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('文件过大');
  });

  it('throws error with backend message on HTTP 422 (unsupported_encoding)', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          error_code: 'unsupported_encoding',
          error: '文本文件编码无法识别（支持 UTF-8 / GBK / GB18030）',
        },
        422,
      ) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('文本文件编码无法识别');
  });

  it('throws error with backend message on HTTP 422 (parse_failed)', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          error_code: 'parse_failed',
          error: '文档解析失败（格式损坏或内容过大）',
        },
        422,
      ) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('文档解析失败');
  });

  it('throws error with backend message on HTTP 504 (parse_timeout)', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          error_code: 'parse_timeout',
          error: '文档解析超时（文件可能过大或结构异常）',
        },
        504,
      ) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('文档解析超时');
  });

  it('throws generic error when error response has no error field', async () => {
    mockFetch.mockResolvedValueOnce(
      mockResponse('Internal Server Error', 500) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('Upload failed: HTTP 500');
  });

  it('throws error with backend message even on HTTP 200 if json.error present (backward compat)', async () => {
    // Backward compatibility: if backend still returns 200 + {error}, treat as failure
    mockFetch.mockResolvedValueOnce(
      mockResponse(
        {
          error: '未知错误（旧格式）',
        },
        200,
      ) as unknown as import('node-fetch').Response,
    );

    await expect(handler({}, makePayload())).rejects.toThrow('未知错误（旧格式）');
  });
});

describe('mediaIpc — real multipart serialization (regression: 2026-12-24)', () => {
  let handler: (...args: unknown[]) => unknown;

  /** 起本地 HTTP server 捕获原始请求；显式跟踪 socket 避免测试进程被挂起的连接拖住。 */
  const startServer = async (onRequest: (req: IncomingMessage, res: ServerResponse) => void) => {
    const sockets = new Set<Socket>();
    const server = createServer(onRequest);
    server.on('connection', (socket) => {
      sockets.add(socket);
      socket.on('close', () => sockets.delete(socket));
    });
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    const { port } = server.address() as AddressInfo;
    const close = () =>
      new Promise<void>((resolve) => {
        for (const socket of sockets) socket.destroy();
        server.close(() => resolve());
      });
    return { url: `http://127.0.0.1:${port}`, close };
  };

  const registerAgainst = (url: string, timeoutMs?: number) => {
    const mockRegister = vi.fn((_channel: string, h: (...args: unknown[]) => unknown) => {
      handler = h;
    });
    registerMediaIpc(
      mockRegister,
      () => url,
      () => 'test-token',
      timeoutMs,
    );
  };

  /** 捕获一次性上传请求的原始字节与头。 */
  const captureServer = async () => {
    const chunks: Buffer[] = [];
    let headers: IncomingHttpHeaders = {};
    const started = await startServer((req, res) => {
      headers = req.headers;
      req.on('data', (chunk: Buffer) => chunks.push(chunk));
      req.on('end', () => {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ media_ref: { id: 'abc123' }, api_url: '/api/v1/media/abc123' }));
      });
    });
    return {
      ...started,
      getHeaders: () => headers,
      getBody: () => Buffer.concat(chunks),
    };
  };

  const toArrayBuffer = (buf: Buffer): ArrayBuffer =>
    buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength) as ArrayBuffer;

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('sends well-formed multipart/form-data with the file field and UTF-8 filename', async () => {
    const server = await captureServer();
    registerAgainst(server.url);

    const payload = Buffer.from('这是一段粘贴文本 hello multipart 测试内容', 'utf8');
    const result = await handler(
      {},
      { buffer: toArrayBuffer(payload), filename: '粘贴文本.txt', contentType: 'text/plain' },
    );

    expect(result).toEqual({ media_ref: { id: 'abc123' }, api_url: '/api/v1/media/abc123' });
    const headers = server.getHeaders();
    const contentType = String(headers['content-type'] ?? '');
    const match = /^multipart\/form-data; boundary=(----sage-[0-9a-f]{32})$/.exec(contentType);
    expect(match).not.toBeNull();
    const boundary = match![1];
    expect(headers['x-sage-local-authorization']).toBe('Bearer test-token');

    const raw = server.getBody();
    const headerEnd = raw.indexOf('\r\n\r\n');
    expect(headerEnd).toBeGreaterThan(0);
    const headText = raw.subarray(0, headerEnd).toString('utf8');
    expect(headText.startsWith(`--${boundary}\r\n`)).toBe(true);
    expect(headText).toContain(
      'Content-Disposition: form-data; name="file"; filename="粘贴文本.txt"',
    );
    expect(headText).toContain('Content-Type: text/plain');
    const tail = Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8');
    expect(raw.subarray(raw.length - tail.length).equals(tail)).toBe(true);
    const receivedPayload = raw.subarray(headerEnd + 4, raw.length - tail.length);
    expect(receivedPayload.equals(payload)).toBe(true);
    await server.close();
  });

  it('preserves binary payload bytes exactly (no utf8 re-encoding)', async () => {
    const server = await captureServer();
    registerAgainst(server.url);

    const payload = Buffer.from([0x00, 0x01, 0x0d, 0x0a, 0xff, 0xfe, 0x2d, 0x2d, 0x20, 0x80]);
    await handler(
      {},
      {
        buffer: toArrayBuffer(payload),
        filename: 'blob.bin',
        contentType: 'application/octet-stream',
      },
    );

    const contentType = String(server.getHeaders()['content-type'] ?? '');
    const boundary = contentType.split('boundary=')[1];
    const raw = server.getBody();
    const headerEnd = raw.indexOf('\r\n\r\n');
    const tail = Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8');
    const receivedPayload = raw.subarray(headerEnd + 4, raw.length - tail.length);
    expect(receivedPayload.equals(payload)).toBe(true);
    await server.close();
  });

  it('rejects with a clear timeout error when the backend never responds', async () => {
    // 故意不回包 —— 模拟后端事件循环冻结（2026-12-24 事件中挂 6 分钟的场景）
    const server = await startServer(() => {
      /* accept, never respond */
    });
    registerAgainst(server.url, 50);

    await expect(
      handler({}, { buffer: new ArrayBuffer(8), filename: 'a.txt', contentType: 'text/plain' }),
    ).rejects.toThrow('Upload failed: request timeout after 50ms');
    await server.close();
  });
});
