import { inject, InjectionToken } from '@angular/core';
import { map, Observable, of, timer } from 'rxjs';

/** How long after page start background requests wait, so the first images go first. */
export const STARTUP_QUIET_MS = new InjectionToken<number>('STARTUP_QUIET_MS', {
  providedIn: 'root',
  factory: () => 2500,
});

/** Emits once the startup phase is over; immediately when the app has been open longer. */
export function injectAfterStartup(): () => Observable<void> {
  const quietMs = inject(STARTUP_QUIET_MS);
  return () => {
    const remaining = quietMs - performance.now();
    return remaining > 0 ? timer(remaining).pipe(map(() => void 0)) : of(void 0);
  };
}
