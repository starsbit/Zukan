import { DOCUMENT } from '@angular/common';
import { TestBed } from '@angular/core/testing';
import { Router } from '@angular/router';
import { BehaviorSubject, of, Subject } from 'rxjs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AuthService } from './auth.service';
import { UserStore } from './user.store';
import { UploadTrackerService } from './upload-tracker.service';
import { AdminClientService } from './web/admin-client.service';
import { AuthClientService } from './web/auth-client.service';
import { AuthStore, RefreshResult } from './web/auth.store';
import { UsersClientService } from './web/users-client.service';

function setupAuthService(options?: {
  authenticated?: boolean;
  visibilityState?: DocumentVisibilityState;
}) {
  let authenticated = options?.authenticated ?? true;
  let visibilityState: DocumentVisibilityState = options?.visibilityState ?? 'visible';
  const listeners = new Map<string, Set<() => void>>();
  const refreshResult$ = new BehaviorSubject<RefreshResult | null>(null);

  const authClient = {
    login: vi.fn(() =>
      of({
        access_token: 'access',
        refresh_token: 'refresh',
        token_type: 'bearer',
      }),
    ),
    demo: vi.fn(() =>
      of({
        access_token: 'demo-access',
        refresh_token: 'demo-refresh',
        token_type: 'bearer',
      }),
    ),
    setup: vi.fn(() =>
      of({
        access_token: 'setup-access',
        refresh_token: 'setup-refresh',
        token_type: 'bearer',
      }),
    ),
    exchange: vi.fn(() =>
      of({
        access_token: 'oidc-access',
        refresh_token: 'oidc-refresh',
        token_type: 'bearer',
      }),
    ),
    logout: vi.fn(() => of(void 0)),
    createMediaSession: vi.fn(() => of({ expires_in: 900 })),
  };
  const usersClient = {
    getMe: vi.fn(() =>
      of({
        id: 'u1',
        username: 'stars',
        email: 'stars@example.com',
        show_nsfw: false,
        tag_confidence_threshold: 0.5,
        version: 1,
        created_at: '2026-04-02T10:00:00Z',
        storage_used_mb: 0,
      }),
    ),
  };
  const authStore = {
    setTokens: vi.fn(() => {
      authenticated = true;
    }),
    getRefreshToken: vi.fn(() => 'refresh'),
    getAccessToken: vi.fn(() => (authenticated ? 'access' : null)),
    isAuthenticated: vi.fn(() => authenticated),
    setSignedOut: vi.fn(),
    clear: vi.fn(() => {
      authenticated = false;
    }),
    refreshResult$,
  };
  const userStore = {
    set: vi.fn(),
    clear: vi.fn(),
  };
  const uploadTracker = {
    reset: vi.fn(),
  };
  const router = {
    navigate: vi.fn(),
  };
  const doc = {
    get visibilityState() {
      return visibilityState;
    },
    addEventListener: vi.fn((type: string, cb: () => void) => {
      const set = listeners.get(type) ?? new Set<() => void>();
      set.add(cb);
      listeners.set(type, set);
    }),
    removeEventListener: vi.fn((type: string, cb: () => void) => {
      listeners.get(type)?.delete(cb);
    }),
  };

  TestBed.configureTestingModule({
    providers: [
      AuthService,
      { provide: AuthClientService, useValue: authClient },
      { provide: UsersClientService, useValue: usersClient },
      { provide: AdminClientService, useValue: { updateUser: vi.fn(), deleteUser: vi.fn() } },
      { provide: AuthStore, useValue: authStore },
      { provide: UserStore, useValue: userStore },
      { provide: UploadTrackerService, useValue: uploadTracker },
      { provide: Router, useValue: router },
      { provide: DOCUMENT, useValue: doc },
    ],
  });

  const service = TestBed.inject(AuthService);

  return {
    service,
    authClient,
    authStore,
    userStore,
    uploadTracker,
    router,
    refreshResult$,
    setAuthenticated: (next: boolean) => {
      authenticated = next;
    },
    triggerVisibilityChange: (state: DocumentVisibilityState) => {
      visibilityState = state;
      listeners.get('visibilitychange')?.forEach((cb) => cb());
    },
  };
}

describe('AuthService', () => {
  afterEach(() => {
    vi.useRealTimers();
    TestBed.resetTestingModule();
  });

  it('resets upload tracking after a successful login', async () => {
    const { service, authStore, uploadTracker, userStore } = setupAuthService({ authenticated: false });

    await new Promise<void>((resolve, reject) => {
      service.login('stars', 'secret', true).subscribe({
        next: () => resolve(),
        error: reject,
      });
    });

    expect(authStore.setTokens).toHaveBeenCalledTimes(1);
    expect(authStore.setSignedOut).toHaveBeenCalledWith(false);
    expect(uploadTracker.reset).toHaveBeenCalledTimes(1);
    expect(userStore.set).toHaveBeenCalledWith(expect.objectContaining({ id: 'u1' }));
  });

  it('resets upload tracking and clears media session timer during logout cleanup', async () => {
    vi.useFakeTimers();
    const { service, authClient, authStore, uploadTracker, userStore, router } = setupAuthService();

    service.ensureMediaSession().subscribe();
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    await new Promise<void>((resolve, reject) => {
      service.logout().subscribe({
        next: () => resolve(),
        error: reject,
      });
    });

    expect(authClient.logout).toHaveBeenCalledWith({ refresh_token: 'refresh' });
    expect(uploadTracker.reset).toHaveBeenCalledTimes(1);
    expect(authStore.clear).toHaveBeenCalledTimes(1);
    expect(authStore.setSignedOut).toHaveBeenCalledWith(true);
    expect(userStore.clear).toHaveBeenCalledTimes(1);
    expect(router.navigate).toHaveBeenCalledWith(['/login']);

    vi.advanceTimersByTime(900_000);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);
  });

  it('ensureMediaSession skips when unauthenticated', () => {
    const { service, authClient } = setupAuthService({ authenticated: false });

    let completed = false;
    service.ensureMediaSession().subscribe({
      complete: () => {
        completed = true;
      },
    });

    expect(completed).toBe(true);
    expect(authClient.createMediaSession).not.toHaveBeenCalled();
  });

  it('ensureMediaSession deduplicates concurrent in-flight requests and skips when fresh', () => {
    const { service, authClient } = setupAuthService();
    const subject = new Subject<{ expires_in: number }>();
    authClient.createMediaSession.mockReturnValueOnce(subject.asObservable());

    let done1 = false;
    let done2 = false;
    service.ensureMediaSession().subscribe({ complete: () => (done1 = true) });
    service.ensureMediaSession().subscribe({ complete: () => (done2 = true) });

    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    subject.next({ expires_in: 900 });
    subject.complete();
    expect(done1).toBe(true);
    expect(done2).toBe(true);

    // Subsequent non-forced call while fresh is skipped
    service.ensureMediaSession().subscribe();
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    // Forced call triggers renewal
    service.ensureMediaSession(true).subscribe();
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(2);
  });

  it('schedules silent renewal timer at ~70% of expires_in (min 30s)', () => {
    vi.useFakeTimers();
    const { service, authClient } = setupAuthService();

    authClient.createMediaSession.mockReturnValueOnce(of({ expires_in: 100 }));
    service.ensureMediaSession().subscribe();
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    // 70% of 100s = 70s
    vi.advanceTimersByTime(69_999);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(1);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(2);

    // Enforces minimum 30s delay for short TTLs
    authClient.createMediaSession.mockReturnValueOnce(of({ expires_in: 10 }));
    service.ensureMediaSession(true).subscribe();
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(3);

    vi.advanceTimersByTime(29_999);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(3);

    vi.advanceTimersByTime(1);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(4);
  });

  it('renews on visibilitychange when visible and near or past expiry', () => {
    vi.useFakeTimers();
    const { service, authClient, triggerVisibilityChange } = setupAuthService({
      visibilityState: 'hidden',
    });

    authClient.createMediaSession.mockReturnValue(of({ expires_in: 100 }));
    service.ensureMediaSession().subscribe();
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    // Still fresh at +30s
    vi.advanceTimersByTime(30_000);
    triggerVisibilityChange('visible');
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    // At +70s (within 30% lead time), tab becomes visible -> renews
    vi.advanceTimersByTime(40_000);
    // Note: timer also fires at 70s; let's test hidden tab case where timer is delayed or past expiry
    authClient.createMediaSession.mockClear();
    vi.setSystemTime(Date.now() + 80_000);
    triggerVisibilityChange('visible');
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);
  });

  it('updates renewal timer after login, demo, setup, exchange, and token refresh', () => {
    vi.useFakeTimers();
    const { service, authClient, refreshResult$ } = setupAuthService({ authenticated: false });

    service.demo().subscribe();
    vi.advanceTimersByTime(630_000);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(1);

    service.setup('admin', 'pass', 'tok').subscribe();
    vi.advanceTimersByTime(630_000);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(2);

    service.exchange('code').subscribe();
    vi.advanceTimersByTime(630_000);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(3);

    refreshResult$.next({ token: 'new-at' });
    vi.advanceTimersByTime(630_000);
    expect(authClient.createMediaSession).toHaveBeenCalledTimes(4);
  });

  it('remembers an SSO login across tabs and restarts', () => {
    const { service, authStore } = setupAuthService({ authenticated: false });
    service.exchange('code').subscribe();
    expect(authStore.setTokens).toHaveBeenCalledWith(
      expect.objectContaining({ refresh_token: 'oidc-refresh' }),
      true,
    );
  });
});
