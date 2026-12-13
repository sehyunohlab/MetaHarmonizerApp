import { afterEach, describe, expect, it, vi } from 'vitest';
import { bootstrapSession, logout } from './auth';
import {
  ApiError,
  apiFetch,
  apiFetchResponse,
  getAccessToken,
  onTokenChange,
  setAccessToken,
} from './http';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

afterEach(() => {
  setAccessToken(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('access-token store', () => {
  it('stores and clears the in-memory token', () => {
    expect(getAccessToken()).toBeNull();
    setAccessToken('abc');
    expect(getAccessToken()).toBe('abc');
    setAccessToken(null);
    expect(getAccessToken()).toBeNull();
  });

  it('notifies subscribers and stops after unsubscribe', () => {
    const seen: (string | null)[] = [];
    const off = onTokenChange((t) => seen.push(t));
    setAccessToken('t1');
    off();
    setAccessToken('t2');
    expect(seen).toEqual(['t1']);
  });
});

describe('ApiError', () => {
  it('carries status, code, message and details', () => {
    const e = new ApiError(409, 'CONFLICT', 'stale', { current_version: 2 });
    expect(e).toBeInstanceOf(Error);
    expect(e.name).toBe('ApiError');
    expect(e.status).toBe(409);
    expect(e.code).toBe('CONFLICT');
    expect(e.message).toBe('stale');
    expect(e.details).toEqual({ current_version: 2 });
  });
});

describe('apiFetch', () => {
  it('injects the bearer token, sends cookies, and returns parsed JSON', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }));
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('tok-123');

    const data = await apiFetch<{ ok: boolean }>('/studies');
    expect(data).toEqual({ ok: true });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/studies');
    expect(init.credentials).toBe('include');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok-123');
  });

  describe('apiFetchResponse', () => {
    it('returns an authenticated raw response for file downloads', async () => {
      const response = new Response('csv-data', {
        headers: { 'content-type': 'text/csv' },
      });
      const fetchMock = vi.fn().mockResolvedValue(response);
      vi.stubGlobal('fetch', fetchMock);
      setAccessToken('download-token');

      await expect(apiFetchResponse('/export/study/harmonized')).resolves.toBe(response);
      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe('/api/v1/export/study/harmonized');
      expect(new Headers(init.headers).get('Authorization')).toBe('Bearer download-token');
    });
  });

  it('maps the unified error envelope to an ApiError', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        jsonResponse({ error: { code: 'FORBIDDEN', message: 'no', details: { a: 1 } } }, 403),
      ),
    );
    await expect(apiFetch('/admin/users')).rejects.toMatchObject({
      name: 'ApiError',
      status: 403,
      code: 'FORBIDDEN',
      message: 'no',
      details: { a: 1 },
    });
  });

  it('falls back to a plain detail message', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ detail: 'bad input' }, 422)));
    await expect(apiFetch('/harmonize')).rejects.toMatchObject({ status: 422, message: 'bad input' });
  });

  it('explains a bare 413 from the body-size limit', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('Content Too Large', { status: 413 })),
    );
    await expect(apiFetch('/harmonize', { method: 'POST' })).rejects.toMatchObject({
      status: 413,
      code: 'HTTP_413',
      message: 'The upload is too large.',
    });
  });

  it('returns undefined for 204 No Content', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
    await expect(apiFetch('/auth/logout', { method: 'POST' })).resolves.toBeUndefined();
  });
});

describe('logout', () => {
  // A guest's studies are deleted by this request, so a failed call must not
  // look like a sign-out: the session stays usable and the caller sees the error.
  it('keeps the session when the server could not sign out', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    setAccessToken('guest-token');

    await expect(logout()).rejects.toThrow('Failed to fetch');
    expect(getAccessToken()).toBe('guest-token');
  });

  it('clears the session once the server signed out', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
    setAccessToken('guest-token');

    await logout();
    expect(getAccessToken()).toBeNull();
  });
});

describe('bootstrapSession', () => {
  it('skips /auth/me when refresh fails in jwt mode (no spurious 401 or anon rate-limit hit)', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/v1/auth/refresh') {
        return Promise.resolve(jsonResponse({ error: { code: 'UNAUTHORIZED', message: 'no cookie' } }, 401));
      }
      if (url === '/api/v1/config') {
        return Promise.resolve(jsonResponse({ auth_mode: 'jwt', llm_enabled: false }));
      }
      throw new Error(`unexpected fetch to ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    await expect(bootstrapSession()).resolves.toBeNull();
    expect(fetchMock.mock.calls.map(([u]) => u)).toEqual([
      '/api/v1/auth/refresh',
      '/api/v1/config',
    ]);
  });

  it('probes /auth/me when server advertises auth_mode=none (local dev)', async () => {
    const devUser = { id: 1, email: 'dev@local', name: 'Dev', role: 'admin', is_active: true };
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/v1/auth/refresh') {
        return Promise.resolve(jsonResponse({ error: { code: 'UNAUTHORIZED', message: 'no cookie' } }, 401));
      }
      if (url === '/api/v1/config') {
        return Promise.resolve(jsonResponse({ auth_mode: 'none', llm_enabled: false }));
      }
      if (url === '/api/v1/auth/me') {
        return Promise.resolve(jsonResponse(devUser));
      }
      throw new Error(`unexpected fetch to ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    await expect(bootstrapSession()).resolves.toEqual(devUser);
  });
});
