import { HttpErrorResponse, HttpInterceptorFn, HttpRequest, HttpHandlerFn, HttpEvent } from '@angular/common/http';
import { inject } from '@angular/core';
import { Router } from '@angular/router';
import { EMPTY, firstValueFrom, from, Observable, of, tap, throwError } from 'rxjs';
import { catchError, filter, finalize, switchMap, take } from 'rxjs/operators';
import { AuthStore, RefreshResult } from '../services/web/auth.store';
import { AuthClientService } from '../services/web/auth-client.service';
import { TokenResponse } from '../models/auth';

const AUTH_PATH = '/api/v1/auth/';
const MEDIA_SESSION_PATH = '/api/v1/auth/media-session';

function isAuthEndpoint(url: string): boolean {
  return url.includes(AUTH_PATH) && !url.includes(MEDIA_SESSION_PATH);
}

function withBearer<T>(req: HttpRequest<T>, token: string): HttpRequest<T> {
  return req.clone({ setHeaders: { Authorization: `Bearer ${token}` } });
}

/** Seconds of clock skew tolerated before an access token counts as expired. */
const EXPIRY_SKEW_SECONDS = 30;

/**
 * True when the token is a JWT whose `exp` claim has passed (minus a small skew).
 * Non-JWT or undecodable tokens are treated as valid and left to the server.
 */
export function isAccessTokenExpired(token: string, nowMs: number = Date.now()): boolean {
  const payload = token.split('.')[1];
  if (!payload) return false;
  try {
    const b64 = payload.replace(/-/g, '+').replace(/_/g, '/');
    const claims = JSON.parse(atob(b64.padEnd(b64.length + (4 - b64.length % 4) % 4, '=')));
    return typeof claims.exp === 'number' && claims.exp - EXPIRY_SKEW_SECONDS <= nowMs / 1000;
  } catch {
    return false;
  }
}

function redirectToLogin(router: Router): void {
  const returnUrl = window.location.pathname + window.location.search;
  if (window.location.pathname !== '/login') {
    router.navigate(['/login'], { queryParams: { returnUrl } });
  }
}

const REFRESH_LOCK = 'zukan-token-refresh';

/**
 * Rotate the refresh token, or adopt the tokens another tab has just stored.
 * Refresh tokens are single use: without the cross-tab lock two tabs waking up
 * together would both spend the same one, and the loser would sign everyone out.
 */
function refreshTokens(
  authStore: AuthStore,
  authClient: AuthClientService,
  staleToken: string | null,
): Observable<TokenResponse> {
  const adoptOrRefresh = (): Observable<TokenResponse> => {
    authStore.syncFromStorage();
    const access = authStore.getAccessToken();
    const refresh = authStore.getRefreshToken();
    if (!refresh) {
      return throwError(() => new HttpErrorResponse({ status: 401, statusText: 'Signed out' }));
    }
    if (access && access !== staleToken && !isAccessTokenExpired(access)) {
      return of({ access_token: access, refresh_token: refresh, token_type: 'bearer' });
    }
    return authClient
      .refresh({ refresh_token: refresh })
      .pipe(tap((tokens) => authStore.setTokens(tokens, authStore.isPersisted())));
  };

  const locks = typeof navigator === 'undefined' ? undefined : navigator.locks;
  if (!locks || !authStore.isPersisted()) {
    return adoptOrRefresh();
  }
  return from(
    locks.request(REFRESH_LOCK, () => firstValueFrom(adoptOrRefresh())) as Promise<unknown> as Promise<TokenResponse>,
  );
}

/** An unreachable or restarting server says nothing about the session itself. */
function isTransientError(err: unknown): boolean {
  return err instanceof HttpErrorResponse && (err.status === 0 || err.status === 429 || err.status >= 500);
}

function handleTokenRefresh(
  req: HttpRequest<unknown>,
  next: HttpHandlerFn,
  authStore: AuthStore,
  authClient: AuthClientService,
  router: Router,
  staleToken: string | null,
): Observable<HttpEvent<unknown>> {
  if (authStore.isRefreshing) {
    return authStore.refreshResult$.pipe(
      filter((result): result is RefreshResult => result !== null),
      take(1),
      switchMap(result => {
        if ('error' in result) {
          return throwError(() => result.error);
        }
        return next(withBearer(req, result.token));
      }),
    );
  }

  const refreshToken = authStore.getRefreshToken();
  if (!refreshToken) {
    authStore.clear();
    redirectToLogin(router);
    return EMPTY;
  }

  authStore.isRefreshing = true;
  authStore.refreshResult$.next(null);

  return refreshTokens(authStore, authClient, staleToken).pipe(
    catchError(err => {
      authStore.isRefreshing = false;
      if (!isTransientError(err)) {
        authStore.clear();
        redirectToLogin(router);
      }
      authStore.refreshResult$.next({ error: err });
      return throwError(() => err);
    }),
    switchMap(tokens => {
      authStore.isRefreshing = false;
      authStore.refreshResult$.next({ token: tokens.access_token });
      return next(withBearer(req, tokens.access_token));
    }),
    finalize(() => {
      if (authStore.isRefreshing) {
        authStore.isRefreshing = false;
        authStore.refreshResult$.next({ error: new Error('Token refresh cancelled') });
      }
    }),
  );
}

export const authInterceptor: HttpInterceptorFn = (req, next) => {
  if (isAuthEndpoint(req.url)) {
    return next(req);
  }

  const authStore = inject(AuthStore);
  const authClient = inject(AuthClientService);
  const router = inject(Router);

  const token = authStore.getAccessToken();

  // Refresh up front when the access token has already expired (e.g. after the
  // device slept), instead of firing every request with a dead token and
  // collecting a burst of 401s before the first refresh.
  if (token && authStore.getRefreshToken() && isAccessTokenExpired(token)) {
    return handleTokenRefresh(req, next, authStore, authClient, router, token);
  }

  const outgoing = token ? withBearer(req, token) : req;

  return next(outgoing).pipe(
    catchError(err => {
      if (err instanceof HttpErrorResponse && err.status === 401) {
        return handleTokenRefresh(req, next, authStore, authClient, router, token);
      }
      return throwError(() => err);
    }),
  );
};
