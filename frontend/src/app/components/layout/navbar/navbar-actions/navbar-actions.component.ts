import { ChangeDetectionStrategy, Component, inject } from '@angular/core';
import { DemoModeService } from '../../../../services/demo-mode.service';
import { MatButtonModule } from '@angular/material/button';
import { NavbarNotificationsComponent } from '../navbar-notifications/navbar-notifications.component';
import { NavbarProfileComponent } from '../navbar-profile/navbar-profile.component';
import { NavbarThemeToggleComponent } from '../navbar-theme-toggle/navbar-theme-toggle.component';
import { NavbarUploadComponent } from '../navbar-upload/navbar-upload.component';

@Component({
  selector: 'zukan-navbar-actions',
  imports: [
    MatButtonModule,
    NavbarNotificationsComponent,
    NavbarProfileComponent,
    NavbarThemeToggleComponent,
    NavbarUploadComponent,
  ],
  templateUrl: './navbar-actions.component.html',
  styleUrl: './navbar-actions.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class NavbarActionsComponent {
  readonly demo = inject(DemoModeService).enabled;
}
