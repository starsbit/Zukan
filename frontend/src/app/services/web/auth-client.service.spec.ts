import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { AuthClientService } from './auth-client.service';
import { API_BASE_URL } from './api.config';

describe('AuthClientService', () => {
  let service: AuthClientService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: API_BASE_URL, useValue: '' },
      ],
    });
    service = TestBed.inject(AuthClientService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('login sends form-encoded POST with credentials', () => {
    const body = { username: 'saber', password: 'password123', remember_me: false };
    const mock = { access_token: 'a', refresh_token: 'r', token_type: 'bearer' };

    service.login(body).subscribe(res => expect(res).toEqual(mock));

    const req = http.expectOne('/api/v1/auth/login');
    expect(req.request.method).toBe('POST');
    expect(req.request.withCredentials).toBe(true);
    expect(req.request.headers.get('Content-Type')).toBe('application/x-www-form-urlencoded');
    expect(req.request.body).toContain('username=saber');
    req.flush(mock);
  });

  it('refresh sends POST with refresh token and credentials', () => {
    const body = { refresh_token: 'old-token' };
    const mock = { access_token: 'new-a', refresh_token: 'new-r', token_type: 'bearer' };

    service.refresh(body).subscribe(res => expect(res).toEqual(mock));

    const req = http.expectOne('/api/v1/auth/refresh');
    expect(req.request.method).toBe('POST');
    expect(req.request.withCredentials).toBe(true);
    expect(req.request.body).toEqual(body);
    req.flush(mock);
  });

  it('logout sends POST with refresh token and credentials', () => {
    const body = { refresh_token: 'old-token' };

    service.logout(body).subscribe();

    const req = http.expectOne('/api/v1/auth/logout');
    expect(req.request.method).toBe('POST');
    expect(req.request.withCredentials).toBe(true);
    expect(req.request.body).toEqual(body);
    req.flush(null, { status: 204, statusText: 'No Content' });
  });

  it('demo, setup, exchange, and createMediaSession send POST with credentials', () => {
    const mockTokens = { access_token: 'a', refresh_token: 'r', token_type: 'bearer' };

    service.demo().subscribe(res => expect(res).toEqual(mockTokens));
    const demoReq = http.expectOne('/api/v1/auth/demo');
    expect(demoReq.request.method).toBe('POST');
    expect(demoReq.request.withCredentials).toBe(true);
    demoReq.flush(mockTokens);

    service.setup('admin', 'secret123', 'tok').subscribe(res => expect(res).toEqual(mockTokens));
    const setupReq = http.expectOne('/api/v1/auth/setup');
    expect(setupReq.request.method).toBe('POST');
    expect(setupReq.request.withCredentials).toBe(true);
    setupReq.flush(mockTokens);

    service.exchange('code-1').subscribe(res => expect(res).toEqual(mockTokens));
    const exchangeReq = http.expectOne('/api/v1/auth/oidc/exchange');
    expect(exchangeReq.request.method).toBe('POST');
    expect(exchangeReq.request.withCredentials).toBe(true);
    exchangeReq.flush(mockTokens);

    service.createMediaSession().subscribe(res => expect(res).toEqual({ expires_in: 900 }));
    const sessionReq = http.expectOne('/api/v1/auth/media-session');
    expect(sessionReq.request.method).toBe('POST');
    expect(sessionReq.request.withCredentials).toBe(true);
    sessionReq.flush({ expires_in: 900 });
  });
});
