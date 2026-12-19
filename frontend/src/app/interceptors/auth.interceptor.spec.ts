import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { provideRouter, Router } from '@angular/router';
import { authInterceptor, isAccessTokenExpired } from './auth.interceptor';
import { AuthStore, LOCAL_STORAGE, SESSION_STORAGE } from '../services/web/auth.store';
import { API_BASE_URL } from '../services/web/api.config';

function jwt(exp: number): string {
  const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, '').replace(/\+/g, '-').replace(/\//g, '_');
  return `${b64({ alg: 'HS256', typ: 'JWT' })}.${b64({ sub: 'u', exp })}.sig`;
}

const mockTokens = { access_token: 'new-at', refresh_token: 'new-rt', token_type: 'bearer' };

function createStorage(): Storage {
  const store: Record<string, string> = {};
  return {
    getItem: (k) => store[k] ?? null,
    setItem: (k, v) => { store[k] = v; },
    removeItem: (k) => { delete store[k]; },
    clear: () => { Object.keys(store).forEach(k => delete store[k]); },
    get length() { return Object.keys(store).length; },
    key: (i) => Object.keys(store)[i] ?? null,
  };
}

describe('authInterceptor', () => {
  let http: HttpClient;
  let httpMock: HttpTestingController;
  let authStore: AuthStore;
  let router: Router;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withInterceptors([authInterceptor])),
        provideHttpClientTesting(),
        provideRouter([]),
        { provide: API_BASE_URL, useValue: '' },
        { provide: LOCAL_STORAGE, useFactory: createStorage },
        { provide: SESSION_STORAGE, useFactory: createStorage },
      ],
    });

    http = TestBed.inject(HttpClient);
    httpMock = TestBed.inject(HttpTestingController);
    authStore = TestBed.inject(AuthStore);
    router = TestBed.inject(Router);
  });

  afterEach(() => httpMock.verify());

  it('attaches Authorization header when access token is present', () => {
    authStore.setTokens({ access_token: 'my-token', refresh_token: 'rt', token_type: 'bearer' }, false);

    http.get('/api/v1/media').subscribe();

    const req = httpMock.expectOne('/api/v1/media');
    expect(req.request.headers.get('Authorization')).toBe('Bearer my-token');
    req.flush([]);
  });

  it('does not attach Authorization header when no token', () => {
    http.get('/api/v1/media').subscribe();

    const req = httpMock.expectOne('/api/v1/media');
    expect(req.request.headers.get('Authorization')).toBeNull();
    req.flush([]);
  });

  it('skips auth endpoints - no header added', () => {
    authStore.setTokens({ access_token: 'my-token', refresh_token: 'rt', token_type: 'bearer' }, false);

    http.post('/api/v1/auth/login', {}).subscribe();

    const req = httpMock.expectOne('/api/v1/auth/login');
    expect(req.request.headers.get('Authorization')).toBeNull();
    req.flush(mockTokens);
  });

  it('attaches Authorization header to /api/v1/auth/media-session and retries on 401', () => {
    authStore.setTokens({ access_token: 'expired-at', refresh_token: 'valid-rt', token_type: 'bearer' }, false);
    const results: unknown[] = [];

    http.post('/api/v1/auth/media-session', {}).subscribe(r => results.push(r));

    const original = httpMock.expectOne('/api/v1/auth/media-session');
    expect(original.request.headers.get('Authorization')).toBe('Bearer expired-at');
    original.flush({ code: 'not_authenticated' }, { status: 401, statusText: 'Unauthorized' });

    const refresh = httpMock.expectOne('/api/v1/auth/refresh');
    expect(refresh.request.body).toEqual({ refresh_token: 'valid-rt' });
    refresh.flush(mockTokens);

    const retry = httpMock.expectOne('/api/v1/auth/media-session');
    expect(retry.request.headers.get('Authorization')).toBe('Bearer new-at');
    retry.flush({ expires_in: 900 });

    expect(results).toEqual([{ expires_in: 900 }]);
  });

  it('on 401, refreshes token and retries original request', () => {
    authStore.setTokens({ access_token: 'expired-at', refresh_token: 'valid-rt', token_type: 'bearer' }, false);
    const results: unknown[] = [];

    http.get('/api/v1/me').subscribe(r => results.push(r));

    const original = httpMock.expectOne('/api/v1/me');
    expect(original.request.headers.get('Authorization')).toBe('Bearer expired-at');
    original.flush({ code: 'not_authenticated' }, { status: 401, statusText: 'Unauthorized' });

    const refresh = httpMock.expectOne('/api/v1/auth/refresh');
    expect(refresh.request.body).toEqual({ refresh_token: 'valid-rt' });
    refresh.flush(mockTokens);

    const retry = httpMock.expectOne('/api/v1/me');
    expect(retry.request.headers.get('Authorization')).toBe('Bearer new-at');
    retry.flush({ id: 'u1' });

    expect(results).toEqual([{ id: 'u1' }]);
  });

  it('on 401, stores new tokens after successful refresh', () => {
    authStore.setTokens({ access_token: 'expired-at', refresh_token: 'valid-rt', token_type: 'bearer' }, true);

    http.get('/api/v1/me').subscribe();
    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });
    httpMock.expectOne('/api/v1/auth/refresh').flush(mockTokens);
    httpMock.expectOne('/api/v1/me').flush({});

    expect(authStore.getAccessToken()).toBe('new-at');
    expect(authStore.getRefreshToken()).toBe('new-rt');
  });

  it('on 401 with no refresh token, clears store and navigates to /login with the current page', () => {
    window.history.pushState(null, '', '/album/1?sort=new');
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(true);

    http.get('/api/v1/me').subscribe({ error: () => {} });
    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });

    expect(authStore.getAccessToken()).toBeNull();
    expect(navigateSpy).toHaveBeenCalledWith(['/login'], {
      queryParams: { returnUrl: '/album/1?sort=new' },
    });
  });

  it('on 401 with failing refresh, clears store and navigates to /login with the current page', () => {
    window.history.pushState(null, '', '/album/1');
    authStore.setTokens({ access_token: 'expired', refresh_token: 'bad-rt', token_type: 'bearer' }, false);
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(true);

    http.get('/api/v1/me').subscribe({ error: () => {} });
    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });
    httpMock.expectOne('/api/v1/auth/refresh').flush({}, { status: 401, statusText: 'Unauthorized' });

    expect(authStore.getAccessToken()).toBeNull();
    expect(navigateSpy).toHaveBeenCalledWith(['/login'], { queryParams: { returnUrl: '/album/1' } });
  });

  it('on 401 while already on /login, keeps the login page and its destination', () => {
    window.history.pushState(null, '', '/login?returnUrl=%2Falbum%2F1');
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(true);

    http.get('/api/v1/me').subscribe({ error: () => {} });
    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });

    expect(navigateSpy).not.toHaveBeenCalled();
  });

  it('concurrent 401s only trigger one refresh and all retry with the new token', () => {
    authStore.setTokens({ access_token: 'expired', refresh_token: 'rt', token_type: 'bearer' }, false);
    const meResults: unknown[] = [];
    const tagResults: unknown[] = [];

    http.get('/api/v1/me').subscribe(res => meResults.push(res));
    http.get('/api/v1/tags').subscribe(res => tagResults.push(res));

    const [req1, req2] = httpMock.match(r => r.url === '/api/v1/me' || r.url === '/api/v1/tags');
    req1.flush({}, { status: 401, statusText: 'Unauthorized' });
    req2.flush({}, { status: 401, statusText: 'Unauthorized' });

    const refreshReqs = httpMock.match('/api/v1/auth/refresh');
    expect(refreshReqs.length).toBe(1);
    refreshReqs[0].flush(mockTokens);

    const retryMe = httpMock.expectOne('/api/v1/me');
    const retryTags = httpMock.expectOne('/api/v1/tags');
    expect(retryMe.request.headers.get('Authorization')).toBe('Bearer new-at');
    expect(retryTags.request.headers.get('Authorization')).toBe('Bearer new-at');
    retryMe.flush({ id: 'u1' });
    retryTags.flush(['cat']);

    expect(meResults).toEqual([{ id: 'u1' }]);
    expect(tagResults).toEqual([['cat']]);
  });

  it('concurrent 401s all fail cleanly without hanging when refresh fails', () => {
    window.history.pushState(null, '', '/gallery');
    authStore.setTokens({ access_token: 'expired', refresh_token: 'bad-rt', token_type: 'bearer' }, false);
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(true);

    const errors: unknown[] = [];
    http.get('/api/v1/me').subscribe({ error: err => errors.push(['me', err.status]) });
    http.get('/api/v1/tags').subscribe({ error: err => errors.push(['tags', err.status]) });
    http.get('/api/v1/albums').subscribe({ error: err => errors.push(['albums', err.status]) });

    const [req1, req2, req3] = httpMock.match(
      r => r.url === '/api/v1/me' || r.url === '/api/v1/tags' || r.url === '/api/v1/albums',
    );
    req1.flush({}, { status: 401, statusText: 'Unauthorized' });
    req2.flush({}, { status: 401, statusText: 'Unauthorized' });
    req3.flush({}, { status: 401, statusText: 'Unauthorized' });

    const refreshReqs = httpMock.match('/api/v1/auth/refresh');
    expect(refreshReqs.length).toBe(1);
    refreshReqs[0].flush({ code: 'invalid_token' }, { status: 401, statusText: 'Unauthorized' });

    expect(authStore.isRefreshing).toBe(false);
    expect(authStore.getAccessToken()).toBeNull();
    expect(navigateSpy).toHaveBeenCalledTimes(1);
    expect(navigateSpy).toHaveBeenCalledWith(['/login'], { queryParams: { returnUrl: '/gallery' } });
    expect(errors).toHaveLength(3);
    expect(errors).toEqual(
      expect.arrayContaining([
        ['me', 401],
        ['tags', 401],
        ['albums', 401],
      ]),
    );
  });

  it('adopts tokens another tab rotated instead of spending the old refresh token', () => {
    authStore.setTokens({ access_token: 'old-at', refresh_token: 'old-rt', token_type: 'bearer' }, true);
    const ls = TestBed.inject(LOCAL_STORAGE);
    http.get('/api/v1/me').subscribe();
    ls.setItem('zukan_at', 'other-at');
    ls.setItem('zukan_rt', 'other-rt');

    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });

    httpMock.expectNone('/api/v1/auth/refresh');
    const retry = httpMock.expectOne('/api/v1/me');
    expect(retry.request.headers.get('Authorization')).toBe('Bearer other-at');
    retry.flush({});
  });

  it('keeps the session when the refresh fails because the server is restarting', () => {
    const navigate = vi.spyOn(router, 'navigate').mockResolvedValue(true);
    authStore.setTokens({ access_token: 'at', refresh_token: 'rt', token_type: 'bearer' }, true);
    let status = 0;
    http.get('/api/v1/me').subscribe({ error: (err) => (status = err.status) });
    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });
    httpMock.expectOne('/api/v1/auth/refresh').flush({}, { status: 502, statusText: 'Bad Gateway' });

    expect(status).toBe(502);
    expect(authStore.getRefreshToken()).toBe('rt');
    expect(navigate).not.toHaveBeenCalled();
  });

  it('non-401 errors pass through without refresh attempt', () => {
    authStore.setTokens({ access_token: 'at', refresh_token: 'rt', token_type: 'bearer' }, false);
    let caughtStatus = 0;

    http.get('/api/v1/me').subscribe({ error: err => (caughtStatus = err.status) });
    httpMock.expectOne('/api/v1/me').flush({}, { status: 403, statusText: 'Forbidden' });

    expect(caughtStatus).toBe(403);
    httpMock.expectNone('/api/v1/auth/refresh');
  });

  it('keeps new tokens and does not redirect when refresh succeeds and retried request returns 500', () => {
    window.history.pushState(null, '', '/gallery');
    authStore.setTokens({ access_token: 'expired-at', refresh_token: 'valid-rt', token_type: 'bearer' }, false);
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(true);
    let caughtStatus = 0;

    http.get('/api/v1/me').subscribe({ error: err => (caughtStatus = err.status) });
    httpMock.expectOne('/api/v1/me').flush({}, { status: 401, statusText: 'Unauthorized' });
    httpMock.expectOne('/api/v1/auth/refresh').flush(mockTokens);
    httpMock.expectOne('/api/v1/me').flush({}, { status: 500, statusText: 'Internal Server Error' });

    expect(caughtStatus).toBe(500);
    expect(authStore.isRefreshing).toBe(false);
    expect(authStore.getAccessToken()).toBe('new-at');
    expect(authStore.getRefreshToken()).toBe('new-rt');
    expect(navigateSpy).not.toHaveBeenCalled();
  });

  describe('expired access token', () => {
    const now = () => Math.floor(Date.now() / 1000);

    it('isAccessTokenExpired detects past, future and non-JWT tokens', () => {
      expect(isAccessTokenExpired(jwt(now() - 60))).toBe(true);
      expect(isAccessTokenExpired(jwt(now() + 10))).toBe(true);
      expect(isAccessTokenExpired(jwt(now() + 3600))).toBe(false);
      expect(isAccessTokenExpired('opaque-token')).toBe(false);
      expect(isAccessTokenExpired('a.%%%.c')).toBe(false);
    });

    it('refreshes once before sending concurrent requests, never sending the dead token', () => {
      authStore.setTokens({ access_token: jwt(now() - 60), refresh_token: 'valid-rt', token_type: 'bearer' }, false);

      http.get('/api/v1/media/a/file').subscribe();
      http.get('/api/v1/media/b/file').subscribe();
      http.get('/api/v1/media/c/file').subscribe();

      httpMock.expectNone(r => r.url.startsWith('/api/v1/media/'));
      const refreshReq = httpMock.expectOne('/api/v1/auth/refresh');
      refreshReq.flush(mockTokens);

      for (const id of ['a', 'b', 'c']) {
        const req = httpMock.expectOne(`/api/v1/media/${id}/file`);
        expect(req.request.headers.get('Authorization')).toBe('Bearer new-at');
        req.flush({});
      }
    });

    it('sends a still-valid JWT without refreshing', () => {
      const valid = jwt(now() + 3600);
      authStore.setTokens({ access_token: valid, refresh_token: 'valid-rt', token_type: 'bearer' }, false);

      http.get('/api/v1/media').subscribe();

      httpMock.expectNone('/api/v1/auth/refresh');
      const req = httpMock.expectOne('/api/v1/media');
      expect(req.request.headers.get('Authorization')).toBe(`Bearer ${valid}`);
      req.flush([]);
    });
  });
});
