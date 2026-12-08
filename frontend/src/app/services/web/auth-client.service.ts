import { inject, Injectable } from '@angular/core';
import { HttpClient, HttpHeaders } from '@angular/common/http';
import { HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { API_BASE_URL } from './api.config';
import { TokenResponse, UserLogin } from '../../models/auth';
import { RefreshTokenRequest } from '../../models/auth';

export interface AuthConfiguration {
  mode: 'local' | 'oidc';
  setup_required: boolean;
  demo?: boolean;
}

@Injectable({ providedIn: 'root' })
export class AuthClientService {
  private readonly http = inject(HttpClient);
  private readonly base = inject(API_BASE_URL);

  configuration(): Observable<AuthConfiguration> {
    return this.http.get<AuthConfiguration>(`${this.base}/api/v1/auth/config`);
  }
  demo(): Observable<TokenResponse> {
    return this.http.post<TokenResponse>(`${this.base}/api/v1/auth/demo`, {}, { withCredentials: true });
  }
  setup(username: string, password: string, setup_token: string): Observable<TokenResponse> {
    return this.http.post<TokenResponse>(
      `${this.base}/api/v1/auth/setup`,
      { username, password, setup_token },
      { withCredentials: true },
    );
  }
  startSso(returnUrl: string, replaceHistory = false): void {
    const url = `${this.base}/api/v1/auth/oidc/start?return_url=${encodeURIComponent(returnUrl)}`;
    if (replaceHistory) {
      window.location.replace(url);
    } else {
      window.location.assign(url);
    }
  }
  exchange(code: string): Observable<TokenResponse> {
    return this.http.post<TokenResponse>(
      `${this.base}/api/v1/auth/oidc/exchange`,
      { code },
      { withCredentials: true },
    );
  }

  login(body: UserLogin): Observable<TokenResponse> {
    const form = new HttpParams()
      .set('username', body.username)
      .set('password', body.password)
      .set('remember_me', String(body.remember_me ?? false));
    return this.http.post<TokenResponse>(`${this.base}/api/v1/auth/login`, form.toString(), {
      headers: new HttpHeaders({ 'Content-Type': 'application/x-www-form-urlencoded' }),
      withCredentials: true,
    });
  }

  refresh(body: RefreshTokenRequest): Observable<TokenResponse> {
    return this.http.post<TokenResponse>(`${this.base}/api/v1/auth/refresh`, body, {
      withCredentials: true,
    });
  }

  logout(body: RefreshTokenRequest): Observable<void> {
    return this.http.post<void>(`${this.base}/api/v1/auth/logout`, body, {
      withCredentials: true,
    });
  }

  createMediaSession(): Observable<{ expires_in: number }> {
    return this.http.post<{ expires_in: number }>(
      `${this.base}/api/v1/auth/media-session`,
      {},
      { withCredentials: true },
    );
  }
}
