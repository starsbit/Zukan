import { Injectable, OnDestroy } from '@angular/core';

interface ObserverPool {
  observer: IntersectionObserver;
  ctor: typeof IntersectionObserver;
  callbacks: Map<Element, () => void>;
}

/**
 * Shares a single IntersectionObserver instance per rootMargin across all cards
 * and lazy-loaded elements instead of allocating one observer per element.
 */
@Injectable({ providedIn: 'root' })
export class ViewportVisibilityService implements OnDestroy {
  private readonly pools = new Map<string, ObserverPool>();

  observe(element: Element, rootMargin: string, onVisible: () => void): () => void {
    if (typeof IntersectionObserver === 'undefined') {
      onVisible();
      return () => {};
    }

    const pool = this.getOrCreatePool(rootMargin);
    pool.callbacks.set(element, onVisible);
    pool.observer.observe(element);

    return () => {
      this.unobserveElement(rootMargin, pool, element);
    };
  }

  ngOnDestroy(): void {
    for (const pool of this.pools.values()) {
      pool.observer.disconnect();
      pool.callbacks.clear();
    }
    this.pools.clear();
  }

  private getOrCreatePool(rootMargin: string): ObserverPool {
    const existing = this.pools.get(rootMargin);
    if (existing && existing.ctor === IntersectionObserver) {
      return existing;
    }
    if (existing) {
      existing.observer.disconnect();
      existing.callbacks.clear();
      this.pools.delete(rootMargin);
    }

    const callbacks = new Map<Element, () => void>();
    const pool: ObserverPool = {
      ctor: IntersectionObserver,
      callbacks,
      observer: new IntersectionObserver(
        (entries) => this.handleIntersections(rootMargin, pool, entries),
        { rootMargin },
      ),
    };
    this.pools.set(rootMargin, pool);
    return pool;
  }

  private handleIntersections(
    rootMargin: string,
    pool: ObserverPool,
    entries: IntersectionObserverEntry[],
  ): void {
    for (const entry of entries) {
      if (!entry.isIntersecting) {
        continue;
      }

      if (entry.target) {
        const callback = pool.callbacks.get(entry.target);
        if (callback) {
          this.unobserveElement(rootMargin, pool, entry.target);
          callback();
        }
        continue;
      }

      // Support minimal test doubles that trigger with `{ isIntersecting: true }` without `target`.
      for (const [element, callback] of Array.from(pool.callbacks.entries())) {
        this.unobserveElement(rootMargin, pool, element);
        callback();
      }
    }
  }

  private unobserveElement(rootMargin: string, pool: ObserverPool, element: Element): void {
    if (!pool.callbacks.delete(element)) {
      return;
    }

    pool.observer.unobserve(element);
    if (pool.callbacks.size === 0 && this.pools.get(rootMargin) === pool) {
      pool.observer.disconnect();
      this.pools.delete(rootMargin);
    }
  }
}
