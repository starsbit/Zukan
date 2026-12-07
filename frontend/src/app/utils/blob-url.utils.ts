/**
 * Wraps a Blob in an object URL and calls the consumer with it.
 * The URL is always revoked after the consumer returns, even on error.
 */
export function withObjectUrl<T>(blob: Blob, fn: (url: string) => T): T {
  const url = URL.createObjectURL(blob);
  try {
    return fn(url);
  } finally {
    URL.revokeObjectURL(url);
  }
}

/**
 * Cache mapping arbitrary keys to object URLs.
 * Revokes old URLs on replacement and on clear/delete to prevent memory leaks.
 */
export class BlobUrlCache {
  private readonly cache = new Map<string, string>();
  private readonly activeRefs = new Map<string, number>();
  private readonly pendingRevoke = new Set<string>();

  constructor(private readonly maxEntries = 300) {}

  get(key: string): string | undefined {
    const url = this.cache.get(key);
    if (url !== undefined) {
      this.cache.delete(key);
      this.cache.set(key, url);
    }
    return url;
  }

  has(key: string): boolean {
    return this.cache.has(key);
  }

  set(key: string, blob: Blob): string {
    const existing = this.cache.get(key);
    if (existing) {
      this.cache.delete(key);
      this.disposeUrl(existing);
    }
    const url = URL.createObjectURL(blob);
    this.cache.set(key, url);
    this.evictOverflow();
    return url;
  }

  delete(key: string): void {
    const url = this.cache.get(key);
    this.cache.delete(key);
    if (url) {
      this.disposeUrl(url);
    }
  }

  retain(url: string): void {
    if (!url) {
      return;
    }
    this.activeRefs.set(url, (this.activeRefs.get(url) ?? 0) + 1);
  }

  release(url: string): void {
    const count = this.activeRefs.get(url) ?? 0;
    if (count <= 0) {
      return;
    }
    if (count === 1) {
      this.activeRefs.delete(url);
      if (this.pendingRevoke.delete(url)) {
        URL.revokeObjectURL(url);
      }
      return;
    }
    this.activeRefs.set(url, count - 1);
  }

  clear(): void {
    this.cache.forEach(url => this.disposeUrl(url));
    this.cache.clear();
  }

  private disposeUrl(url: string): void {
    if ((this.activeRefs.get(url) ?? 0) > 0) {
      this.pendingRevoke.add(url);
      return;
    }
    URL.revokeObjectURL(url);
  }

  private evictOverflow(): void {
    while (this.cache.size > this.maxEntries) {
      const oldest = this.cache.entries().next().value as [string, string] | undefined;
      if (!oldest) {
        return;
      }
      const [key, url] = oldest;
      this.cache.delete(key);
      this.disposeUrl(url);
    }
  }
}
