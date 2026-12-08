import { DemoNoticeService } from './services/demo-notice.service';
import { ServerEventsService } from './services/server-events.service';
import { StorageSetupService } from './services/storage-setup.service';
import { TestBed } from '@angular/core/testing';
import { App } from './app';
import { ThemeService } from './services/theme.service';

describe('App', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        { provide: StorageSetupService, useValue: {} },
        { provide: DemoNoticeService, useValue: {} },
        { provide: ServerEventsService, useValue: {} },
        { provide: ThemeService, useValue: { preference: () => 'system', cycle: () => {} } },
      ],
    }).compileComponents();
  });

  it('should create the app', () => {
    const fixture = TestBed.createComponent(App);
    const app = fixture.componentInstance;
    expect(app).toBeTruthy();
  });

  it('renders a router-outlet', () => {
    const fixture = TestBed.createComponent(App);
    const compiled = fixture.nativeElement as HTMLElement;
    expect(compiled.querySelector('router-outlet')).not.toBeNull();
  });
});
