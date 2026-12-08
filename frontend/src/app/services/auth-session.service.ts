import { inject, Injectable } from '@angular/core';
import { catchError, firstValueFrom, map, of, switchMap } from 'rxjs';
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
      this.userStore.load().pipe(
        switchMap(() =>
          this.authService.ensureMediaSession().pipe(catchError(() => of(void 0))),
        ),
        map(() => void 0),
        catchError(() => {
          this.authStore.clear();
          this.userStore.clear();
          return of(void 0);
        }),
      ),
    );
  }
}
