import { HttpErrorResponse, HttpInterceptorFn, HttpRequest, HttpHandlerFn, HttpEvent } from '@angular/common/http';
import { inject } from '@angular/core';
import { Router } from '@angular/router';
import { Observable, throwError, EMPTY } from 'rxjs';
import { catchError, filter, switchMap, take } from 'rxjs/operators';
import { AuthStore } from '../services/web/auth.store';
import { AuthClientService } from '../services/web/auth-client.service';

const AUTH_PATH = '/api/v1/auth/';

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

function handleTokenRefresh(
  req: HttpRequest<unknown>,
  next: HttpHandlerFn,
  authStore: AuthStore,
  authClient: AuthClientService,
  router: Router,
): Observable<HttpEvent<unknown>> {
  if (authStore.isRefreshing) {
    return authStore.refreshResult$.pipe(
      filter((token): token is string => token !== null),
      take(1),
      switchMap(token => next(withBearer(req, token))),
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

  return authClient.refresh({ refresh_token: refreshToken }).pipe(
    switchMap(tokens => {
      authStore.isRefreshing = false;
      authStore.setTokens(tokens, authStore.isPersisted());
      authStore.refreshResult$.next(tokens.access_token);
      return next(withBearer(req, tokens.access_token));
    }),
    catchError(err => {
      authStore.isRefreshing = false;
      authStore.clear();
      redirectToLogin(router);
      return throwError(() => err);
    }),
  );
}

export const authInterceptor: HttpInterceptorFn = (req, next) => {
  if (req.url.includes(AUTH_PATH)) {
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
    return handleTokenRefresh(req, next, authStore, authClient, router);
  }

  const outgoing = token ? withBearer(req, token) : req;

  return next(outgoing).pipe(
    catchError(err => {
      if (err instanceof HttpErrorResponse && err.status === 401) {
        return handleTokenRefresh(req, next, authStore, authClient, router);
      }
      return throwError(() => err);
    }),
  );
};
