import { ChangeDetectionStrategy, Component, inject } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { MAT_DIALOG_DATA, MatDialogModule, MatDialogRef } from '@angular/material/dialog';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatSlideToggleModule } from '@angular/material/slide-toggle';

export interface AlbumFormDialogData {
  title: string;
  confirmLabel: string;
  initialName?: string;
  initialDescription?: string | null;
  initialIsNsfw?: boolean;
}

export interface AlbumFormDialogValue {
  name: string;
  description: string | null;
  is_nsfw: boolean;
}

@Component({
  selector: 'zukan-album-form-dialog',
  imports: [
    ReactiveFormsModule,
    MatButtonModule,
    MatDialogModule,
    MatFormFieldModule,
    MatInputModule,
    MatSlideToggleModule,
  ],
  templateUrl: './album-form-dialog.component.html',
  styleUrl: './album-form-dialog.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AlbumFormDialogComponent {
  private readonly dialogRef = inject(MatDialogRef<AlbumFormDialogComponent, AlbumFormDialogValue>);
  protected readonly data = inject<AlbumFormDialogData>(MAT_DIALOG_DATA);
  private readonly fb = inject(FormBuilder);

  readonly form = this.fb.nonNullable.group({
    name: [this.data.initialName ?? '', [Validators.required, Validators.maxLength(255)]],
    description: [this.data.initialDescription ?? '', [Validators.maxLength(1000)]],
    is_nsfw: [this.data.initialIsNsfw ?? false],
  });

  save(): void {
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      return;
    }

    const { name, description, is_nsfw } = this.form.getRawValue();
    this.dialogRef.close({
      name: name.trim(),
      description: description.trim() || null,
      is_nsfw,
    });
  }
}
