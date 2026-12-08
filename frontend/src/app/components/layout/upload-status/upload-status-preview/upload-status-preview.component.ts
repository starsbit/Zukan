import { ChangeDetectionStrategy, Component, computed, effect, inject, input, signal } from '@angular/core';
import { MatIconModule } from '@angular/material/icon';
import { LazyViewportDirective } from '../../../../directives/lazy-viewport.directive';
import { MediaService } from '../../../../services/media.service';

@Component({
  selector: 'zukan-upload-status-preview',
  standalone: true,
  imports: [LazyViewportDirective, MatIconModule],
  templateUrl: './upload-status-preview.component.html',
  styleUrl: './upload-status-preview.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class UploadStatusPreviewComponent {
  readonly mediaId = input<string | null>(null);
  readonly clientPreviewUrl = input<string | null>(null);

  private readonly mediaService = inject(MediaService);
  private readonly fallbackStage = signal<'thumbnail' | 'poster' | 'failed'>('thumbnail');

  readonly visible = signal(false);
  readonly failed = computed(() => this.fallbackStage() === 'failed');
  readonly previewUrl = computed(() => {
    const clientUrl = this.clientPreviewUrl();
    if (clientUrl) {
      return clientUrl;
    }

    const mediaId = this.mediaId();
    if (!this.visible() || !mediaId || this.fallbackStage() === 'failed') {
      return null;
    }

    return this.fallbackStage() === 'poster'
      ? this.mediaService.buildPosterUrl(mediaId)
      : this.mediaService.buildThumbnailUrl(mediaId);
  });
  readonly hasPreview = computed(() => !!this.previewUrl() && !this.failed());

  constructor() {
    effect(() => {
      this.mediaId();
      this.clientPreviewUrl();
      this.fallbackStage.set('thumbnail');
    });
  }

  onViewportVisible(): void {
    this.visible.set(true);
  }

  onImageError(): void {
    if (this.clientPreviewUrl()) {
      return;
    }
    if (this.fallbackStage() === 'thumbnail') {
      this.fallbackStage.set('poster');
      return;
    }
    this.fallbackStage.set('failed');
  }
}
