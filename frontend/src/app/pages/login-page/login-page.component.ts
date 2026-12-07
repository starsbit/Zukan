import { ChangeDetectionStrategy, Component, inject, OnInit, signal, viewChild } from '@angular/core';
import { ActivatedRoute, Router } from '@angular/router';
import { MatCardModule } from '@angular/material/card';
import { MatButtonModule } from '@angular/material/button';
import {
  LoginFormComponent,
  LoginFormValue,
} from '../../components/auth/login-form/login-form.component';
import {
  SetupWizardComponent,
  SetupFormValue,
} from '../../components/auth/setup-wizard/setup-wizard.component';
import { AuthService } from '../../services/auth.service';
import { DemoModeService } from '../../services/demo-mode.service';
import { extractApiError } from '../../utils/api-error.utils';

@Component({
  selector: 'zukan-login-page',
  imports: [MatCardModule, MatButtonModule, LoginFormComponent, SetupWizardComponent],
  template: `<main class="login-page">
    <mat-card
      ><mat-card-header><mat-card-title>Zukan</mat-card-title></mat-card-header>
      <mat-card-content>
        @if (error()) {
          <p role="alert">{{ error() }}</p>
        }
        @if (demo()) {
          <p role="status">Opening demo…</p>
        } @else if (ready()) {
          @if (setupRequired()) {
            <zukan-setup-wizard [loading]="loading()" (submitted)="onSetup($event)" />
          } @else if (mode() === 'oidc') {
            @if (loading()) {
              <p role="status">Signing in…</p>
            } @else {
              <button mat-flat-button (click)="sso()">Sign in with SSO</button>
            }
          } @else {
            <zukan-login-form [loading]="loading()" (submitted)="onLogin($event)" />
          }
        }</mat-card-content
    ></mat-card>
  </main>`,
  styleUrl: './login-page.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class LoginPageComponent implements OnInit {
  private readonly auth = inject(AuthService);
  private readonly demoMode = inject(DemoModeService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  private readonly loginForm = viewChild(LoginFormComponent);
  private readonly setupWizard = viewChild(SetupWizardComponent);
  readonly ready = signal(false);
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);
  readonly mode = signal('local');
  readonly setupRequired = signal(false);
  readonly demo = signal(false);

  private returnUrl(): string {
    const value = this.route.snapshot.queryParamMap.get('returnUrl') ?? '/';
    return value.startsWith('/') && !value.startsWith('//') && !/[\\\x00-\x1f]/.test(value)
      ? value
      : '/';
  }
  ngOnInit(): void {
    const code = this.route.snapshot.queryParamMap.get('code');
    const ssoFailed = this.route.snapshot.queryParamMap.get('sso') === 'failed';
    this.auth.configuration().subscribe({
      next: (config) => {
        this.demoMode.set(!!config.demo);
        if (config.demo) {
          this.enterDemo();
          return;
        }
        this.mode.set(config.mode);
        this.setupRequired.set(config.setup_required);
        this.ready.set(true);
        if (config.mode !== 'oidc') return;
        if (code) {
          const destination = this.returnUrl();
          window.history.replaceState(null, '', '/login');
          this.loading.set(true);
          this.auth.exchange(code).subscribe({
            next: () => this.router.navigateByUrl(destination, { replaceUrl: true }),
            error: (e) => this.failed(e),
          });
        } else if (ssoFailed) {
          this.error.set('Single sign-on failed. Please try again.');
        } else if (!this.auth.isSignedOut()) {
          this.loading.set(true);
          this.auth.startSso(this.returnUrl(), true);
        }
      },
      error: (e) => this.failed(e),
    });
  }
  private enterDemo(): void {
    this.demo.set(true);
    this.auth.demo().subscribe({
      next: () => this.router.navigateByUrl(this.returnUrl(), { replaceUrl: true }),
      error: (e) => {
        this.demo.set(false);
        this.ready.set(true);
        this.failed(e);
      },
    });
  }
  sso(): void {
    this.auth.startSso(this.returnUrl());
  }
  onLogin(value: LoginFormValue): void {
    this.loading.set(true);
    this.auth.login(value.username, value.password, value.rememberMe).subscribe({
      next: () => this.router.navigateByUrl(this.returnUrl()),
      error: (e) => this.failed(e),
    });
  }
  onSetup(value: SetupFormValue): void {
    this.loading.set(true);
    this.auth.setup(value.username, value.password, value.setupToken).subscribe({
      next: () => this.router.navigateByUrl('/'),
      error: (e) => this.failed(e),
    });
  }
  private failed(error: unknown): void {
    this.loading.set(false);
    const message = extractApiError(error);
    this.error.set(message);
    this.loginForm()?.setError(message);
    this.setupWizard()?.setError(message);
  }
}
