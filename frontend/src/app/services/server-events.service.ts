import { DOCUMENT } from '@angular/common';
import { DestroyRef, effect, inject, Injectable, signal } from '@angular/core';
import { Observable, Subject, Subscription, filter, map } from 'rxjs';
import {
  SERVER_EVENT_TYPES,
  ServerEvent,
  ServerEventPayloadMap,
  ServerEventType,
} from '../models/events';
import { API_BASE_URL } from './web/api.config';
import { AuthClientService } from './web/auth-client.service';
import { AuthStore } from './web/auth.store';

const RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10_000, 30_000] as const;

@Injectable({ providedIn: 'root' })
export class ServerEventsService {
  private readonly authStore = inject(AuthStore);
  private readonly authClient = inject(AuthClientService);
  private readonly apiBaseUrl = inject(API_BASE_URL);
  private readonly doc = inject(DOCUMENT);
  private readonly destroyRef = inject(DestroyRef);

  private readonly eventsSubject = new Subject<ServerEvent>();
  private readonly reconnectedSubject = new Subject<void>();
  private readonly listenerMap = new Map<ServerEventType, EventListener>();

  readonly connected = signal(false);
  readonly events$: Observable<ServerEvent> = this.eventsSubject.asObservable();
  readonly reconnected$: Observable<void> = this.reconnectedSubject.asObservable();

  private eventSource: EventSource | null = null;
  private reconnectTimerId: ReturnType<typeof setTimeout> | null = null;
  private mediaSessionSub: Subscription | null = null;
  private reconnectAttempt = 0;
  private hasConnectedBefore = false;
  private pendingReconnectOnVisible = false;
  private destroyed = false;

  private readonly onVisibilityChange = (): void => {
    if (this.destroyed || this.isDocumentHidden()) {
      return;
    }
    if (!this.isSessionAuthenticated() || this.eventSource || this.mediaSessionSub) {
      return;
    }
    if (this.pendingReconnectOnVisible || this.reconnectTimerId !== null) {
      this.pendingReconnectOnVisible = false;
      this.clearReconnectTimer();
      this.executeReconnect();
    }
  };

  constructor() {
    this.doc.addEventListener?.('visibilitychange', this.onVisibilityChange);

    effect(() => {
      const authenticated = this.authStore.isAuthenticated();
      if (this.destroyed) {
        return;
      }
      if (authenticated) {
        if (!this.eventSource && this.reconnectTimerId === null && !this.mediaSessionSub) {
          this.openConnection();
        }
      } else {
        this.closeConnection({ resetHistory: true });
      }
    });

    this.destroyRef.onDestroy(() => {
      this.destroyed = true;
      this.doc.removeEventListener?.('visibilitychange', this.onVisibilityChange);
      this.closeConnection({ resetHistory: true });
      this.eventsSubject.complete();
      this.reconnectedSubject.complete();
    });
  }

  on<K extends ServerEventType>(type: K): Observable<ServerEventPayloadMap[K]>;
  on<T>(type: ServerEventType): Observable<T>;
  on<T>(type: ServerEventType): Observable<T> {
    return this.events$.pipe(
      filter((event) => event.type === type),
      map((event) => event.data as unknown as T),
    );
  }

  private openConnection(): void {
    if (
      this.destroyed ||
      !this.isSessionAuthenticated() ||
      this.eventSource ||
      typeof EventSource === 'undefined'
    ) {
      return;
    }

    const source = new EventSource(`${this.apiBaseUrl}/api/v1/events`, {
      withCredentials: true,
    });
    this.eventSource = source;

    source.onopen = () => {
      if (this.eventSource !== source || this.destroyed) {
        return;
      }
      this.connected.set(true);
      this.reconnectAttempt = 0;
      if (this.hasConnectedBefore) {
        this.reconnectedSubject.next();
      }
      this.hasConnectedBefore = true;
    };

    source.onerror = () => {
      if (this.eventSource !== source || this.destroyed) {
        return;
      }
      this.connected.set(false);
      this.closeEventSource();
      if (this.isSessionAuthenticated()) {
        this.scheduleReconnect();
      }
    };

    for (const type of SERVER_EVENT_TYPES) {
      const listener: EventListener = (event) => {
        if (this.eventSource !== source || this.destroyed) {
          return;
        }
        this.handleMessage(type, event);
      };
      this.listenerMap.set(type, listener);
      source.addEventListener(type, listener);
    }
  }

  private handleMessage(type: ServerEventType, event: Event): void {
    const raw = (event as MessageEvent<unknown>).data;
    if (typeof raw !== 'string' || raw.length === 0) {
      return;
    }

    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      return;
    }

    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return;
    }

    this.eventsSubject.next({ type, data: parsed } as ServerEvent);
  }

  private scheduleReconnect(): void {
    this.clearReconnectTimer();
    if (
      this.destroyed ||
      !this.isSessionAuthenticated() ||
      this.eventSource ||
      this.mediaSessionSub
    ) {
      return;
    }

    if (this.isDocumentHidden()) {
      this.pendingReconnectOnVisible = true;
      return;
    }

    const delayMs =
      RECONNECT_DELAYS_MS[Math.min(this.reconnectAttempt, RECONNECT_DELAYS_MS.length - 1)];
    this.reconnectAttempt += 1;

    this.reconnectTimerId = setTimeout(() => {
      this.reconnectTimerId = null;
      this.executeReconnect();
    }, delayMs);
  }

  private executeReconnect(): void {
    if (
      this.destroyed ||
      !this.isSessionAuthenticated() ||
      this.eventSource ||
      this.mediaSessionSub
    ) {
      return;
    }

    if (this.isDocumentHidden()) {
      this.pendingReconnectOnVisible = true;
      return;
    }

    const accessToken = this.authStore.getAccessToken();
    if (!accessToken) {
      this.openConnection();
      return;
    }

    let settled = false;
    const sub = this.authClient.createMediaSession().subscribe({
      next: () => {
        settled = true;
        this.mediaSessionSub = null;
        if (!this.destroyed && this.isSessionAuthenticated()) {
          this.openConnection();
        }
      },
      error: () => {
        settled = true;
        this.mediaSessionSub = null;
        if (!this.destroyed && this.isSessionAuthenticated()) {
          this.scheduleReconnect();
        }
      },
    });
    if (!settled) {
      this.mediaSessionSub = sub;
    }
  }

  private closeConnection(options: { resetHistory: boolean }): void {
    this.clearReconnectTimer();
    this.mediaSessionSub?.unsubscribe();
    this.mediaSessionSub = null;
    this.pendingReconnectOnVisible = false;
    this.connected.set(false);
    this.closeEventSource();
    if (options.resetHistory) {
      this.reconnectAttempt = 0;
      this.hasConnectedBefore = false;
    }
  }

  private closeEventSource(): void {
    if (!this.eventSource) {
      return;
    }
    const source = this.eventSource;
    this.eventSource = null;
    source.onopen = null;
    source.onerror = null;
    for (const [type, listener] of this.listenerMap.entries()) {
      source.removeEventListener(type, listener);
    }
    this.listenerMap.clear();
    source.close();
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimerId !== null) {
      clearTimeout(this.reconnectTimerId);
      this.reconnectTimerId = null;
    }
  }

  private isSessionAuthenticated(): boolean {
    return this.authStore.isAuthenticated();
  }

  private isDocumentHidden(): boolean {
    return Boolean(this.doc.hidden) || this.doc.visibilityState === 'hidden';
  }
}
