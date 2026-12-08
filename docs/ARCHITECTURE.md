# Zukan Architecture

Zukan is a single-owner, self-hosted media server for illustrations, fanart, and video clips. Because Zukan serves a single library with one owner, backend and frontend API contracts are owned together and can evolve cleanly in lockstep.

## Operational Invariants

All architectural changes must preserve these deployment and data invariants:

- **PostgreSQL 16 + `pgvector`**: Production and self-hosted templates run `pgvector/pgvector:pg16`, with schema evolution managed strictly through Alembic (`backend/alembic.ini`, `backend/migrations/`).
- **NAS-backed media storage**: Original media and `.zukan/` generated assets live on a local volume or OS-mounted NFS/SMB share (`/library` in Docker or `LIBRARY_ROOT`), guarded by `.zukan-library-id` identity checks, atomic staged publication, local scratch space (`PROCESSING_TEMP_DIR`), and a PostgreSQL advisory lock ensuring single-API-worker ownership of the library.
- **Deployment & Demo Refresh**: `restart.sh` pulls fast-forward commits, rebuilds/restarts `api` and `frontend`, and triggers `scripts/demo-refresh.sh` when a sibling demo checkout is configured (`pg_dump`/`pg_restore` from the operational DB followed by `python -m backend.app.demo_sanitize`).

---

## Current Architecture (Post-Phase 2)

### Database & Schema (`backend/migrations/`)

- **Alembic `0027_media_previews_and_cleanup`**: Adds nullable `media.preview_path`, `preview_width`, `preview_height`, and `dominant_color` (`String(7)`) columns, and drops the legacy `app_announcements` table, `users.last_seen_announcement_id` column, and `announcement_severity_enum` type.

### Backend (`backend/app/`)

The FastAPI backend is structured into thin HTTP routers, domain services, async SQLAlchemy repositories, dedicated worker loops, and bounded storage I/O helpers:

- **Routers (`backend/app/routers/`)**: Validate requests, enforce single-owner auth dependencies (`deps.py`), and delegate to services. Media endpoints are split between `media.py` (browsing, search, timeline, similarity, metadata mutations) and `media_assets.py` (authenticated thumbnail, preview, poster, and file delivery with `ETag` and `Cache-Control` headers); storage administration lives in `storage.py`.
- **Services (`backend/app/services/`)**: Orchestrate workflows and domain rules (`media/query.py`, `media/upload.py`, `media/lifecycle.py`, `media/processing.py`, `processing.py`, `relations.py`, `tags.py`, `notifications.py`, `library_storage.py`, `library_classification.py`, `library_matching.py`, `hybrid_similarity.py`).
- **Repositories (`backend/app/repositories/`)**: Encapsulate async SQLAlchemy queries (`media.py`, `media_filters.py`, `processing.py`, `relations.py`, `tags.py`, `albums.py`, `embeddings.py`, `notifications.py`).
- **Aspect-Preserving WebP Previews, WebP Posters & Dominant Color (`backend/app/utils/thumbnails.py`, `backend/app/routers/media_assets.py`, `backend/app/workers/media_workers.py`)**: Generates aspect-preserving WebP previews (max 960px long edge, no upscaling, EXIF-transposed, alpha-preserving WebP `q=82` under `.zukan/previews/`), Pillow `#rrggbb` `dominant_color` placeholders, and WebP posters for new GIF/video uploads (retaining `.png`/`.webp` MIME compatibility for legacy posters). `GET /api/v1/media/{id}/preview` serves immutable caching (`max-age=31536000, immutable`) when versioned with `?v=` and falls back to short `max-age=300` otherwise. A throttled `preview_backfill_worker` populates missing previews and `dominant_color` on existing records (disabled in `DEMO_MODE`).
- **Scoped `HttpOnly` Media Cookie (`backend/app/routers/deps.py`, `backend/app/routers/auth.py`, `backend/app/utils/tokens.py`)**: Issues `zukan_media_token` (`typ="media"`, `Path=/api/v1/media`, `HttpOnly`, `SameSite=Lax`, auto-`Secure` on HTTPS) alongside login/refresh/OIDC callback and via `POST /api/v1/auth/media-session` bootstrap for already-logged-in browsers. `get_current_user_for_media_asset` is restricted strictly to read-only asset `GET` endpoints in `media_assets.py`.
- **Optional Nginx `X-Accel-Redirect` (`backend/app/config.py`, `backend/app/routers/media_assets.py`, `frontend/nginx.conf`)**: When `X_ACCEL_REDIRECT_ENABLED=true` (with `X_ACCEL_REDIRECT_PREFIX=/internal-library`, default) and relative library paths are active, FastAPI authorizes asset requests and offloads static/byte-range file serving to Nginx's internal `location ^~ /internal-library/` block (`alias /library/; sendfile on;`).
- **Single-Owner API Cleanup**: Removed legacy `app_announcements` endpoints/models/schemas, `favorite_count` from media projections/schemas, and `MetadataListScope` (`scope` query parameter) from tags/entities endpoints.
- **SQL-Pushed Filtering & Cursor Pagination (`backend/app/utils/pagination.py`, `backend/app/repositories/media_filters.py`, `backend/app/services/media/query.py`)**: Tag, character/series entity, OCR text, date-range, media-type, and NSFW/sensitive filters along with keyset cursor clauses (`encode_cursor`, `decode_cursor`, `decode_cursor_typed`, `apply_cursor_where`) are pushed into PostgreSQL queries instead of filtering pages in Python.
- **Background Workers (`backend/app/workers/media_workers.py`)**: Extracted from `main.py` lifespan setup into a dedicated module managing `tag_queue`, `embedding_backfill_queue`, `post_tag_queue`, `ml_startup_state`, and worker coroutines for ONNX tagging, OCR, embedding backfill, and `preview_backfill_worker`.
- **Bounded Storage I/O Pools (`backend/app/storage/io.py`)**: Isolates blocking filesystem and NAS operations off the asyncio event loop using separate AnyIO `CapacityLimiter` pools for reads (`READ_IO_CONCURRENCY = 16`, `run_storage_read_io`) and writes (`WRITE_IO_CONCURRENCY = 4`, `run_storage_io`), shielding tasks so cancellation waits for in-flight disk calls before releasing storage leases.
- **Storage Cutover Gate (`backend/app/services/storage_gate.py`)**: `StorageGate` drains active readers/writers during storage migration cutover (`paused`/`frozen`) and uses a short TTL cache (`READ_AVAILABILITY_TTL_SECONDS = 2.0`) with `_cache_epoch` invalidation so concurrent asset reads avoid repeated NAS availability probes while keeping failure and cutover transitions consistent.
- **Thread-Safe LRU Color Cache (`backend/app/services/hybrid_similarity.py`)**: `HybridSimilarityScorer` caches extracted color histograms in an `OrderedDict` LRU (`DEFAULT_COLOR_CACHE_MAXSIZE = 2048`) protected by a `threading.Lock` for hybrid visual/tag/color similarity scoring and library classification.

### Frontend (`frontend/src/app/`)

The Angular 21 client is built around standalone `OnPush` components, Signals, and lazy-loaded routes:

- **Routing & State (`app.routes.ts`, `services/`, `services/web/`)**: Feature pages (`gallery`, `album`, `album-detail`, `favorites`, `tags`, `trash`, `admin`, `login`, `media/:mediaId`) load lazily. Typed HTTP clients under `services/web/` (`media-client.service.ts`, `storage-client.service.ts`, `admin-client.service.ts`, `albums-client.service.ts`, `tags-client.service.ts`, `auth-client.service.ts`, etc.) back Signal-driven stores (`auth.store.ts`, `gallery.store.ts`, `album.store.ts`).
- **Direct Browser Media Delivery & Silent Cookie Renewal (`auth.service.ts`, `auth-session.service.ts`, `media.service.ts`, `media-card`, `media-inspector-dialog`, `today-stories`)**: Replaces XHR Blob buffering and `BlobUrlCache` with native `<img src>` and `<video src>` requests authenticated via the `zukan_media_token` `HttpOnly` cookie, using `dominant_color` placeholders before decode, `POST /api/v1/auth/media-session` bootstrap, silent renewal at 70% TTL and on `visibilitychange`, and video URL version locking during metadata edits.
- **Shared Viewport Observer Pooling (`frontend/src/app/services/viewport-visibility.service.ts`)**: `ViewportVisibilityService` shares a single `IntersectionObserver` per `rootMargin` across all media cards and `LazyViewportDirective` targets instead of creating one observer per element.
- **Justified Layout Engine (`frontend/src/app/utils/justified-layout.utils.ts`)**: Computes responsive justified row geometry (`justifyRows`, `preferredRowHeight`, `aspectRatioForMedia`), timeline day/month groupings, and scroll metrics for the media browser.

---

## Multi-Phase Evolution & Production Upgrade Strategy

The roadmap below builds incrementally while respecting PostgreSQL 16 + Alembic, NAS safety, `restart.sh`, and `scripts/demo-refresh.sh`:

### Phase 2 — Media Delivery & Perceived Performance (Completed)

- **Aspect-preserving WebP previews, WebP posters & `dominant_color`**: Delivered via Alembic `0027_media_previews_and_cleanup`, `utils/thumbnails.py`, `GET /api/v1/media/{id}/preview`, and `preview_backfill_worker`, rendering `#rrggbb` placeholders before image decode.
- **Scoped `HttpOnly` media cookie & native browser delivery**: Delivered via `zukan_media_token`, `POST /api/v1/auth/media-session`, silent renewal, and direct `<img src>` / `<video src>` elements (removing `BlobUrlCache`), alongside single-owner API cleanup (`app_announcements`, `favorite_count`, `MetadataListScope`).
- **Optional Nginx `X-Accel-Redirect` (opt-in on production)**: Disabled by default; to enable zero-copy static and byte-range asset offload on production, mount the library read-only at `/library` inside the `frontend` Nginx container and set `X_ACCEL_REDIRECT_ENABLED=true` (and optionally `X_ACCEL_REDIRECT_PREFIX=/internal-library`) on the `api` service.

### Phase 3 — Transactional Worker Queue & Realtime Updates

- **PostgreSQL `FOR UPDATE SKIP LOCKED` + `LISTEN/NOTIFY` queue**: Replace in-memory `asyncio.Queue` queues in `workers/media_workers.py` with a transactional job table in PostgreSQL so queued tagging, OCR, backfill, and media generation tasks survive restarts, support retries, and wake workers immediately on commit.
- **Dedicated `zukan-worker` container**: Separate ML inference and heavy media processing into a dedicated `zukan-worker` service in Compose templates (sharing PostgreSQL, `model_cache`, NAS mount, and `PROCESSING_TEMP_DIR`), keeping the API container lean and non-blocking.
- **Server-Sent Events (SSE)**: Replace periodic status polling with SSE streams for batch import, tagging, and storage migration progress.
- **Single-owner API/DB cleanup**: Continue removing residual multi-user abstractions and aligning backend/frontend contracts as a unified single-owner system.

### Phase 4 — Search Scale, Vector Indexing & Virtualized Feed

- **Generated normalized search columns + `pg_trgm` GIN**: Materialize normalized searchable text/tag columns via Alembic migrations with `pg_trgm` GIN indexes for fast substring and fuzzy filtering across tags, characters, series, filenames, and OCR text.
- **Two-stage HNSW `pgvector` similarity**: Add an HNSW index on media embeddings for fast approximate candidate retrieval in PostgreSQL, followed by exact hybrid re-ranking (visual + tags + color + series penalty) in `HybridSimilarityScorer`.
- **Row-level virtualized masonry/justified feed**: Virtualize rendered rows in the frontend media browser (rendering visible rows plus overscan with precomputed `JustifiedRow` heights) to keep DOM size and memory bounded on large libraries.
