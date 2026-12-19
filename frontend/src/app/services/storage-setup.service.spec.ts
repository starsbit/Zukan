import { TestBed } from '@angular/core/testing';
import { signal } from '@angular/core';
import { MatDialog } from '@angular/material/dialog';
import { NavigationEnd, Router } from '@angular/router';
import { of, Subject } from 'rxjs';
import { describe, it, expect, vi } from 'vitest';
import { StorageSetupService } from './storage-setup.service';
import { UserStore } from './user.store';
import { StorageClientService } from './web/storage-client.service';
import { STARTUP_QUIET_MS } from './startup-delay';

const admin = { id: 'admin-id' };
describe('StorageSetupService', () => {
  function setup(
    responses: Array<{ root: string; folder_configured: boolean; migration: { state: string } | null }>,
    user: typeof admin | null = admin,
    url = '/gallery',
  ) {
    const currentUser = signal(user);
    const events = new Subject<NavigationEnd>();
    const closed = new Subject<string>();
    const close = vi.fn();
    const open = vi.fn(() => ({ afterClosed: () => closed, close }));
    const navigate = vi.fn();
    let index = 0;
    const getStatus = vi.fn(() => of(responses[Math.min(index++, responses.length - 1)]!));
    TestBed.configureTestingModule({
      providers: [
        { provide: STARTUP_QUIET_MS, useValue: 0 },
        { provide: UserStore, useValue: { currentUser } },
        { provide: StorageClientService, useValue: { getStatus } },
        { provide: MatDialog, useValue: { open } },
        { provide: Router, useValue: { url, events, navigate } },
      ],
    });
    TestBed.inject(StorageSetupService);
    TestBed.tick();
    return { getStatus, currentUser, events, closed, open, close, navigate };
  }

  it('prompts an admin once and links directly to storage settings', () => {
    const s = setup([{ root: '/library', folder_configured: false, migration: null }]);
    expect(s.getStatus).toHaveBeenCalledTimes(1);
    expect(s.open).toHaveBeenCalledOnce();
    s.closed.next('settings');
    expect(s.navigate).toHaveBeenCalledWith(['/admin'], { fragment: 'storage' });
    s.events.next(new NavigationEnd(1, '/gallery', '/gallery'));
    TestBed.tick();
    expect(s.getStatus).toHaveBeenCalledTimes(1);
  });

  it('does not prompt once a folder has been confirmed', () => {
    const s = setup([{ root: '/library', folder_configured: true, migration: null }]);
    expect(s.getStatus).toHaveBeenCalledTimes(1);
    expect(s.open).not.toHaveBeenCalled();
  });

  it('defers during migration and checks again after a fresh login', () => {
    const s = setup([
      { root: '/library', folder_configured: false, migration: { state: 'copying' } },
      { root: '/library', folder_configured: false, migration: null },
    ]);
    expect(s.getStatus).toHaveBeenCalledTimes(1);
    expect(s.open).not.toHaveBeenCalled();
    s.currentUser.set(null);
    TestBed.tick();
    s.currentUser.set(admin);
    TestBed.tick();
    expect(s.getStatus).toHaveBeenCalledTimes(2);
    expect(s.open).toHaveBeenCalledOnce();
  });
});
