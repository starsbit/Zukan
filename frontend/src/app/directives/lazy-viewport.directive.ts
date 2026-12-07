import { AfterViewInit, Directive, ElementRef, OnDestroy, inject, input, output } from '@angular/core';
import { ViewportVisibilityService } from '../services/viewport-visibility.service';

@Directive({
  selector: '[zukanLazyViewport]',
  standalone: true,
})
export class LazyViewportDirective implements AfterViewInit, OnDestroy {
  readonly rootMargin = input('800px 0px', { alias: 'zukanLazyViewportRootMargin' });
  readonly visible = output<void>({ alias: 'zukanLazyViewportVisible' });

  private readonly element = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly viewportVisibility = inject(ViewportVisibilityService);
  private stopObserving?: () => void;
  private emitted = false;

  ngAfterViewInit(): void {
    this.stopObserving = this.viewportVisibility.observe(
      this.element.nativeElement,
      this.rootMargin(),
      () => this.emitVisible(),
    );
  }

  ngOnDestroy(): void {
    this.stopObserving?.();
    this.stopObserving = undefined;
  }

  private emitVisible(): void {
    if (this.emitted) {
      return;
    }

    this.emitted = true;
    this.stopObserving?.();
    this.stopObserving = undefined;
    this.visible.emit();
  }
}
