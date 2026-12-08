import { DOCUMENT } from '@angular/common';
import { DestroyRef, inject, Injectable } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { Router } from '@angular/router';
import { Observable, of } from 'rxjs';
import { finalize, map, share, switchMap, tap } from 'rxjs/operators';
import { AuthClientService } from './web/auth-client.service';
import { UsersClientService } from './web/users-client.service';
import { AuthStore } from './web/auth.store';
import { UserStore } from './user.store';
import { UploadTrackerService } from './upload-tracker.service';
import { TokenResponse } from '../models/auth';

const DEFAULT_MEDIA_SESSION_TTL_SECONDS = 900;
const MIN_MEDIA_SESSION_RENEWAL_MS = 30_000;

@Injectable({ providedIn: 'root' })
export class AuthService {
  private readonly client = inject(AuthClientService);
  private readonly users = inject(UsersClientService);
  private readonly tokens = inject(AuthStore);
  private readonly owner = inject(UserStore);
  private readonly uploads = inject(UploadTrackerService);
  private readonly router = inject(Router);
  private readonly doc = inject(DOCUMENT);
  private readonly destroyRef = inject(DestroyRef);

  private mediaSessionExpiresAt = 0;
  private mediaSessionTtlMs = DEFAULT_MEDIA_SESSION_TTL_SECONDS * 1000;
  private mediaSessionTimerId: ReturnType<typeof setTimeout> | null = null;
  private inFlightMediaSession$: Observable<void> | null = null;

  private readonly onVisibilityChange = (): void => {
    if (
      this.doc.visibilityState === 'visible' &&
      this.isSessionAuthenticated() &&
      this.isMediaSessionNearExpiry()
    ) {
      this.ensureMediaSession(true).subscribe({ error: () => {} });
    }
  };

  constructor() {
    this.tokens.refreshResult$
      ?.pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((result) => {
        if (result !== null && 'token' in result) {
          this.recordMediaSession(this.mediaSessionTtlMs / 1000);
        }
      });

    this.doc.addEventListener('visibilitychange', this.onVisibilityChange);
    this.destroyRef.onDestroy(() => {
      this.doc.removeEventListener('visibilitychange', this.onVisibilityChange);
      this.clearMediaSessionTimer();
    });
  }

  configuration() {
    return this.client.configuration();
  }
  startSso(returnUrl: string, replaceHistory = false) {
    this.client.startSso(returnUrl, replaceHistory);
  }
  isSignedOut() {
    return this.tokens.isSignedOut();
  }

  ensureMediaSession(force = false): Observable<void> {
    if (!this.isSessionAuthenticated()) {
      return of(void 0);
    }
    if (!force && !this.isMediaSessionNearExpiry()) {
      return of(void 0);
    }
    if (this.inFlightMediaSession$) {
      return this.inFlightMediaSession$;
    }

    const request$ = this.client.createMediaSession().pipe(
      tap(({ expires_in }) => this.recordMediaSession(expires_in)),
      map(() => void 0),
      finalize(() => {
        if (this.inFlightMediaSession$ === request$) {
          this.inFlightMediaSession$ = null;
        }
      }),
      share(),
    );
    this.inFlightMediaSession$ = request$;
    return request$;
  }

  private establish(result: Observable<TokenResponse>, remember: boolean): Observable<void> {
    return result.pipe(
      tap((tokens) => {
        this.tokens.setTokens(tokens, remember);
        this.tokens.setSignedOut(false);
        this.recordMediaSession(DEFAULT_MEDIA_SESSION_TTL_SECONDS);
      }),
      switchMap(() => this.users.getMe()),
      tap((owner) => {
        this.uploads.reset();
        this.owner.set(owner);
      }),
      map(() => void 0),
    );
  }
  login(username: string, password: string, remember: boolean) {
    return this.establish(
      this.client.login({ username, password, remember_me: remember }),
      remember,
    );
  }
  setup(username: string, password: string, setupToken: string) {
    return this.establish(this.client.setup(username, password, setupToken), false);
  }
  demo() {
    return this.establish(this.client.demo(), false);
  }
  exchange(code: string) {
    return this.establish(this.client.exchange(code), false);
  }
  logout(): Observable<void> {
    this.clearMediaSessionState();
    const refresh = this.tokens.getRefreshToken();
    return (refresh ? this.client.logout({ refresh_token: refresh }) : of(void 0)).pipe(
      finalize(() => {
        this.clearMediaSessionState();
        this.uploads.reset();
        this.tokens.clear();
        this.tokens.setSignedOut(true);
        this.owner.clear();
        this.router.navigate(['/login']);
      }),
    );
  }

  private isSessionAuthenticated(): boolean {
    if (typeof this.tokens.isAuthenticated === 'function') {
      return this.tokens.isAuthenticated();
    }
    return Boolean(this.tokens.getAccessToken?.());
  }

  private isMediaSessionNearExpiry(): boolean {
    if (this.mediaSessionExpiresAt <= 0) {
      return true;
    }
    const leadMs = Math.floor(this.mediaSessionTtlMs * 0.3);
    return Date.now() >= this.mediaSessionExpiresAt - leadMs;
  }

  private recordMediaSession(expiresInSeconds: number): void {
    const ttlSeconds = Number.isFinite(expiresInSeconds) && expiresInSeconds > 0
      ? expiresInSeconds
      : DEFAULT_MEDIA_SESSION_TTL_SECONDS;
    this.mediaSessionTtlMs = ttlSeconds * 1000;
    this.mediaSessionExpiresAt = Date.now() + this.mediaSessionTtlMs;
    this.scheduleMediaSessionTimer();
  }

  private scheduleMediaSessionTimer(): void {
    this.clearMediaSessionTimer();
    if (!this.isSessionAuthenticated()) {
      return;
    }
    const delayMs = Math.max(
      MIN_MEDIA_SESSION_RENEWAL_MS,
      Math.floor(this.mediaSessionTtlMs * 0.7),
    );
    this.mediaSessionTimerId = setTimeout(() => {
      this.mediaSessionTimerId = null;
      if (this.isSessionAuthenticated()) {
        this.ensureMediaSession(true).subscribe({ error: () => {} });
      }
    }, delayMs);
  }

  private clearMediaSessionTimer(): void {
    if (this.mediaSessionTimerId !== null) {
      clearTimeout(this.mediaSessionTimerId);
      this.mediaSessionTimerId = null;
    }
  }

  private clearMediaSessionState(): void {
    this.clearMediaSessionTimer();
    this.mediaSessionExpiresAt = 0;
    this.inFlightMediaSession$ = null;
  }
}
