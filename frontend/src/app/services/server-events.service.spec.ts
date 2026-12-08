import { DOCUMENT } from '@angular/common';
import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { of, Subject, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ServerEvent } from '../models/events';
import { ServerEventsService } from './server-events.service';
import { API_BASE_URL } from './web/api.config';
import { AuthClientService } from './web/auth-client.service';
import { AuthStore } from './web/auth.store';

class MockEventSource {
  static instances: MockEventSource[] = [];

  readonly url: string;
  readonly options: EventSourceInit | undefined;
  readonly close = vi.fn(() => {
    this.closed = true;
  });

  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  closed = false;

  private readonly listeners = new Map<string, Set<EventListener>>();

  constructor(url: string | URL, options?: EventSourceInit) {
    this.url = String(url);
    this.options = options;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListener): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: EventListener): void {
    this.listeners.get(type)?.delete(listener);
  }

  emitOpen(): void {
    this.onopen?.(new Event('open'));
  }

  emitError(): void {
    this.onerror?.(new Event('error'));
  }

  emitEvent(type: string, data: string): void {
    const message = new MessageEvent(type, { data });
    for (const listener of this.listeners.get(type) ?? []) {
      listener(message);
    }
  }
}

function setupServerEvents(options?: {
  initialAuthenticated?: boolean;
  hidden?: boolean;
  apiBaseUrl?: string;
  stubEventSource?: boolean;
}) {
  MockEventSource.instances = [];
  const originalEventSource = globalThis.EventSource;
  if (options?.stubEventSource ?? true) {
    Object.defineProperty(globalThis, 'EventSource', {
      configurable: true,
      writable: true,
      value: MockEventSource,
    });
  } else {
    Object.defineProperty(globalThis, 'EventSource', {
      configurable: true,
      writable: true,
      value: undefined,
    });
  }

  const accessToken = signal<string | null>(
    options?.initialAuthenticated ? 'test-access-token' : null,
  );
  const authStore = {
    isAuthenticated: () => accessToken() !== null,
    getAccessToken: () => accessToken(),
  };
  const authClient = {
    createMediaSession: vi.fn(() => of({ expires_in: 900 })),
  };

  let hidden = options?.hidden ?? false;
  const listeners = new Map<string, Set<() => void>>();
  const docStub = {
    get hidden() {
      return hidden;
    },
    get visibilityState(): DocumentVisibilityState {
      return hidden ? 'hidden' : 'visible';
    },
    addEventListener: vi.fn((type: string, cb: () => void) => {
      let set = listeners.get(type);
      if (!set) {
        set = new Set();
        listeners.set(type, set);
      }
      set.add(cb);
    }),
    removeEventListener: vi.fn((type: string, cb: () => void) => {
      listeners.get(type)?.delete(cb);
    }),
  };

  TestBed.resetTestingModule();
  TestBed.configureTestingModule({
    providers: [
      ServerEventsService,
      { provide: AuthStore, useValue: authStore },
      { provide: AuthClientService, useValue: authClient },
      { provide: API_BASE_URL, useValue: options?.apiBaseUrl ?? 'http://api.local' },
      { provide: DOCUMENT, useValue: docStub },
    ],
  });

  const service = TestBed.inject(ServerEventsService);
  TestBed.tick();

  return {
    service,
    accessToken,
    authClient,
    docStub,
    setHidden: (next: boolean) => {
      hidden = next;
    },
    triggerVisibilityChange: () => {
      for (const cb of listeners.get('visibilitychange') ?? []) {
        cb();
      }
    },
    restore: () => {
      Object.defineProperty(globalThis, 'EventSource', {
        configurable: true,
        writable: true,
        value: originalEventSource,
      });
    },
  };
}

describe('ServerEventsService', () => {
  let cleanup: (() => void) | null = null;

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    cleanup?.();
    cleanup = null;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('opens EventSource on authentication and closes immediately on logout', () => {
    const ctx = setupServerEvents({ initialAuthenticated: false });
    cleanup = ctx.restore;

    expect(MockEventSource.instances).toHaveLength(0);
    expect(ctx.service.connected()).toBe(false);

    ctx.accessToken.set('token-1');
    TestBed.tick();

    expect(MockEventSource.instances).toHaveLength(1);
    const source = MockEventSource.instances[0];
    expect(source.url).toBe('http://api.local/api/v1/events');
    expect(source.options).toEqual({ withCredentials: true });

    source.emitOpen();
    expect(ctx.service.connected()).toBe(true);

    ctx.accessToken.set(null);
    TestBed.tick();

    expect(source.close).toHaveBeenCalledTimes(1);
    expect(ctx.service.connected()).toBe(false);
  });

  it('parses and routes typed events while ignoring malformed payloads', () => {
    const ctx = setupServerEvents({ initialAuthenticated: true });
    cleanup = ctx.restore;

    const allEvents: ServerEvent[] = [];
    const batchEvents: unknown[] = [];
    const mediaEvents: unknown[] = [];
    const backfillEvents: unknown[] = [];
    const taggerEvents: unknown[] = [];
    const storageEvents: unknown[] = [];

    ctx.service.events$.subscribe((event) => allEvents.push(event));
    ctx.service.on('batch.updated').subscribe((event) => batchEvents.push(event));
    ctx.service.on('media.updated').subscribe((event) => mediaEvents.push(event));
    ctx.service.on('backfill.updated').subscribe((event) => backfillEvents.push(event));
    ctx.service.on('tagger.updated').subscribe((event) => taggerEvents.push(event));
    ctx.service.on('storage.updated').subscribe((event) => storageEvents.push(event));

    const source = MockEventSource.instances[0];
    source.emitEvent('batch.updated', '{bad json');
    source.emitEvent('batch.updated', 'null');
    source.emitEvent('batch.updated', '[]');
    source.emitEvent('batch.updated', '');
    source.emitEvent('batch.updated', JSON.stringify({ batch_id: 'b1', status: 'done' }));
    source.emitEvent(
      'media.updated',
      JSON.stringify({ media_id: 'm1', tagging_status: 'done', version: 2 }),
    );
    source.emitEvent(
      'backfill.updated',
      JSON.stringify({ batch_id: 'bf1', status: 'running', processed: 3, total: 10 }),
    );
    source.emitEvent(
      'tagger.updated',
      JSON.stringify({
        active: 'wd_v3',
        status: 'ready',
        target: null,
        error: null,
        execution_provider: 'CPUExecutionProvider',
      }),
    );
    source.emitEvent(
      'storage.updated',
      JSON.stringify({ scanning: true, available: true, migration_status: null }),
    );

    expect(allEvents).toHaveLength(5);
    expect(batchEvents).toEqual([{ batch_id: 'b1', status: 'done' }]);
    expect(mediaEvents).toEqual([{ media_id: 'm1', tagging_status: 'done', version: 2 }]);
    expect(backfillEvents).toEqual([
      { batch_id: 'bf1', status: 'running', processed: 3, total: 10 },
    ]);
    expect(taggerEvents).toEqual([
      {
        active: 'wd_v3',
        status: 'ready',
        target: null,
        error: null,
        execution_provider: 'CPUExecutionProvider',
      },
    ]);
    expect(storageEvents).toEqual([
      { scanning: true, available: true, migration_status: null },
    ]);
  });

  it('reconnects with capped exponential backoff, refreshes media session, and emits reconnected$', async () => {
    const ctx = setupServerEvents({ initialAuthenticated: true });
    cleanup = ctx.restore;

    let reconnectCount = 0;
    ctx.service.reconnected$.subscribe(() => {
      reconnectCount += 1;
    });

    const first = MockEventSource.instances[0];
    first.emitOpen();
    expect(ctx.service.connected()).toBe(true);
    expect(reconnectCount).toBe(0);

    // First disconnect -> 1s backoff
    first.emitError();
    expect(ctx.service.connected()).toBe(false);
    expect(first.close).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(999);
    expect(MockEventSource.instances).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(ctx.authClient.createMediaSession).toHaveBeenCalledTimes(1);
    expect(MockEventSource.instances).toHaveLength(2);

    // Fail immediately before open -> 2s, 5s, 10s, 30s, 30s
    const expectedDelays = [2000, 5000, 10_000, 30_000, 30_000];
    for (const delay of expectedDelays) {
      const current = MockEventSource.instances[MockEventSource.instances.length - 1];
      current.emitError();
      const countBefore = MockEventSource.instances.length;

      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(MockEventSource.instances).toHaveLength(countBefore);

      await vi.advanceTimersByTimeAsync(1);
      expect(MockEventSource.instances).toHaveLength(countBefore + 1);
    }

    // Opening after prior connection emits reconnected$ and resets backoff
    const recovered = MockEventSource.instances[MockEventSource.instances.length - 1];
    recovered.emitOpen();
    expect(ctx.service.connected()).toBe(true);
    expect(reconnectCount).toBe(1);

    // Next disconnect resets back to 1s delay
    recovered.emitError();
    const countAfterReset = MockEventSource.instances.length;
    await vi.advanceTimersByTimeAsync(1000);
    expect(MockEventSource.instances).toHaveLength(countAfterReset + 1);
  });

  it('retries backoff if createMediaSession fails during reconnect', async () => {
    const ctx = setupServerEvents({ initialAuthenticated: true });
    cleanup = ctx.restore;

    const first = MockEventSource.instances[0];
    first.emitOpen();

    ctx.authClient.createMediaSession.mockReturnValueOnce(throwError(() => new Error('offline')));
    first.emitError();

    await vi.advanceTimersByTimeAsync(1000);
    expect(ctx.authClient.createMediaSession).toHaveBeenCalledTimes(1);
    expect(MockEventSource.instances).toHaveLength(1);

    // Next attempt (2s) succeeds
    await vi.advanceTimersByTimeAsync(2000);
    expect(ctx.authClient.createMediaSession).toHaveBeenCalledTimes(2);
    expect(MockEventSource.instances).toHaveLength(2);
  });

  it('does not emit reconnected$ on fresh login after logout', async () => {
    const ctx = setupServerEvents({ initialAuthenticated: true });
    cleanup = ctx.restore;

    let reconnectCount = 0;
    ctx.service.reconnected$.subscribe(() => {
      reconnectCount += 1;
    });

    MockEventSource.instances[0].emitOpen();
    expect(reconnectCount).toBe(0);

    // Logout
    ctx.accessToken.set(null);
    TestBed.tick();

    // Re-login
    ctx.accessToken.set('token-2');
    TestBed.tick();
    expect(MockEventSource.instances).toHaveLength(2);
    MockEventSource.instances[1].emitOpen();
    expect(reconnectCount).toBe(0);
  });

  it('pauses reconnects while document is hidden and retries immediately when visible', async () => {
    const ctx = setupServerEvents({ initialAuthenticated: true, hidden: false });
    cleanup = ctx.restore;

    const first = MockEventSource.instances[0];
    first.emitOpen();

    ctx.setHidden(true);
    first.emitError();

    await vi.advanceTimersByTimeAsync(60_000);
    expect(ctx.authClient.createMediaSession).not.toHaveBeenCalled();
    expect(MockEventSource.instances).toHaveLength(1);

    ctx.setHidden(false);
    ctx.triggerVisibilityChange();

    expect(ctx.authClient.createMediaSession).toHaveBeenCalledTimes(1);
    expect(MockEventSource.instances).toHaveLength(2);
  });

  it('cancels pending media-session renewal on logout', async () => {
    const ctx = setupServerEvents({ initialAuthenticated: true });
    cleanup = ctx.restore;

    const sessionSubject = new Subject<{ expires_in: number }>();
    ctx.authClient.createMediaSession.mockReturnValueOnce(sessionSubject.asObservable());

    const first = MockEventSource.instances[0];
    first.emitOpen();
    first.emitError();

    await vi.advanceTimersByTimeAsync(1000);
    expect(ctx.authClient.createMediaSession).toHaveBeenCalledTimes(1);

    // Logout while media-session request is in flight
    ctx.accessToken.set(null);
    TestBed.tick();

    sessionSubject.next({ expires_in: 900 });
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it('cleans up EventSource, timers, listeners, and subjects on destroy', async () => {
    const ctx = setupServerEvents({ initialAuthenticated: true });
    cleanup = ctx.restore;

    const completed = { events: false, reconnected: false };
    ctx.service.events$.subscribe({ complete: () => (completed.events = true) });
    ctx.service.reconnected$.subscribe({ complete: () => (completed.reconnected = true) });

    const source = MockEventSource.instances[0];
    source.emitOpen();
    source.emitError();

    TestBed.resetTestingModule();

    expect(source.close).toHaveBeenCalledTimes(1);
    expect(ctx.docStub.removeEventListener).toHaveBeenCalledWith(
      'visibilitychange',
      expect.any(Function),
    );
    expect(completed).toEqual({ events: true, reconnected: true });

    await vi.advanceTimersByTimeAsync(10_000);
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it('no-ops gracefully when EventSource is unavailable', () => {
    const ctx = setupServerEvents({ initialAuthenticated: true, stubEventSource: false });
    cleanup = ctx.restore;

    expect(ctx.service.connected()).toBe(false);
    expect(MockEventSource.instances).toHaveLength(0);
  });
});
