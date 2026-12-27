import { describe, expect, it, vi, beforeEach } from 'vitest';
import { resolve } from 'node:path';
import { COMMAND_ROUTES, UnknownIpcCommandError } from '../commands';

// ===== Skills IPC (Task 4: PR-C load-new + T-4b directory import) =====
//
// The skills IPC module (`electron/skillsIpc.ts`) is a pure module that
// takes an injected `register(channel, handler)` function so we can mock
// electron without booting the runtime. Tests assert that:
//   - all 5 channels are registered with the right name
//   - pick-files delegates to dialog.showOpenDialog + handles cancel
//   - rescan + import forward to backend via injected fetch
//   - import error response surfaces detail.type as message
//   - pick-directory stores picked dir and returns realpath (or null)
//   - import-directory builds multipart with posix relative-path filenames

// `vi.mock` is hoisted to the top of the file by Vitest — before any
// imports. The factory closure cannot reference top-level `const`s
// declared below (TDZ error). Use `vi.hoisted` to safely declare the
// shared mocks the factory references.
const mocks = vi.hoisted(() => ({
  dialog: { showOpenDialog: vi.fn() },
  BrowserWindow: { getFocusedWindow: vi.fn(() => null) },
  fs: {
    readFileSync: vi.fn(),
    lstatSync: vi.fn(),
    realpathSync: vi.fn((path: string) => path),
    readdirSync: vi.fn<() => string[]>(),
  },
}));

vi.mock('electron', () => ({
  dialog: mocks.dialog,
  BrowserWindow: mocks.BrowserWindow,
}));

// Mock fs so the import handler doesn't hit the real filesystem when
// tests pass fake paths like '/path/a.md'. We include `__esModule: true`
// + `default` so Vitest's ESM/CJS interop doesn't trip on the partial
// mock — Node's fs is a CJS module and `import { readFileSync } from 'fs'`
// relies on Node's default-export interop.
vi.mock('fs', () => ({
  __esModule: true,
  default: {
    readFileSync: mocks.fs.readFileSync,
    lstatSync: mocks.fs.lstatSync,
    realpathSync: mocks.fs.realpathSync,
    readdirSync: mocks.fs.readdirSync,
  },
  readFileSync: mocks.fs.readFileSync,
  lstatSync: mocks.fs.lstatSync,
  realpathSync: mocks.fs.realpathSync,
  readdirSync: mocks.fs.readdirSync,
}));

// Injectable register fn captures all ipcMain.handle calls.
const registeredHandlers = new Map<string, (...args: unknown[]) => unknown>();
function fakeRegister(channel: string, handler: (...args: unknown[]) => unknown): void {
  registeredHandlers.set(channel, handler);
}

// Provide a stubbed fetch the rescan/import handlers will pick up.
const mockFetch = vi.fn();

import { registerSkillsIpc } from '../skillsIpc';

describe('skills IPC (PR-C)', () => {
  beforeEach(() => {
    registeredHandlers.clear();
    mocks.dialog.showOpenDialog.mockReset();
    mocks.BrowserWindow.getFocusedWindow.mockReset();
    mocks.BrowserWindow.getFocusedWindow.mockReturnValue(null);
    mocks.fs.readFileSync.mockReset();
    mocks.fs.lstatSync.mockReset();
    mocks.fs.realpathSync.mockReset();
    mocks.fs.readdirSync.mockReset();
    mocks.fs.realpathSync.mockImplementation((path: string) => path);
    mocks.fs.readdirSync.mockReturnValue([]);
    mocks.fs.lstatSync.mockReturnValue({
      isFile: () => true,
      isSymbolicLink: () => false,
      size: 10,
    });
    mocks.fs.readFileSync.mockReturnValue(Buffer.from('# content'));
    mockFetch.mockReset();
    (global as unknown as { fetch: typeof mockFetch }).fetch = mockFetch;
    registerSkillsIpc(fakeRegister);
  });

  it('registers all 5 channels (T-4b: pick-directory + import-directory)', () => {
    expect(registeredHandlers.has('skills:pick-files')).toBe(true);
    expect(registeredHandlers.has('skills:rescan')).toBe(true);
    expect(registeredHandlers.has('skills:import')).toBe(true);
    expect(registeredHandlers.has('skills:pick-directory')).toBe(true);
    expect(registeredHandlers.has('skills:import-directory')).toBe(true);
  });

  it('pick-files returns paths from dialog', async () => {
    const selectedPaths = [resolve('path', 'a.md'), resolve('path', 'b.md')];
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: selectedPaths,
    });
    const handler = registeredHandlers.get('skills:pick-files')!;
    const result = await handler({});
    expect(result).toEqual(selectedPaths);
    expect(mocks.dialog.showOpenDialog).toHaveBeenCalledTimes(1);
  });

  it('pick-files returns null on cancel', async () => {
    mocks.dialog.showOpenDialog.mockResolvedValue({ canceled: true, filePaths: [] });
    const handler = registeredHandlers.get('skills:pick-files')!;
    const result = await handler({});
    expect(result).toBeNull();
  });

  it('rescan POSTs to backend /api/v1/skills/rescan and returns JSON', async () => {
    const mockResponse = {
      loaded: [{ name: 'a', source: 'skillmd', path: '/p/a/SKILL.md' }],
      skipped: [],
      total_loaded: 1,
    };
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => mockResponse,
    });

    const handler = registeredHandlers.get('skills:rescan')!;
    const result = await handler({});

    expect(result).toEqual(mockResponse);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toContain('/api/v1/skills/rescan');
    expect(init.method).toBe('POST');
  });

  it('rescan throws on non-OK HTTP response with status', async () => {
    mockFetch.mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({ detail: { type: 'internal', message: 'boom' } }),
    });

    const handler = registeredHandlers.get('skills:rescan')!;
    await expect(handler({})).rejects.toThrow(/500/);
  });

  it('import posts multipart FormData with file blobs', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        imported: [{ name: 'a', path: '/p/a/SKILL.md' }],
        skipped: [],
      }),
    });

    mocks.dialog.showOpenDialog.mockResolvedValue({ canceled: false, filePaths: ['/path/a.md'] });
    await registeredHandlers.get('skills:pick-files')!({});
    const handler = registeredHandlers.get('skills:import')!;
    const result = (await handler({}, ['/path/a.md'])) as {
      imported: Array<{ name: string; path: string }>;
      skipped: Array<{ name: string; reason: string }>;
    };

    expect(result.imported).toHaveLength(1);
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toContain('/api/v1/skills/import');
    expect(init.method).toBe('POST');
    // body is a Node 16-compatible multipart byte buffer with an explicit boundary.
    const body = init.body as Buffer;
    expect(Buffer.isBuffer(body)).toBe(true);
    expect(init.headers['Content-Type']).toMatch(/^multipart\/form-data; boundary=----sage-/);
    expect(body.toString('utf8')).toContain('name="files"; filename="a.md"');
    expect(body.toString('utf8')).toContain('# content');
    const contentType = init.headers['Content-Type'] as string;
    const boundary = contentType.match(/boundary=([^;]+)/)?.[1];
    expect(boundary).toBeTruthy();
    expect(body.subarray(-Buffer.byteLength(`--${boundary}--\r\n`))).toEqual(
      Buffer.from(`--${boundary}--\r\n`),
    );
    expect(body.subarray(-Buffer.byteLength(`--${boundary}--\r\n`)).toString('utf8')).not.toContain(
      '\\\\r\\\\n',
    );
  });

  it('import rejects a batch over the file count limit before fetching', async () => {
    const paths = Array.from({ length: 101 }, (_, index) => `/path/${index}.md`);
    mocks.dialog.showOpenDialog.mockResolvedValue({ canceled: false, filePaths: paths });
    await registeredHandlers.get('skills:pick-files')!({});

    await expect(registeredHandlers.get('skills:import')!({})).rejects.toThrow(/too many files/);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('import rejects a batch over the total size limit before fetching', async () => {
    mocks.fs.lstatSync.mockReturnValue({
      isFile: () => true,
      isSymbolicLink: () => false,
      size: 600 * 1024,
    });
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: Array.from({ length: 18 }, (_, index) => `/path/${index}.md`),
    });
    await registeredHandlers.get('skills:pick-files')!({});

    await expect(registeredHandlers.get('skills:import')!({})).rejects.toThrow(/batch too large/);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('import handles 400 response with detail.type as error', async () => {
    mockFetch.mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ detail: { type: 'invalid_request', message: 'no files' } }),
    });

    const handler = registeredHandlers.get('skills:import')!;
    mocks.dialog.showOpenDialog.mockResolvedValue({ canceled: false, filePaths: ['/path/a.md'] });
    await registeredHandlers.get('skills:pick-files')!({});
    await expect(handler({}, ['/path/a.md'])).rejects.toThrow(/invalid_request/);
  });

  it('import handles 500 response with detail.type as error', async () => {
    mockFetch.mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({ detail: { type: 'no_skills_dir', message: 'cannot create' } }),
    });

    const handler = registeredHandlers.get('skills:import')!;
    mocks.dialog.showOpenDialog.mockResolvedValue({ canceled: false, filePaths: ['/path/a.md'] });
    await registeredHandlers.get('skills:pick-files')!({});
    await expect(handler({}, ['/path/a.md'])).rejects.toThrow(/no_skills_dir/);
  });

  // ── T-4b: skills:pick-directory ──────────────────────────────────────────

  it('pick-directory returns picked directory realpath', async () => {
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: ['/tmp/skill-dir'],
    });
    // lstatSync default is isFile:true — override to isDirectory:true for the picked path
    mocks.fs.lstatSync.mockReturnValue({
      isFile: () => false,
      isDirectory: () => true,
      isSymbolicLink: () => false,
      size: 0,
    });
    const handler = registeredHandlers.get('skills:pick-directory')!;
    const result = await handler({});
    expect(result).toBe(resolve('/tmp/skill-dir'));
    expect(mocks.dialog.showOpenDialog).toHaveBeenCalledTimes(1);
  });

  it('pick-directory returns null on cancel', async () => {
    mocks.dialog.showOpenDialog.mockResolvedValue({ canceled: true, filePaths: [] });
    const handler = registeredHandlers.get('skills:pick-directory')!;
    const result = await handler({});
    expect(result).toBeNull();
  });

  it('pick-directory throws if selected path is not a directory', async () => {
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: ['/tmp/not-a-dir'],
    });
    mocks.fs.lstatSync.mockReturnValue({
      isFile: () => true,
      isDirectory: () => false,
      isSymbolicLink: () => false,
      size: 0,
    });
    const handler = registeredHandlers.get('skills:pick-directory')!;
    await expect(handler({})).rejects.toThrow(/not a regular directory/);
  });

  // ── T-4b: skills:import-directory ────────────────────────────────────────

  it('import-directory throws when no directory was picked', async () => {
    const handler = registeredHandlers.get('skills:import-directory')!;
    await expect(handler({})).rejects.toThrow(/no directory selected/);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('import-directory rejects when pickedPath does not match recent pick', async () => {
    // pick-directory first to populate recentPickedDirectory
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: ['/tmp/skill-dir'],
    });
    mocks.fs.lstatSync.mockReturnValue({
      isFile: () => false,
      isDirectory: () => true,
      isSymbolicLink: () => false,
      size: 0,
    });
    await registeredHandlers.get('skills:pick-directory')!({});

    const handler = registeredHandlers.get('skills:import-directory')!;
    // Pass a DIFFERENT path → must fail before reaching the network
    await expect(handler({}, '/tmp/other-dir')).rejects.toThrow(/directory selection changed/);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('import-directory posts multipart with posix relative-path filenames', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        imported: [{ name: 'dir-skill', path: '.' }],
        skipped: [],
      }),
    });

    // pick-directory first
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: ['/tmp/skill-dir'],
    });
    // Path-based dispatch: lstatSync returns different shapes based on the path suffix.
    // This avoids brittle call-order dependencies (mockReturnValueOnce).
    mocks.fs.lstatSync.mockImplementation(((path: string) => {
      if (path.endsWith('SKILL.md')) {
        return {
          isFile: () => true,
          isDirectory: () => false,
          isSymbolicLink: () => false,
          size: 20,
        };
      }
      if (path.endsWith('scan.py')) {
        return {
          isFile: () => true,
          isDirectory: () => false,
          isSymbolicLink: () => false,
          size: 15,
        };
      }
      // directory: both the picked root and scripts/ subdir
      return { isFile: () => false, isDirectory: () => true, isSymbolicLink: () => false, size: 0 };
    }) as never);
    // Path-based dispatch for readdirSync: root has SKILL.md + scripts/, scripts/ has scan.py
    mocks.fs.readdirSync.mockImplementation(((path: string) => {
      if (path.endsWith('scripts')) return ['scan.py'];
      return ['SKILL.md', 'scripts'];
    }) as never);
    mocks.fs.readFileSync.mockImplementation(((path: string) => {
      if (path.endsWith('SKILL.md'))
        return Buffer.from('---\nname: dir-skill\ndescription: test\n---\nbody');
      if (path.endsWith('scan.py')) return Buffer.from("print('hi')\n");
      return Buffer.from('');
    }) as never);

    const picked = await registeredHandlers.get('skills:pick-directory')!({});
    const handler = registeredHandlers.get('skills:import-directory')!;
    const result = (await handler({}, picked)) as {
      imported: Array<{ name: string; path: string }>;
      skipped: Array<{ name: string; reason: string }>;
    };

    expect(result.imported).toEqual([{ name: 'dir-skill', path: '.' }]);
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toContain('/api/v1/skills/import-directory');
    expect(init.method).toBe('POST');
    const body = init.body as Buffer;
    expect(Buffer.isBuffer(body)).toBe(true);
    const text = body.toString('utf8');
    // Relative path filenames (not basenames!)
    expect(text).toContain('filename="SKILL.md"');
    expect(text).toContain('filename="scripts/scan.py"');
    expect(init.headers['Content-Type']).toMatch(/^multipart\/form-data; boundary=----sage-/);
  });

  it('import-directory surfaces detail.type as error message', async () => {
    mockFetch.mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ detail: { type: 'missing_skill_md', message: 'no SKILL.md found' } }),
    });

    // pick-directory first
    mocks.dialog.showOpenDialog.mockResolvedValue({
      canceled: false,
      filePaths: ['/tmp/skill-dir'],
    });
    mocks.fs.lstatSync.mockImplementation(((path: string) => {
      if (path.endsWith('SKILL.md')) {
        return {
          isFile: () => true,
          isDirectory: () => false,
          isSymbolicLink: () => false,
          size: 20,
        };
      }
      return { isFile: () => false, isDirectory: () => true, isSymbolicLink: () => false, size: 0 };
    }) as never);
    mocks.fs.readdirSync.mockReturnValueOnce(['SKILL.md']);
    mocks.fs.readFileSync.mockReturnValue(Buffer.from('---\nname: x\n---\nb'));

    const picked = await registeredHandlers.get('skills:pick-directory')!({});
    const handler = registeredHandlers.get('skills:import-directory')!;
    await expect(handler({}, picked)).rejects.toThrow(/missing_skill_md/);
  });
});

// Backend mounts legacy_routes under /api/v1 (see backend/main.py:215).
// All Electron IPC paths MUST match — otherwise every IPC call 404s.
const API_PREFIX = '/api/v1';

describe('COMMAND_ROUTES', () => {
  it('includes the full session/message/chat surface used by the renderer', () => {
    const required = [
      'agent_chat_stream',
      'attach_chat_stream',
      'interrupt_agent',
      'list_sessions',
      'create_session',
      'delete_session',
      'session_compact',
      'session_fork',
      'get_messages',
      'delete_message',
    ];
    for (const cmd of required) {
      expect(COMMAND_ROUTES[cmd], `missing route for ${cmd}`).toBeDefined();
    }
  });

  // Guard: every command path MUST start with /api/v1 (matches backend mount).
  // If a new command is added without the prefix, this test fails — preventing
  // a class of 404 bugs where the renderer talks to a path the backend doesn't
  // expose at root.
  it('all command paths are prefixed with /api/v1', () => {
    for (const [cmd, route] of Object.entries(COMMAND_ROUTES)) {
      const samplePath = route.path({
        limit: 1,
        offset: 0,
        id: 'x',
        streamId: 'x',
        sessionId: 'x',
      });
      expect(samplePath, `${cmd} path must start with ${API_PREFIX}`).toMatch(
        new RegExp(`^${API_PREFIX}/`),
      );
    }
  });

  // M6 生态扩展: 用量面板路由 (settings GeneralTab → usageApi → GET /api/v1/usage)
  it('usage_summary is GET /api/v1/usage (M6 usage panel)', () => {
    const r = COMMAND_ROUTES.usage_summary;
    expect(r, 'missing route for usage_summary').toBeDefined();
    expect(r.method).toBe('GET');
    expect(r.path({})).toBe('/api/v1/usage');
  });

  // I2: agent_chat_stream 改为同步 create(JSON 立即返回 streamId),不再是 SSE
  it('agent_chat_stream is now plain POST /api/v1/chat/stream (not SSE)', () => {
    const r = COMMAND_ROUTES.agent_chat_stream;
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/chat/stream');
    expect(r.isSse).toBeUndefined();
  });

  it('attach_chat_stream is GET with streamId as path param (url-encoded)', () => {
    const r = COMMAND_ROUTES.attach_chat_stream;
    expect(r.method).toBe('GET');
    expect(r.path({ streamId: 'sid/1' })).toBe('/api/v1/chat/stream/sid%2F1');
    expect(r.path({ streamId: 'abc-123' })).toBe('/api/v1/chat/stream/abc-123');
  });

  it('builds list_sessions URL with limit/offset query params', () => {
    const path = COMMAND_ROUTES.list_sessions.path({ limit: 50, offset: 10 });
    expect(path).toBe('/api/v1/sessions?limit=50&offset=10');
  });

  it('builds list_sessions URL with archived filter', () => {
    expect(COMMAND_ROUTES.list_sessions.path({ limit: 100, offset: 0, archived: true })).toBe(
      '/api/v1/sessions?limit=100&offset=0&archived=true',
    );
    expect(COMMAND_ROUTES.list_sessions.path({ archived: false })).toBe(
      '/api/v1/sessions?limit=100&offset=0&archived=false',
    );
    // 缺省（null/undefined）不下发 archived，保持既有行为
    expect(COMMAND_ROUTES.list_sessions.path({})).toBe('/api/v1/sessions?limit=100&offset=0');
  });

  it('session_update passes is_archived through PATCH body', () => {
    expect(COMMAND_ROUTES.session_update.body?.({ sessionId: 's1', isArchived: true })).toEqual({
      is_archived: true,
    });
    expect(COMMAND_ROUTES.session_update.body?.({ sessionId: 's1', isArchived: false })).toEqual({
      is_archived: false,
    });
    expect(COMMAND_ROUTES.session_update.body?.({ sessionId: 's1', title: 't' })).toEqual({
      title: 't',
    });
    expect(COMMAND_ROUTES.session_update.body?.({ sessionId: 's1', projectId: 'p1' })).toEqual({
      project_id: 'p1',
    });
    expect(COMMAND_ROUTES.session_update.body?.({ sessionId: 's1', projectId: null })).toEqual({
      project_id: null,
    });
    expect(COMMAND_ROUTES.session_update.body?.({ sessionId: 's1' })).toEqual({});
  });

  // 项目模块 P1 (2026-09-13): 最近项目注册表 + 项目内会话
  it('projects_* routes target /api/v1/projects with id path params', () => {
    expect(COMMAND_ROUTES.projects_list.method).toBe('GET');
    expect(COMMAND_ROUTES.projects_list.path({})).toBe('/api/v1/projects');

    expect(COMMAND_ROUTES.projects_register.method).toBe('POST');
    expect(COMMAND_ROUTES.projects_register.path({})).toBe('/api/v1/projects');
    expect(COMMAND_ROUTES.projects_register.body?.({ path: 'C:\\w' })).toEqual({ path: 'C:\\w' });
    expect(COMMAND_ROUTES.projects_register.body?.({ path: null, name: '虚拟项目' })).toEqual({
      path: null,
      name: '虚拟项目',
    });

    expect(COMMAND_ROUTES.projects_remove.method).toBe('DELETE');
    expect(COMMAND_ROUTES.projects_remove.path({ id: 'p/1' })).toBe('/api/v1/projects/p%2F1');

    expect(COMMAND_ROUTES.projects_open.method).toBe('POST');
    expect(COMMAND_ROUTES.projects_open.path({ id: 'p1' })).toBe('/api/v1/projects/p1/open');

    expect(COMMAND_ROUTES.projects_create_session.method).toBe('POST');
    expect(COMMAND_ROUTES.projects_create_session.path({ id: 'p1' })).toBe(
      '/api/v1/projects/p1/sessions',
    );

    expect(COMMAND_ROUTES.projects_list_sessions.method).toBe('GET');
    expect(COMMAND_ROUTES.projects_list_sessions.path({ id: 'p1' })).toBe(
      '/api/v1/projects/p1/sessions',
    );
  });

  // M3 项目上下文沉淀 (2026-09-15): 概览字段 PATCH + 资料 CRUD + 保存回答
  it('M3 projects_update is PATCH with partial body (model_fields_set semantics)', () => {
    expect(COMMAND_ROUTES.projects_update.method).toBe('PATCH');
    expect(COMMAND_ROUTES.projects_update.path({ id: 'p1' })).toBe('/api/v1/projects/p1');
    // 单字段：description 改, instructions 不动 → body 只含 description
    expect(COMMAND_ROUTES.projects_update.body?.({ description: 'd1' })).toEqual({
      description: 'd1',
    });
    // 双字段
    expect(
      COMMAND_ROUTES.projects_update.body?.({
        description: 'd1',
        instructions: 'i1',
      }),
    ).toEqual({ description: 'd1', instructions: 'i1' });
    // 空调用（容错）→ 空 body, 由后端处理成 noop
    expect(COMMAND_ROUTES.projects_update.body?.({})).toEqual({});
  });

  it('M3 projects_list/add/remove_material + save_answer route to /api/v1/projects/{id}/materials', () => {
    expect(COMMAND_ROUTES.projects_list_materials.method).toBe('GET');
    expect(COMMAND_ROUTES.projects_list_materials.path({ id: 'p/1' })).toBe(
      '/api/v1/projects/p%2F1/materials',
    );

    expect(COMMAND_ROUTES.projects_add_material.method).toBe('POST');
    expect(COMMAND_ROUTES.projects_add_material.path({ id: 'p1' })).toBe(
      '/api/v1/projects/p1/materials',
    );
    expect(
      COMMAND_ROUTES.projects_add_material.body?.({
        content: 'hello',
        source_message_id: 'm1',
      }),
    ).toEqual({ content: 'hello', source_message_id: 'm1' });
    // source_message_id 缺省 → null, 由后端 Pydantic 接受
    expect(COMMAND_ROUTES.projects_add_material.body?.({ content: 'hello' })).toEqual({
      content: 'hello',
      source_message_id: null,
    });

    expect(COMMAND_ROUTES.projects_remove_material.method).toBe('DELETE');
    expect(COMMAND_ROUTES.projects_remove_material.path({ id: 'p1', materialId: 'm/2' })).toBe(
      '/api/v1/projects/p1/materials/m%2F2',
    );

    expect(COMMAND_ROUTES.projects_save_answer.method).toBe('POST');
    expect(COMMAND_ROUTES.projects_save_answer.path({ id: 'p1' })).toBe(
      '/api/v1/projects/p1/materials/save-answer',
    );
    expect(COMMAND_ROUTES.projects_save_answer.body?.({ message_id: 'msg-1' })).toEqual({
      message_id: 'msg-1',
    });
  });

  it('defaults list_sessions limit/offset to 100/0', () => {
    expect(COMMAND_ROUTES.list_sessions.path({})).toBe('/api/v1/sessions?limit=100&offset=0');
  });

  it('builds get_messages URL with sessionId encoded', () => {
    const path = COMMAND_ROUTES.get_messages.path({ sessionId: 's/1' });
    expect(path).toBe('/api/v1/sessions/s%2F1/messages?limit=100&offset=0');
  });

  it('builds create_session as POST /api/v1/sessions', () => {
    expect(COMMAND_ROUTES.create_session.method).toBe('POST');
    expect(COMMAND_ROUTES.create_session.path({})).toBe('/api/v1/sessions');
  });

  it('builds get_session as GET /api/v1/sessions/{id} (url-encoded)', () => {
    const r = COMMAND_ROUTES.get_session;
    expect(r.method).toBe('GET');
    expect(r.path({ id: 's/1' })).toBe('/api/v1/sessions/s%2F1');
  });

  it('builds delete_session as DELETE /api/v1/sessions/{id}', () => {
    const r = COMMAND_ROUTES.delete_session;
    expect(r.method).toBe('DELETE');
    expect(r.path({ id: 'abc' })).toBe('/api/v1/sessions/abc');
  });

  // M4: session engineering — compact + fork
  it('builds session_compact as POST /api/v1/sessions/{sessionId}/compact', () => {
    const r = COMMAND_ROUTES.session_compact;
    expect(r.method).toBe('POST');
    expect(r.path({ sessionId: 's/1' })).toBe('/api/v1/sessions/s%2F1/compact');
  });

  it('builds session_fork as POST /api/v1/sessions/{sessionId}/fork', () => {
    const r = COMMAND_ROUTES.session_fork;
    expect(r.method).toBe('POST');
    expect(r.path({ sessionId: 's/1' })).toBe('/api/v1/sessions/s%2F1/fork');
  });

  it('builds session_retreat_segment as POST /api/v1/sessions/{sessionId}/segments/retreat', () => {
    // Task 11 (2026-09-17): context-isolation — 撤回自动话题切换
    const r = COMMAND_ROUTES.session_retreat_segment;
    expect(r.method).toBe('POST');
    expect(r.path({ sessionId: 's/1' })).toBe('/api/v1/sessions/s%2F1/segments/retreat');
  });

  it('session_fork body maps camelCase args to backend snake_case fields', () => {
    const r = COMMAND_ROUTES.session_fork;
    expect(r.body).toBeDefined();
    // 完整参数
    expect(r.body!({ sessionId: 's1', atMessageId: 'm-9', title: '分支' })).toEqual({
      at_message_id: 'm-9',
      title: '分支',
    });
    // 缺省参数不下发（sessionId 走 path 不进 body）
    expect(r.body!({ sessionId: 's1' })).toEqual({});
  });

  it('builds delete_message as POST /api/v1/messages/{id}/delete', () => {
    const r = COMMAND_ROUTES.delete_message;
    expect(r.method).toBe('POST');
    expect(r.path({ id: 'm1' })).toBe('/api/v1/messages/m1/delete');
  });

  it('builds interrupt_agent as POST /api/v1/interrupt', () => {
    expect(COMMAND_ROUTES.interrupt_agent.path({})).toBe('/api/v1/interrupt');
  });

  it('builds delete_memory as POST /api/v1/memory/delete', () => {
    expect(COMMAND_ROUTES.delete_memory.path({})).toBe('/api/v1/memory/delete');
  });

  // M3-Task 7 (2026-11-04): 私有记忆提升为共享层。
  it('builds promote_memory as POST /api/v1/memory/{id}/promote', () => {
    const r = COMMAND_ROUTES.promote_memory;
    expect(r.method).toBe('POST');
    expect(r.path({ id: 'm1' })).toBe('/api/v1/memory/m1/promote');
    // 路径段必须编码，避免 id 中的特殊字符破坏 URL。
    expect(r.path({ id: 'a/b c' })).toBe('/api/v1/memory/a%2Fb%20c/promote');
    expect(r.body?.({ id: 'm1' })).toEqual({ memoryType: undefined, reason: undefined });
    expect(r.body?.({ id: 'm1', memoryType: 'episodic', reason: 'keep' })).toEqual({
      memoryType: 'episodic',
      reason: 'keep',
    });
  });

  it('builds orchestration_create_lane as POST /api/v1/orchestration/lanes (M5)', () => {
    const r = COMMAND_ROUTES.orchestration_create_lane;
    expect(r.method).toBe('POST');
    // Guard: fixed collection path, no args interpolated.
    expect(r.path({})).toBe('/api/v1/orchestration/lanes');
    expect(r.path({ goal: 'x', agent: 'researcher' })).toBe('/api/v1/orchestration/lanes');
  });

  // Office parity batch 2 (items 2.5 / 2.7): update PREVIEW dry-run +
  // PDF export. Backend routes: backend/api/office_routes.py:620-658.
  // Batch 2 shipped preview-only; round 2 (R1) adds the apply-update
  // route office_doc_update right below.
  it('has office_update_preview posting to the update/preview dry-run route', () => {
    const r = COMMAND_ROUTES.office_update_preview;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/office/update/preview');
    expect(r.rawBody).toBeUndefined();
  });

  it('has office_export_pdf posting to the export-pdf route', () => {
    const r = COMMAND_ROUTES.office_export_pdf;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/office/export-pdf');
    expect(r.rawBody).toBeUndefined();
  });

  // Office parity round 2 (R1): page-level apply-update closing the
  // preview loop. Backend: POST /office/doc/{doc_id}/update.
  it('has office_doc_update posting to the doc-scoped update route', () => {
    const r = COMMAND_ROUTES.office_doc_update;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({ docId: 'doc-1' })).toBe('/api/v1/office/doc/doc-1/update');
    // Path param, so a doc id with special chars must be encoded.
    expect(r.path({ docId: 'd/1' })).toBe('/api/v1/office/doc/d%2F1/update');
  });

  it('office_doc_update uses rawBody so op dict keys survive verbatim', () => {
    const r = COMMAND_ROUTES.office_doc_update;
    // Ops are forwarded to the backend editor verbatim — the recursive
    // camelToSnakeKeys would mangle any camelCase op key (e.g. a future
    // "cellStyle" → "cell_style"), so the body skips translation.
    expect(r.rawBody).toBe(true);
    const ops = [
      { op: 'replace_text', find: '大模型', replace: 'LLM' },
      {
        op: 'set_cells',
        sheet: 'Sheet1',
        cells: [{ addr: 'B2', value: '10', cellStyle: 'bold' }],
      },
    ];
    expect(r.body?.({ docId: 'doc-1', ops })).toEqual({ ops });
    // doc_id rides in the path — it must not leak into the body.
    expect(r.body?.({ docId: 'doc-1', ops })).not.toHaveProperty('doc_id');
    // Missing ops degrade to an empty list (backend 422s on that shape).
    expect(r.body?.({ docId: 'doc-1' })).toEqual({ ops: [] });
  });

  // Office parity batch 3 (item 3.2): Word template library.
  // Backend routes: GET /office/templates + POST /office/templates/instantiate.
  it('has office_list_templates as a workspace-scoped GET route', () => {
    const r = COMMAND_ROUTES.office_list_templates;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    expect(r.path({ workspacePath: '/tmp/my ws' })).toBe(
      '/api/v1/office/templates?workspace_path=%2Ftmp%2Fmy%20ws',
    );
  });

  it('has office_templates_instantiate with rawBody so placeholder keys survive', () => {
    const r = COMMAND_ROUTES.office_templates_instantiate;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/office/templates/instantiate');
    // `data` keys are template placeholder names (user data) — camelToSnakeKeys
    // would mangle e.g. "ReportDate" into "_report_date".
    expect(r.rawBody).toBe(true);
    const body = r.body?.({
      workspacePath: '/ws',
      templateId: 'weekly_report',
      filename: '周报-2026-09-10.docx',
      data: { ReportDate: '2026-09-10', author: '张三' },
    }) as Record<string, unknown>;
    expect(body).toEqual({
      workspace_path: '/ws',
      template_id: 'weekly_report',
      filename: '周报-2026-09-10.docx',
      data: { ReportDate: '2026-09-10', author: '张三' },
    });
  });

  it('office_templates_instantiate body prefers workspace_template when given', () => {
    const r = COMMAND_ROUTES.office_templates_instantiate;
    const body = r.body?.({
      workspacePath: '/ws',
      workspaceTemplate: '项目周报.docx',
      filename: 'out.docx',
      data: {},
      images: { Logo: 'base64' },
    }) as Record<string, unknown>;
    expect(body).toMatchObject({
      workspace_path: '/ws',
      workspace_template: '项目周报.docx',
      images: { Logo: 'base64' },
    });
    expect(body).not.toHaveProperty('template_id');
  });
});

// PR-C §5.4: memory IPC bridge 补全。memoryApi.ts(前端)调 invoke('search_memory'|'save_memory'),
// 但 commands.ts 没映射 → 前端 404。后端端点 backend/api/legacy_routes.py:2479 (POST /memory/search)
// + :2490 (POST /memory/save) 已存在, 补 IPC 桥即可。
describe('memory IPC routes (PR-C §5.4)', () => {
  it('has search_memory route getting /api/v1/memory/search', () => {
    const r = COMMAND_ROUTES.search_memory;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    const url = new URL(
      `http://x${r.path({ query: 'pasta', memoryType: 'episodic', limit: 5, sessionId: 's/1' })}`,
    );
    expect(url.pathname).toBe('/api/v1/memory/search');
    expect(url.searchParams.get('query')).toBe('pasta');
    expect(url.searchParams.get('type')).toBe('episodic');
    expect(url.searchParams.get('limit')).toBe('5');
    expect(url.searchParams.get('session_id')).toBe('s/1');
  });

  it('has save_memory route posting to /api/v1/memory/save', () => {
    const r = COMMAND_ROUTES.save_memory;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/memory/save');
  });

  it('save_memory body forwards content/memoryType/importance/tags', () => {
    const r = COMMAND_ROUTES.save_memory;
    expect(
      r.body!({
        content: 'user prefers dark mode',
        memoryType: 'semantic',
        importance: 7,
        tags: ['pref', 'ui'],
      }),
    ).toEqual({
      content: 'user prefers dark mode',
      memory_type: 'semantic',
      importance: 7,
      tags: ['pref', 'ui'],
    });
  });

  // 批次三 step 6 (spec §4.3 line 150): 4-way /memory/list envelope + /memory/summaries endpoint
  it('get_memories forwards offset query param when provided', () => {
    const r = COMMAND_ROUTES.get_memories;
    const url = new URL(
      `http://x${r.path({ page: 1, pageSize: 20, offset: 40, sessionId: null, memoryType: 'episodic' })}`,
    );
    expect(url.searchParams.get('offset')).toBe('40');
    expect(url.searchParams.get('session_id')).toBeNull();
  });

  it('get_memories forwards session_id query param when provided', () => {
    const r = COMMAND_ROUTES.get_memories;
    const url = new URL(
      `http://x${r.path({ page: 1, pageSize: 20, offset: null, sessionId: 'sess-1', memoryType: null })}`,
    );
    expect(url.searchParams.get('session_id')).toBe('sess-1');
    expect(url.searchParams.get('offset')).toBeNull();
  });

  // M3-Task 6: 专家归属过滤 —— agentId → agent_id query
  it('get_memories forwards agent_id query param when provided', () => {
    const r = COMMAND_ROUTES.get_memories;
    const url = new URL(
      `http://x${r.path({ page: 1, pageSize: 20, offset: null, sessionId: null, memoryType: null, agentId: 'specialist-x' })}`,
    );
    expect(url.searchParams.get('agent_id')).toBe('specialist-x');
  });

  it('get_memories omits agent_id when not provided', () => {
    const r = COMMAND_ROUTES.get_memories;
    const url = new URL(
      `http://x${r.path({ page: 1, pageSize: 20, offset: null, sessionId: null, memoryType: null })}`,
    );
    expect(url.searchParams.get('agent_id')).toBeNull();
  });

  it('has get_session_summaries route posting to /api/v1/memory/summaries', () => {
    const r = COMMAND_ROUTES.get_session_summaries;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    const url = new URL(`http://x${r.path({ sessionId: 'sess-7', page: 2, pageSize: 5 })}`);
    expect(url.pathname).toBe('/api/v1/memory/summaries');
    expect(url.searchParams.get('session_id')).toBe('sess-7');
    expect(url.searchParams.get('page')).toBe('2');
    expect(url.searchParams.get('page_size')).toBe('5');
  });

  it('has get_recent_summary_sessions route posting to /api/v1/memory/summaries/recent', () => {
    const r = COMMAND_ROUTES.get_recent_summary_sessions;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    expect(r.path({})).toBe('/api/v1/memory/summaries/recent?limit=20');
    expect(r.path({ limit: 5 })).toBe('/api/v1/memory/summaries/recent?limit=5');
  });

  it('has get_memory_governance route posting to /api/v1/memory/governance', () => {
    const r = COMMAND_ROUTES.get_memory_governance;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    expect(r.path({})).toBe('/api/v1/memory/governance');
  });

  it('has get_archived_memories route posting to /api/v1/memory/archived', () => {
    const r = COMMAND_ROUTES.get_archived_memories;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    const url = new URL(`http://x${r.path({ page: 2, pageSize: 50 })}`);
    expect(url.pathname).toBe('/api/v1/memory/archived');
    expect(url.searchParams.get('page')).toBe('2');
    expect(url.searchParams.get('page_size')).toBe('50');
  });

  it('has restore_archived_memory route posting to /api/v1/memory/archived/restore', () => {
    const r = COMMAND_ROUTES.restore_archived_memory;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/memory/archived/restore');
    expect(r.body?.({ memoryType: 'episodic', memoryId: 'e1' })).toEqual({
      memory_type: 'episodic',
      memory_id: 'e1',
    });
  });

  it('passes max_ratio through get_quality_candidates query', () => {
    const r = COMMAND_ROUTES.get_quality_candidates;
    expect(r.method).toBe('GET');
    const url = new URL(`http://x${r.path({ limit: 20, threshold: 0.55, maxRatio: 0.1 })}`);
    expect(url.pathname).toBe('/api/v1/memory/quality-candidates');
    expect(url.searchParams.get('limit')).toBe('20');
    expect(url.searchParams.get('threshold')).toBe('0.55');
    expect(url.searchParams.get('max_ratio')).toBe('0.1');
    // 缺省不下发（保持 P1 旧契约）
    const legacy = new URL(`http://x${r.path({ limit: 20, threshold: 0.55 })}`);
    expect(legacy.searchParams.get('max_ratio')).toBeNull();
  });

  // 对标 S2 (2026-09-13): 记忆写入台账 / 撤销 / 用户画像 CRUD
  it('builds get_recent_memory_writes as GET /api/v1/memory/recent-writes with cursor', () => {
    const r = COMMAND_ROUTES.get_recent_memory_writes;
    expect(r.method).toBe('GET');
    const url = new URL(`http://x${r.path({ sessionId: 's1', afterSeq: 7, limit: 5 })}`);
    expect(url.pathname).toBe('/api/v1/memory/recent-writes');
    expect(url.searchParams.get('session_id')).toBe('s1');
    expect(url.searchParams.get('after_seq')).toBe('7');
    expect(url.searchParams.get('limit')).toBe('5');
  });

  it('builds undo_memory_write as POST /api/v1/memory/undo-write with snake_case body', () => {
    const r = COMMAND_ROUTES.undo_memory_write;
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/memory/undo-write');
    expect(r.body?.({ sessionId: 's1', id: 'm1' })).toEqual({ session_id: 's1', id: 'm1' });
  });

  it('maps user profile CRUD to /api/v1/memory/profile', () => {
    expect(COMMAND_ROUTES.get_user_profile.method).toBe('GET');
    expect(COMMAND_ROUTES.get_user_profile.path({})).toBe('/api/v1/memory/profile');
    expect(COMMAND_ROUTES.create_user_profile.method).toBe('POST');
    expect(COMMAND_ROUTES.create_user_profile.path({})).toBe('/api/v1/memory/profile');
    expect(COMMAND_ROUTES.update_user_profile.method).toBe('PUT');
    expect(COMMAND_ROUTES.update_user_profile.path({ id: 'a/b' })).toBe(
      '/api/v1/memory/profile/a%2Fb',
    );
    expect(COMMAND_ROUTES.delete_user_profile.method).toBe('DELETE');
    expect(COMMAND_ROUTES.delete_user_profile.path({ id: 'p1' })).toBe('/api/v1/memory/profile/p1');
  });
});

describe('settings & preferences IPC routes', () => {
  it('has get_settings route', () => {
    expect(COMMAND_ROUTES.get_settings).toBeDefined();
    expect(COMMAND_ROUTES.get_settings.method).toBe('GET');
    expect(COMMAND_ROUTES.get_settings.path({})).toBe('/api/v1/settings');
  });

  it('has set_settings route', () => {
    expect(COMMAND_ROUTES.set_settings).toBeDefined();
    expect(COMMAND_ROUTES.set_settings.method).toBe('PUT');
    expect(COMMAND_ROUTES.set_settings.path({})).toBe('/api/v1/settings');
  });

  it('has get_preference route with key encoding', () => {
    const r = COMMAND_ROUTES.get_preference;
    expect(r.method).toBe('GET');
    expect(r.path({ key: 'theme_mode' })).toBe('/api/v1/preferences/theme_mode');
    expect(r.path({ key: 'has space' })).toBe('/api/v1/preferences/has%20space');
  });

  it('has set_preference route with key encoding', () => {
    const r = COMMAND_ROUTES.set_preference;
    expect(r.method).toBe('PUT');
    expect(r.path({ key: 'current_session_id' })).toBe('/api/v1/preferences/current_session_id');
  });

  it('all settings/preference paths have /api/v1 prefix', () => {
    // 防止漏前缀导致 404
    const paths = [
      COMMAND_ROUTES.get_settings.path({}),
      COMMAND_ROUTES.set_settings.path({}),
      COMMAND_ROUTES.get_preference.path({ key: 'theme_mode' }),
      COMMAND_ROUTES.set_preference.path({ key: 'theme_mode' }),
    ];
    paths.forEach((p) => expect(p).toMatch(/^\/api\/v1\//));
  });
});

describe('permission IPC routes (M1 tool security hardening)', () => {
  // Backend: backend/api/permission_routes.py — GET /permissions/pending +
  // POST /permissions/{request_id}/answer（ApprovalAnswerBody extra="forbid"）。

  it('has permissions_pending route: GET /api/v1/permissions/pending', () => {
    const r = COMMAND_ROUTES.permissions_pending;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    expect(r.path({})).toBe('/api/v1/permissions/pending');
    expect(r.body).toBeUndefined();
  });

  it('has permissions_answer route: POST with url-encoded requestId path param', () => {
    const r = COMMAND_ROUTES.permissions_answer;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({ requestId: 'abc-123' })).toBe('/api/v1/permissions/abc-123/answer');
    // 路径参数必须 url-encode（与 get_session / workspace_bind 同约定）
    expect(r.path({ requestId: 'id/with slash' })).toBe(
      '/api/v1/permissions/id%2Fwith%20slash/answer',
    );
  });

  // Guard: 后端 ApprovalAnswerBody 是 extra="forbid" — requestId 泄漏进 body
  // 会触发 422。body selector 只能保留后端认识的字段（R105 起含 remember_duration）。
  it('permissions_answer body selector strips requestId and maps remember scope/duration', () => {
    const r = COMMAND_ROUTES.permissions_answer;
    expect(r.body).toBeDefined();
    expect(r.body!({ requestId: 'r-1', approved: true, remember: false, extraField: 'x' })).toEqual(
      {
        approved: true,
        remember: false,
        remember_scope: 'tool',
        remember_duration: 'permanent',
        reason: '',
      },
    );
    expect(
      r.body!({
        requestId: 'r-2',
        approved: false,
        remember: true,
        rememberScope: 'plugin',
        rememberDuration: 'session',
        reason: 'not this plugin',
        tool_pattern: '*',
      }),
    ).toEqual({
      approved: false,
      remember: true,
      remember_scope: 'plugin',
      remember_duration: 'session',
      reason: 'not this plugin',
    });
  });

  it('permission routes use /api/v1 prefix (防 404 guard)', () => {
    const paths = [
      COMMAND_ROUTES.permissions_pending.path({}),
      COMMAND_ROUTES.permissions_answer.path({ requestId: 'x' }),
    ];
    paths.forEach((p) => expect(p).toMatch(/^\/api\/v1\//));
  });
});

describe('question IPC routes (M2 part B: AskUserQuestion)', () => {
  // Backend: backend/api/question_routes.py — GET /questions/pending +
  // POST /questions/{request_id}/answer（QuestionAnswerBody extra="forbid"）。

  it('has questions_pending route: GET /api/v1/questions/pending', () => {
    const r = COMMAND_ROUTES.questions_pending;
    expect(r).toBeDefined();
    expect(r.method).toBe('GET');
    expect(r.path({})).toBe('/api/v1/questions/pending');
    expect(r.body).toBeUndefined();
  });

  it('has questions_answer route: POST with url-encoded requestId path param', () => {
    const r = COMMAND_ROUTES.questions_answer;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({ requestId: 'abc-123' })).toBe('/api/v1/questions/abc-123/answer');
    // 路径参数必须 url-encode（与 permissions_answer / get_session 同约定）
    expect(r.path({ requestId: 'id/with slash' })).toBe(
      '/api/v1/questions/id%2Fwith%20slash/answer',
    );
  });

  // Guard: 后端 QuestionAnswerBody 是 extra="forbid" — requestId 泄漏进 body
  // 会触发 422。body selector 必须只保留 answers/custom。
  it('questions_answer body selector strips requestId (only answers/custom)', () => {
    const r = COMMAND_ROUTES.questions_answer;
    expect(r.body).toBeDefined();
    expect(
      r.body!({ requestId: 'r-1', answers: ['PDF'], custom: 'x', extraField: 'boom' }),
    ).toEqual({ answers: ['PDF'], custom: 'x' });
  });

  it('questions_answer body selector normalizes missing answers/custom', () => {
    const r = COMMAND_ROUTES.questions_answer;
    // Escape 空提交 → answers 缺失归一为 [], custom 缺失归一为 null
    expect(r.body!({ requestId: 'r-1' })).toEqual({ answers: [], custom: null });
  });

  it('has questions_snooze route: POST with url-encoded requestId (no body)', () => {
    const r = COMMAND_ROUTES.questions_snooze;
    expect(r).toBeDefined();
    expect(r.method).toBe('POST');
    expect(r.path({ requestId: 'abc-123' })).toBe('/api/v1/questions/abc-123/snooze');
    expect(r.path({ requestId: 'id/with slash' })).toBe(
      '/api/v1/questions/id%2Fwith%20slash/snooze',
    );
    expect(r.body).toBeUndefined();
  });

  it('question routes use /api/v1 prefix (防 404 guard)', () => {
    const paths = [
      COMMAND_ROUTES.questions_pending.path({}),
      COMMAND_ROUTES.questions_answer.path({ requestId: 'x' }),
      COMMAND_ROUTES.questions_snooze.path({ requestId: 'x' }),
    ];
    paths.forEach((p) => expect(p).toMatch(/^\/api\/v1\//));
  });
});

describe('MCP management IPC routes (M3)', () => {
  it('exposes status / servers / add / update / delete', () => {
    expect(COMMAND_ROUTES.mcp_status.method).toBe('GET');
    expect(COMMAND_ROUTES.mcp_status.path({})).toBe('/api/v1/mcp/status');
    expect(COMMAND_ROUTES.mcp_servers.method).toBe('GET');
    expect(COMMAND_ROUTES.mcp_servers.path({})).toBe('/api/v1/mcp/servers');
    expect(COMMAND_ROUTES.mcp_server_add.method).toBe('POST');
    expect(COMMAND_ROUTES.mcp_server_add.path({})).toBe('/api/v1/mcp/servers');
    expect(COMMAND_ROUTES.mcp_server_update.method).toBe('PATCH');
    expect(COMMAND_ROUTES.mcp_server_delete.method).toBe('DELETE');
  });

  it('mcp_server_update puts name in path and only patch fields in body', () => {
    const r = COMMAND_ROUTES.mcp_server_update;
    expect(r.path({ name: 'srv/1' })).toBe('/api/v1/mcp/servers/srv%2F1');
    // name must not leak into the body (backend model is extra=forbid)
    expect(r.body!({ name: 'srv', enabled: false, timeout_seconds: 45 })).toEqual({
      enabled: false,
      timeout_seconds: 45,
    });
    expect(r.body!({ name: 'srv', enabled: true })).toEqual({ enabled: true });
    // r53-B: disabled_tools 走全量替换（数组原样透传，undefined 时省略）
    expect(r.body!({ name: 'srv', disabled_tools: ['b', 'a'] })).toEqual({
      disabled_tools: ['b', 'a'],
    });
    expect(r.body!({ name: 'srv', enabled: true })).not.toHaveProperty('disabled_tools');
  });

  it('mcp_server_tools reads the per-tool payload (r53-B)', () => {
    const r = COMMAND_ROUTES.mcp_server_tools;
    expect(r.method).toBe('GET');
    expect(r.path({ name: 'a b' })).toBe('/api/v1/mcp/servers/a%20b/tools');
  });

  it('mcp_server_authorize posts to the per-server authorize route (r64)', () => {
    const r = COMMAND_ROUTES.mcp_server_authorize;
    expect(r.method).toBe('POST');
    expect(r.path({ name: 'a b' })).toBe('/api/v1/mcp/servers/a%20b/authorize');
  });

  it('mcp_server_delete encodes the server name', () => {
    expect(COMMAND_ROUTES.mcp_server_delete.path({ name: 'drawio' })).toBe(
      '/api/v1/mcp/servers/drawio',
    );
    expect(COMMAND_ROUTES.mcp_server_delete.path({ name: 'a b' })).toBe(
      '/api/v1/mcp/servers/a%20b',
    );
  });
});

describe('Attachment RAG IPC routes (r59)', () => {
  it('attachment_rag_index puts mediaId in path and embed in body', () => {
    const r = COMMAND_ROUTES.attachment_rag_index;
    expect(r.method).toBe('POST');
    expect(r.path({ mediaId: 'm 1' })).toBe('/api/v1/chat/attachments/m%201/index');
    const embed = { base_url: 'https://e/v1', api_key: 'k', model: 'emb-1', dim: 1536 };
    expect(r.body!({ mediaId: 'm1', embed, target_chunk_size: 500 })).toEqual({
      embed,
      target_chunk_size: 500,
    });
    expect(r.body!({ mediaId: 'm1', embed })).toEqual({ embed });
  });

  it('attachment_rag_search posts to the search route', () => {
    const r = COMMAND_ROUTES.attachment_rag_search;
    expect(r.method).toBe('POST');
    expect(r.path({})).toBe('/api/v1/chat/attachments/search');
  });

  it('attachment_rag_delete_index encodes the mediaId', () => {
    const r = COMMAND_ROUTES.attachment_rag_delete_index;
    expect(r.method).toBe('DELETE');
    expect(r.path({ mediaId: 'a/b' })).toBe('/api/v1/chat/attachments/a%2Fb/index');
  });
});

describe('UnknownIpcCommandError', () => {
  it('names the offending command and references the source of truth', () => {
    const err = new UnknownIpcCommandError('foo_bar');
    expect(err.message).toMatch(/foo_bar/);
    expect(err.message).toMatch(/COMMAND_ROUTES/);
    expect(err.name).toBe('UnknownIpcCommandError');
  });
});

describe('agent_* IPC commands', () => {
  it('registers all five agent commands with /api/v1-prefixed paths', () => {
    const required = ['list_agents', 'get_agent', 'update_agent', 'toggle_agent', 'create_agent'];
    for (const cmd of required) {
      const route = COMMAND_ROUTES[cmd];
      expect(route).toBeDefined();
      // path 签名统一 (args: Record<string, unknown>) => string —— 传 { id: 'test' }
      //（list/create 的实现忽略参数）
      expect(route.path({ id: 'test' })).toMatch(/^\/api\/v1\//);
    }
  });

  it('strips id from update_agent body (extra=forbid)', () => {
    const route = COMMAND_ROUTES['update_agent'];
    expect(route.path({ id: 'x' })).toBe('/api/v1/agents/x');
    expect(route.body?.({ id: 'x', update: { systemPrompt: 'p' } })).toEqual({
      systemPrompt: 'p',
    });
  });

  it('strips id from toggle_agent body', () => {
    const route = COMMAND_ROUTES['toggle_agent'];
    expect(route.path({ id: 'x' })).toBe('/api/v1/agents/x/toggle');
    expect(route.body?.({ id: 'x', enabled: false })).toEqual({ enabled: false });
  });

  // ===== Wave 2 P1-4/P1-5: orchestration run lifecycle (2026-08-14) =====
  // Wave 4 (2026-09-06): list_runs / get_run / resume_run 路由已删 —— 历史编排记录功能移除。
  it('orchestration_cancel_run is POST /api/v1/orch/runs/{run_id}/cancel (PR C C1)', () => {
    const route = COMMAND_ROUTES['orchestration_cancel_run'];
    expect(route.method).toBe('POST');
    expect(route.path({ run_id: 'orch-abc' })).toBe('/api/v1/orch/runs/orch-abc/cancel');
  });

  it('orchestration_update_plan is POST /api/v1/orch/runs/{run_id}/plan with plan body', () => {
    const route = COMMAND_ROUTES['orchestration_update_plan'];
    expect(route.method).toBe('POST');
    expect(route.path({ run_id: 'orch-abc' })).toBe('/api/v1/orch/runs/orch-abc/plan');
    const plan = [{ task_id: 't1', agent_id: 'primary', goal: 'g' }];
    expect(route.body?.({ run_id: 'orch-abc', plan })).toEqual({ plan });
  });

  // ===== Task 8: todo subsystem IPC routes =====
  describe('todo IPC routes', () => {
    const TODO_COMMANDS = [
      'todo_list',
      'todo_create',
      'todo_get',
      'todo_update',
      'todo_delete',
      'todo_complete',
      'todo_cancel',
      'todo_summary',
      'todo_stats',
      'todo_tags',
      'todo_batch_complete',
      'todo_batch_delete',
      'todo_export',
    ];

    it('registers all 13 todo commands', () => {
      for (const cmd of TODO_COMMANDS) {
        expect(COMMAND_ROUTES[cmd], `missing route for ${cmd}`).toBeDefined();
      }
    });

    it('todo_list builds a query string from flat params (incl. q search)', () => {
      expect(COMMAND_ROUTES.todo_list.path({})).toBe('/api/v1/todos');
      expect(
        COMMAND_ROUTES.todo_list.path({
          status: 'pending',
          priority: 'high',
          include_completed: true,
          q: '周报',
          sort_by: 'priority',
          sort_order: 'desc',
          limit: 20,
          offset: 5,
        }),
      ).toBe(
        '/api/v1/todos?status=pending&priority=high&include_completed=true' +
          '&q=%E5%91%A8%E6%8A%A5&sort_by=priority&sort_order=desc&limit=20&offset=5',
      );
    });

    it('todo_list omits an empty q', () => {
      expect(COMMAND_ROUTES.todo_list.path({ q: '' })).toBe('/api/v1/todos');
    });

    it('todo_list ignores false include_completed', () => {
      expect(COMMAND_ROUTES.todo_list.path({ include_completed: false })).toBe('/api/v1/todos');
    });

    it('todo_update strips id from the body (UpdateTodoIn forbids extras)', () => {
      expect(COMMAND_ROUTES.todo_update.method).toBe('PUT');
      expect(COMMAND_ROUTES.todo_update.path({ id: 7 })).toBe('/api/v1/todos/7');
      expect(COMMAND_ROUTES.todo_update.body?.({ id: 7, title: 'y' })).toEqual({ title: 'y' });
    });

    it('todo_complete / todo_cancel target the action sub-paths', () => {
      expect(COMMAND_ROUTES.todo_complete.path({ id: 3 })).toBe('/api/v1/todos/3/complete');
      expect(COMMAND_ROUTES.todo_cancel.path({ id: 3 })).toBe('/api/v1/todos/3/cancel');
    });

    it('todo_summary and todo_stats are distinct GET paths', () => {
      expect(COMMAND_ROUTES.todo_summary.method).toBe('GET');
      expect(COMMAND_ROUTES.todo_summary.path({})).toBe('/api/v1/todos/summary');
      expect(COMMAND_ROUTES.todo_stats.path({})).toBe('/api/v1/todos/stats');
    });

    it('todo_batch_complete / todo_batch_delete are POST sub-paths', () => {
      expect(COMMAND_ROUTES.todo_batch_complete.method).toBe('POST');
      expect(COMMAND_ROUTES.todo_batch_complete.path({})).toBe('/api/v1/todos/batch/complete');
      expect(COMMAND_ROUTES.todo_batch_delete.method).toBe('POST');
      expect(COMMAND_ROUTES.todo_batch_delete.path({})).toBe('/api/v1/todos/batch/delete');
    });

    it('todo_export builds the format query string', () => {
      expect(COMMAND_ROUTES.todo_export.method).toBe('GET');
      expect(COMMAND_ROUTES.todo_export.path({})).toBe('/api/v1/todos/export?format=json');
      expect(COMMAND_ROUTES.todo_export.path({ format: 'md', include_completed: true })).toBe(
        '/api/v1/todos/export?format=md&include_completed=true',
      );
    });

    it('todo_list includes tag and view filters', () => {
      expect(COMMAND_ROUTES.todo_list.path({ tag: '工作', view: 'today' })).toBe(
        '/api/v1/todos?tag=%E5%B7%A5%E4%BD%9C&view=today',
      );
    });

    it('todo_tags is GET /api/v1/todos/tags', () => {
      expect(COMMAND_ROUTES.todo_tags.method).toBe('GET');
      expect(COMMAND_ROUTES.todo_tags.path({})).toBe('/api/v1/todos/tags');
    });

    it('asr_transcribe is POST /api/v1/asr/transcribe', () => {
      expect(COMMAND_ROUTES.asr_transcribe.method).toBe('POST');
      expect(COMMAND_ROUTES.asr_transcribe.path({})).toBe('/api/v1/asr/transcribe');
    });

    it('stage-2 ai routes map to their endpoints', () => {
      expect(COMMAND_ROUTES.todo_extract.method).toBe('POST');
      expect(COMMAND_ROUTES.todo_extract.path({})).toBe('/api/v1/todos/extract');
      expect(COMMAND_ROUTES.todo_batch_create.path({})).toBe('/api/v1/todos/batch/create');
      expect(COMMAND_ROUTES.todo_brief.method).toBe('GET');
      expect(COMMAND_ROUTES.todo_brief.path({})).toBe('/api/v1/todos/brief');
      expect(COMMAND_ROUTES.todo_weekly_review.path({})).toBe('/api/v1/todos/weekly-review');
    });

    it('stage-3 heatmap / snooze routes', () => {
      expect(COMMAND_ROUTES.todo_heatmap.method).toBe('GET');
      expect(COMMAND_ROUTES.todo_heatmap.path({})).toBe('/api/v1/todos/heatmap?days=91');
      expect(COMMAND_ROUTES.todo_heatmap.path({ days: 30 })).toBe('/api/v1/todos/heatmap?days=30');
      expect(COMMAND_ROUTES.todo_snooze.method).toBe('POST');
      expect(COMMAND_ROUTES.todo_snooze.path({ id: 7 })).toBe('/api/v1/todos/7/snooze');
      expect(COMMAND_ROUTES.todo_snooze.body?.({ id: 7, minutes: 60 })).toEqual({
        minutes: 60,
      });
    });

    it('todo_move route strips id and preserves target_parent_id tri-state', () => {
      expect(COMMAND_ROUTES.todo_move.method).toBe('POST');
      expect(COMMAND_ROUTES.todo_move.path({ id: 7 })).toBe('/api/v1/todos/7/move');
      // id 在路径里，body 里必须去掉（MoveTodoIn extra="forbid"）。
      expect(
        COMMAND_ROUTES.todo_move.body?.({
          id: 7,
          position: 'before',
          reference_id: 9,
          target_parent_id: null,
        }),
      ).toEqual({
        position: 'before',
        reference_id: 9,
        target_parent_id: null,
      });
      // 省略 target_parent_id 时也不能凭空造出这个 key ——
      // 「省略」与「显式 null」在后端语义不同。
      expect(
        COMMAND_ROUTES.todo_move.body?.({ id: 7, position: 'after', reference_id: 9 }),
      ).toEqual({
        position: 'after',
        reference_id: 9,
      });
    });
  });

  // ===== P2: worklog (工作日志) IPC routes =====
  describe('worklog IPC routes', () => {
    const WORKLOG_COMMANDS = [
      'worklog_list',
      'worklog_summary',
      'worklog_create',
      'worklog_update',
      'worklog_delete',
      'worklog_confirm',
      'worklog_dismiss',
      'worklog_extract',
    ];

    it('registers all 8 worklog commands', () => {
      for (const cmd of WORKLOG_COMMANDS) {
        expect(COMMAND_ROUTES[cmd], `missing route for ${cmd}`).toBeDefined();
      }
    });

    it('worklog_list aliases date_from/date_to to from/to', () => {
      expect(COMMAND_ROUTES.worklog_list.method).toBe('GET');
      expect(COMMAND_ROUTES.worklog_list.path({})).toBe('/api/v1/worklogs');
      expect(
        COMMAND_ROUTES.worklog_list.path({
          status: 'pending',
          kind: 'done',
          date_from: '2026-11-20',
          date_to: '2026-11-27',
          todo_id: 7,
          project_tag: 'sage',
          session_id: 'sess-1',
          limit: 20,
          offset: 5,
        }),
      ).toBe(
        '/api/v1/worklogs?status=pending&kind=done&from=2026-11-20&to=2026-11-27' +
          '&todo_id=7&project_tag=sage&session_id=sess-1&limit=20&offset=5',
      );
    });

    it('worklog_summary sends the date window under the alias keys', () => {
      expect(COMMAND_ROUTES.worklog_summary.method).toBe('GET');
      expect(COMMAND_ROUTES.worklog_summary.path({})).toBe('/api/v1/worklogs/summary');
      expect(
        COMMAND_ROUTES.worklog_summary.path({
          date_from: '2026-11-20',
          date_to: '2026-11-27',
          project_tag: 'sage',
        }),
      ).toBe('/api/v1/worklogs/summary?from=2026-11-20&to=2026-11-27&project_tag=sage');
    });

    it('worklog_update strips id from the body (UpdateWorklogIn forbids extras)', () => {
      expect(COMMAND_ROUTES.worklog_update.method).toBe('PUT');
      expect(COMMAND_ROUTES.worklog_update.path({ id: 7 })).toBe('/api/v1/worklogs/7');
      expect(COMMAND_ROUTES.worklog_update.body?.({ id: 7, content: 'x' })).toEqual({
        content: 'x',
      });
    });

    it('worklog_delete / confirm / dismiss / extract target their paths', () => {
      expect(COMMAND_ROUTES.worklog_delete.method).toBe('DELETE');
      expect(COMMAND_ROUTES.worklog_delete.path({ id: 7 })).toBe('/api/v1/worklogs/7');
      expect(COMMAND_ROUTES.worklog_confirm.path({ id: 7 })).toBe('/api/v1/worklogs/7/confirm');
      expect(COMMAND_ROUTES.worklog_dismiss.path({ id: 7 })).toBe('/api/v1/worklogs/7/dismiss');
      expect(COMMAND_ROUTES.worklog_extract.method).toBe('POST');
      expect(COMMAND_ROUTES.worklog_extract.path({})).toBe('/api/v1/worklogs/extract');
    });
  });

  // ===== P3: report (日报 / 周报) IPC routes =====
  describe('report IPC routes', () => {
    const REPORT_COMMANDS = ['report_generate', 'report_list', 'report_get'];

    it('registers all 3 report commands', () => {
      for (const cmd of REPORT_COMMANDS) {
        expect(COMMAND_ROUTES[cmd], `missing route for ${cmd}`).toBeDefined();
      }
    });

    it('report_generate posts to the literal generate path', () => {
      expect(COMMAND_ROUTES.report_generate.method).toBe('POST');
      expect(COMMAND_ROUTES.report_generate.path({})).toBe('/api/v1/reports/generate');
    });

    it('report_generate sends only the four allowed body keys', () => {
      // GenerateReportIn 声明 extra="forbid" —— 多传一个键后端就 422。
      expect(
        COMMAND_ROUTES.report_generate.body?.({
          report_type: 'daily',
          period_start: '2026-11-20',
          period_end: '2026-11-26',
          title: '我的复盘',
          bogus: 1,
        }),
      ).toEqual({
        report_type: 'daily',
        period_start: '2026-11-20',
        period_end: '2026-11-26',
        title: '我的复盘',
      });
    });

    it('report_generate omits absent optional keys', () => {
      expect(COMMAND_ROUTES.report_generate.body?.({ report_type: 'weekly' })).toEqual({
        report_type: 'weekly',
      });
      expect(COMMAND_ROUTES.report_generate.body?.({})).toEqual({});
    });

    it('report_list sends the filter and page window', () => {
      expect(COMMAND_ROUTES.report_list.method).toBe('GET');
      expect(COMMAND_ROUTES.report_list.path({})).toBe('/api/v1/reports');
      expect(
        COMMAND_ROUTES.report_list.path({
          report_type: 'weekly',
          limit: 20,
          offset: 5,
        }),
      ).toBe('/api/v1/reports?report_type=weekly&limit=20&offset=5');
    });

    it('report_get targets the report by id', () => {
      expect(COMMAND_ROUTES.report_get.method).toBe('GET');
      expect(COMMAND_ROUTES.report_get.path({ id: 7 })).toBe('/api/v1/reports/7');
    });
  });
});
