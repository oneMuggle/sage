/**
 * factLedgerClient 单元测试 —— mock `backendRequest`，验证路径 / 方法 / body。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const backendRequestMock = vi.fn();
vi.mock('../backendRequest', () => ({
  backendRequest: <T>(req: unknown) => backendRequestMock(req) as Promise<T>,
}));

import { factsStats, getFact, ingestFact, listFacts, retractFact } from '../factLedgerClient';

describe('factLedgerClient', () => {
  beforeEach(() => {
    backendRequestMock.mockReset();
    backendRequestMock.mockResolvedValue({});
  });

  describe('listFacts', () => {
    it('无参数走裸路径', async () => {
      await listFacts();
      expect(backendRequestMock).toHaveBeenCalledWith(
        expect.objectContaining({ path: '/api/v1/orchestration/facts' }),
      );
    });

    it('scope + status + 分页拼 query string', async () => {
      await listFacts({ scope: 'sess-1', status: 'active', limit: 50, offset: 10 });
      const { path } = backendRequestMock.mock.calls[0][0];
      expect(path).toContain('scope=sess-1');
      expect(path).toContain('status=active');
      expect(path).toContain('limit=50');
      expect(path).toContain('offset=10');
    });

    it('subject 参数也入 query', async () => {
      await listFacts({ subject: 'user.name' });
      const { path } = backendRequestMock.mock.calls[0][0];
      expect(path).toContain('subject=user.name');
    });
  });

  describe('getFact', () => {
    it('对 factId 做 encodeURIComponent', async () => {
      await getFact('a/b c');
      expect(backendRequestMock).toHaveBeenCalledWith(
        expect.objectContaining({
          path: '/api/v1/orchestration/facts/a%2Fb%20c',
        }),
      );
    });
  });

  describe('factsStats', () => {
    it('无 scope 不带 query', async () => {
      await factsStats();
      expect(backendRequestMock).toHaveBeenCalledWith(
        expect.objectContaining({ path: '/api/v1/orchestration/facts/stats' }),
      );
    });

    it('有 scope 带 query', async () => {
      await factsStats('sess-1');
      const { path } = backendRequestMock.mock.calls[0][0];
      expect(path).toBe('/api/v1/orchestration/facts/stats?scope=sess-1');
    });
  });

  describe('ingestFact', () => {
    it('POST + body', async () => {
      await ingestFact({ scope: 'sess-1', text: 'foo', source: 'doc', confidence: 0.9 });
      expect(backendRequestMock).toHaveBeenCalledWith(
        expect.objectContaining({
          path: '/api/v1/orchestration/facts',
          method: 'POST',
          body: { scope: 'sess-1', text: 'foo', source: 'doc', confidence: 0.9 },
        }),
      );
    });
  });

  describe('retractFact', () => {
    it('DELETE + 编码路径', async () => {
      await retractFact('x y');
      expect(backendRequestMock).toHaveBeenCalledWith(
        expect.objectContaining({
          path: '/api/v1/orchestration/facts/x%20y',
          method: 'DELETE',
        }),
      );
    });
  });
});
