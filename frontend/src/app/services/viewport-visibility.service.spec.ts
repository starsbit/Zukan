import { TestBed } from '@angular/core/testing';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ViewportVisibilityService } from './viewport-visibility.service';

class MockIntersectionObserver {
  static instances: MockIntersectionObserver[] = [];

  observe = vi.fn();
  unobserve = vi.fn();
  disconnect = vi.fn();

  constructor(
    readonly callback: IntersectionObserverCallback,
    readonly options?: IntersectionObserverInit,
  ) {
    MockIntersectionObserver.instances.push(this);
  }

  trigger(entries: Array<Partial<IntersectionObserverEntry>>): void {
    this.callback(entries as IntersectionObserverEntry[], this as unknown as IntersectionObserver);
  }
}

describe('ViewportVisibilityService', () => {
  afterEach(() => {
    MockIntersectionObserver.instances = [];
    vi.unstubAllGlobals();
    TestBed.resetTestingModule();
  });

  it('reuses a single IntersectionObserver per rootMargin and invokes the matching callback', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    const service = TestBed.inject(ViewportVisibilityService);

    const el1 = document.createElement('div');
    const el2 = document.createElement('div');
    const el3 = document.createElement('div');
    const cb1 = vi.fn();
    const cb2 = vi.fn();
    const cb3 = vi.fn();

    service.observe(el1, '800px 0px', cb1);
    service.observe(el2, '800px 0px', cb2);
    service.observe(el3, '200px 0px', cb3);

    expect(MockIntersectionObserver.instances).toHaveLength(2);
    expect(MockIntersectionObserver.instances[0]!.options).toEqual({ rootMargin: '800px 0px' });
    expect(MockIntersectionObserver.instances[1]!.options).toEqual({ rootMargin: '200px 0px' });

    MockIntersectionObserver.instances[0]!.trigger([
      { target: el1, isIntersecting: false },
      { target: el2, isIntersecting: true },
    ]);

    expect(cb1).not.toHaveBeenCalled();
    expect(cb2).toHaveBeenCalledTimes(1);
    expect(MockIntersectionObserver.instances[0]!.unobserve).toHaveBeenCalledWith(el2);

    MockIntersectionObserver.instances[0]!.trigger([{ target: el1, isIntersecting: true }]);
    expect(cb1).toHaveBeenCalledTimes(1);
    expect(MockIntersectionObserver.instances[0]!.disconnect).toHaveBeenCalledTimes(1);
  });

  it('stops observing when the returned cleanup function is called', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    const service = TestBed.inject(ViewportVisibilityService);

    const el = document.createElement('div');
    const cb = vi.fn();
    const stop = service.observe(el, '800px 0px', cb);

    stop();

    expect(MockIntersectionObserver.instances[0]!.unobserve).toHaveBeenCalledWith(el);
    expect(MockIntersectionObserver.instances[0]!.disconnect).toHaveBeenCalledTimes(1);
    MockIntersectionObserver.instances[0]!.trigger([{ target: el, isIntersecting: true }]);
    expect(cb).not.toHaveBeenCalled();
  });

  it('falls back immediately when IntersectionObserver is unavailable', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    const service = TestBed.inject(ViewportVisibilityService);

    const el = document.createElement('div');
    const cb = vi.fn();
    const stop = service.observe(el, '800px 0px', cb);

    expect(cb).toHaveBeenCalledTimes(1);
    expect(() => stop()).not.toThrow();
  });
});
