import { inject, Injectable } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { catchError, firstValueFrom, forkJoin, map, of } from 'rxjs';
import { AuthService } from './auth.service';
import { AuthStore } from './web/auth.store';
import { UserStore } from './user.store';

@Injectable({ providedIn: 'root' })
export class AuthSessionService {
  private readonly authStore = inject(AuthStore);
  private readonly userStore = inject(UserStore);
  private readonly authService = inject(AuthService);

  restore(): Promise<void> {
    if (!this.authStore.isAuthenticated()) {
      return Promise.resolve();
    }

    return firstValueFrom(
      forkJoin([
        this.userStore.load(),
        this.authService.ensureMediaSession().pipe(catchError(() => of(void 0))),
      ]).pipe(
        map(() => void 0),
        catchError((err: unknown) => {
          // Keep the stored session while the server is merely unreachable or restarting.
          if (!(err instanceof HttpErrorResponse) || (err.status > 0 && err.status < 500)) {
            this.authStore.clear();
          }
          this.userStore.clear();
          return of(void 0);
        }),
      ),
    );
  }
}
