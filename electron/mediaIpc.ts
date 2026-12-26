/**
 * Media IPC handler — multipart file upload for chat attachments.
 *
 * Single channel:
 *   media:upload-attachment → multipart POST to /api/v1/chat/attachments
 *
 * Design notes:
 *   - Pure module (no top-level side effects).
 *   - Renderer sends ArrayBuffer + metadata; main process builds the
 *     multipart body and POSTs to backend (invokeBackend is JSON-only).
 *   - 2026-12-24: the multipart body is hand-built (same pattern as
 *     skillsIpc.ts / specialistIpc.ts). The previous formdata-node v6
 *     FormData + node-fetch v2 combination silently serialized to the
 *     literal string "[object FormData]" with Content-Type text/plain —
 *     node-fetch v2 only recognizes form-data's getBoundary() streams —
 *     so FastAPI rejected every upload with HTTP 422 (missing `file`).
 *   - Follows officeIpc.ts pattern: register function injected by main.ts.
 */

<<<<<<< HEAD
import { randomBytes } from 'node:crypto';

=======
import { randomBytes } from 'crypto';
>>>>>>> origin/main
import fetch from 'node-fetch';

import { logger } from './logger';

/**
 * Register signature: same shape as Electron's `ipcMain.handle`.
 */
export type RegisterIpcHandler = (
  channel: string,
  handler: (...args: unknown[]) => unknown,
) => void;

/** 上传请求默认超时：后端事件循环僵死时让附件胶囊及时变红，而不是无限转圈。 */
export const DEFAULT_UPLOAD_TIMEOUT_MS = 60_000;

<<<<<<< HEAD
=======
/** 把 ArrayBuffer（或结构化克隆后的 TypedArray）拷成 Buffer。 */
function toBuffer(buffer: ArrayBuffer): Buffer {
  if (ArrayBuffer.isView(buffer)) {
    const view = buffer as unknown as ArrayBufferView;
    return Buffer.from(view.buffer, view.byteOffset, view.byteLength);
  }
  return Buffer.from(new Uint8Array(buffer));
}

/**
 * 手工构造 multipart/form-data 请求体（字段名 `file`）。
 *
 * node-fetch v2 只认 form-data 包的 getBoundary() 流，不认识规格 FormData；
 * 直接传 FormData 会把 body 退化成 "[object FormData]" 字符串
 * （见文件头 2026-12-24 注释）。
 */
export function buildAttachmentMultipart(
  buffer: ArrayBuffer,
  filename: string,
  contentType: string,
): { body: Buffer; contentType: string } {
  const boundary = `----sage-${randomBytes(16).toString('hex')}`;
  // 文件名来自渲染进程 —— 剥掉会破坏 multipart 头结构的字符（防头注入）。
  const safeName = filename.replace(/[\r\n"]/gu, '_');
  const head = Buffer.from(
    `--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="${safeName}"\r\nContent-Type: ${contentType}\r\n\r\n`,
    'utf8',
  );
  const tail = Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8');
  return {
    body: Buffer.concat([head, toBuffer(buffer), tail]),
    contentType: `multipart/form-data; boundary=${boundary}`,
  };
}

>>>>>>> origin/main
/**
 * Register media IPC handlers.
 *
 * @param register - IPC registration function (ipcMain.handle in prod, stub in tests)
 * @param getBackendUrl - Returns backend base URL (e.g., 'http://127.0.0.1:8765')
 * @param getAuthToken - Returns auth token for backend requests
 * @param uploadTimeoutMs - Request timeout in ms (default 60s; tests inject small values)
 */
export function registerMediaIpc(
  register: RegisterIpcHandler,
  getBackendUrl: () => string,
  getAuthToken: () => string | undefined,
  uploadTimeoutMs: number = DEFAULT_UPLOAD_TIMEOUT_MS,
): void {
  // ── media:upload-attachment ─────────────────────────────────────────────
  // Multipart upload for chat attachments (audio files for ASR, etc.).
  // Renderer sends ArrayBuffer; we build the multipart body and POST to backend.
  register('media:upload-attachment', (async (
    _event: unknown,
    payload: { buffer: ArrayBuffer; filename: string; contentType: string },
  ): Promise<{ media_ref: unknown; api_url: string }> => {
    const backendUrl = getBackendUrl();
    const authToken = getAuthToken();

    if (!payload || !payload.buffer || !payload.filename) {
      throw new Error('media:upload-attachment: missing required payload fields');
    }

<<<<<<< HEAD
    // node-fetch 2 does not serialize WHATWG FormData. Encode exact bytes;
    // no ReadableStream/global fetch APIs absent in Electron 21 are required.
    if (typeof payload.filename !== 'string' || /[\r\n\0]/.test(payload.filename)) {
      throw new Error('Invalid attachment filename');
    }
    const filename = payload.filename.replace(/\\/g, '%5C').replace(/"/g, '%22');
    const contentType = payload.contentType || 'application/octet-stream';
    if (typeof contentType !== 'string' || !/^[a-zA-Z0-9!#$&^_.+-]+\/[a-zA-Z0-9!#$&^_.+-]+(?:;[ \t\x21-\x7e]*)?$/.test(contentType)) {
      throw new Error('Invalid attachment content type');
    }
    const boundary = 'sage-' + randomBytes(24).toString('hex');
    const body = Buffer.concat([
      Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="${filename}"\r\nContent-Type: ${contentType}\r\n\r\n`, 'utf8'),
      Buffer.from(payload.buffer),
      Buffer.from(`\r\n--${boundary}--\r\n`),
    ]);

    // Build headers (auth token if available)
    const headers: Record<string, string> = { 'Content-Type': `multipart/form-data; boundary=${boundary}`, 'Content-Length': String(body.length) };
    if (authToken) {
      headers['X-Sage-Local-Authorization'] = `Bearer ${authToken}`;
    }
    // Boundary and Content-Length correspond to the actual Buffer body.
=======
    const multipart = buildAttachmentMultipart(
      payload.buffer,
      payload.filename,
      payload.contentType || 'application/octet-stream',
    );

    // Build headers (auth token if available)
    const headers: Record<string, string> = { 'Content-Type': multipart.contentType };
    if (authToken) {
      headers['X-Sage-Local-Authorization'] = `Bearer ${authToken}`;
    }
>>>>>>> origin/main

    const url = `${backendUrl}/api/v1/chat/attachments`;
    logger.info('media:upload-attachment', {
      url,
      filename: payload.filename,
      size: payload.buffer.byteLength,
    });

    let resp: import('node-fetch').Response;
    try {
      resp = await fetch(url, {
        method: 'POST',
        headers,
<<<<<<< HEAD
        body,
=======
        body: multipart.body,
>>>>>>> origin/main
        timeout: uploadTimeoutMs,
      });
    } catch (err) {
      const type = (err as { type?: string } | null)?.type;
      if (type === 'request-timeout' || type === 'body-timeout') {
        logger.error('media:upload-attachment timeout', {
          filename: payload.filename,
          timeoutMs: uploadTimeoutMs,
        });
        throw new Error(`Upload failed: request timeout after ${uploadTimeoutMs}ms`);
      }
      throw err;
    }

    // 尝试解析 JSON（无论 HTTP 状态）—— 后端在 4xx/5xx 时返回 {error_code, error}
    let json: { media_ref?: unknown; api_url?: string; error?: string; error_code?: string };
    try {
      json = (await resp.json()) as typeof json;
    } catch {
      // JSON 解析失败 —— 回退到原始文本错误
      if (!resp.ok) {
        const text = await resp.text().catch(() => '');
        logger.error('media:upload-attachment failed', { status: resp.status, text });
        throw new Error(`Upload failed: HTTP ${resp.status} — ${text}`);
      }
      throw new Error('Upload failed: invalid JSON response');
    }

    // 向后兼容：如果后端仍返回 HTTP 200 + {error}，视为失败
    if (json && typeof json.error === 'string') {
      logger.error('media:upload-attachment backend error', {
        status: resp.status,
        error_code: json.error_code,
        error: json.error,
      });
      throw new Error(json.error);
    }

    if (!resp.ok) {
      logger.error('media:upload-attachment failed', { status: resp.status });
      throw new Error(`Upload failed: HTTP ${resp.status}`);
    }

    logger.info('media:upload-attachment success', { api_url: json.api_url });
    return { media_ref: json.media_ref, api_url: json.api_url ?? '' };
  }) as (...args: unknown[]) => unknown);
}
