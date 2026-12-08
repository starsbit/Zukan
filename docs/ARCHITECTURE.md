# Zukan Architecture

Zukan is a single-owner, self-hosted media server for illustrations, fanart, and video clips. Because Zukan serves a single library with one owner, backend and frontend API contracts are owned together and can evolve cleanly in lockstep.

## Operational Invariants

All architectural changes must preserve these deployment and data invariants:

- **PostgreSQL 16 + `pgvector`**: Production and self-hosted templates run `pgvector/pgvector:pg16`, with schema evolution managed strictly through Alembic (`backend/alembic.ini`, `backend/migrations/`).
- **NAS-backed media storage**: Original media and `.zukan/` generated assets live on a local volume or OS-mounted NFS/SMB share (`/library` in Docker or `LIBRARY_ROOT`), guarded by `.zukan-library-id` identity checks, atomic staged publication, local scratch space (`PROCESSING_TEMP_DIR`), and a PostgreSQL advisory lock (`1515544910`) ensuring single-worker ownership of the library.
- **Deployment & Demo Refresh**: `restart.sh` pulls fast-forward commits, rebuilds/restarts `api`, `worker`, and `frontend`, and triggers `scripts/demo-refresh.sh` when a sibling demo checkout is configured (`pg_dump`/`pg_restore` from the operational DB followed by `python -m backend.app.demo_sanitize`).

---

## Current Architecture (Post-Phase 3)

### Database & Schema (`backend/migrations/`)

- **Alembic `0028_media_previews_and_cleanup`**: Adds nullable `media.preview_path`, `preview_width`, `preview_height`, and `dominant_color` (`String(7)`) columns, and drops the legacy `app_announcements` table, `users.last_seen_announcement_id` column, and `announcement_severity_enum` type.
- **Alembic `0029_background_jobs`**: Creates the durable PostgreSQL `background_jobs` table (`FOR UPDATE SKIP LOCKED` claiming, `uq_background_jobs_active_dedupe_key` partial unique index on `status IN ('pending', 'running')`, `ix_background_jobs_pending_schedule`, and `ix_background_jobs_running_heartbeat`), idempotently backfills in-flight `tag_media` and `embedding_backfill` work, and adds cross-process tagger runtime status columns (`tagger_active_backend`, `tagger_status`, `tagger_target_backend`, `tagger_error`, `tagger_execution_provider`, `tagger_updated_at`) plus `runtime_config` (`JSONB`) to `app_settings`.
- **Startup & Storage Advisory Locks (`backend/app/database/bootstrap.py`, `backend/app/services/library_storage.py`)**: `init_db()` serializes concurrent `api` and `worker` Alembic upgrades with `MIGRATION_ADVISORY_LOCK_ID = 1515544914`, `initialize_library` uses transaction lock `1515544913`, and the active worker holds storage ownership lease `1515544910`.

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
- **Control Plane (`api`) vs Worker Plane (`worker`) (`backend/app/main.py`, `backend/app/worker_main.py`, `backend/app/workers/media_workers.py`, `backend/app/repositories/background_jobs.py`, `backend/app/services/background_jobs.py`)**: Separates request serving from ML and storage background work. A standalone `worker` service (`python -m backend.app.worker_main` in `docker-compose.selfhost.yml`, `docker-compose.selfhost.gpu.yml`, `docker-compose.prod.yml`, `docker-compose.nas.yml`, `docker-compose.yml`, and `docker-compose.macos.yml`) owns ONNX/CLIP/OCR model loading, storage lease `1515544910`, `tag_media`/`post_tag_media`/`embedding_backfill`/`control` (`reload_tagger`, `scan_library`, `ingest_library`, `storage_migration`) pools, lease heartbeats, `job_reaper_worker` stale-job reaping and reconciliation, and `LISTEN zukan_jobs` wakeup. The `api` service runs lean with `EMBEDDED_WORKER=false` (no ML models, no GPU required; `docker-compose.demo.yml` also sets `EMBEDDED_WORKER: "false"`), while `EMBEDDED_WORKER=true` provides a single-container fallback for `docker-compose.e2e.yml`, local development, or rollback.
- **Real-Time SSE (`GET /api/v1/events`, `backend/app/routers/events.py`, `backend/app/services/events.py`, `frontend/nginx.conf`)**: `EventHub` bridges `worker` and `api` processes via `asyncpg` `LISTEN zukan_events` with reconnect state resync hooks, streaming `batch.updated`, `media.updated`, `backfill.updated`, `tagger.updated`, and `storage.updated` events (plus internal `reload_app_config` sync). Connections authenticate with a scoped `HttpOnly` `zukan_events_token` cookie (`typ="events"`, `Path=/api/v1/events`), bypass `StorageMiddleware` so SSE streams do not hold storage leases, and emit `X-Accel-Buffering: no` alongside `location = /api/v1/events` (`proxy_buffering off`) in `frontend/nginx.conf`.
- **Bounded Storage I/O Pools (`backend/app/storage/io.py`)**: Isolates blocking filesystem and NAS operations off the asyncio event loop using separate AnyIO `CapacityLimiter` pools for reads (`READ_IO_CONCURRENCY = 16`, `run_storage_read_io`) and writes (`WRITE_IO_CONCURRENCY = 4`, `run_storage_io`), shielding tasks so cancellation waits for in-flight disk calls before releasing storage leases.
- **Storage Cutover Gate (`backend/app/services/storage_gate.py`)**: `StorageGate` drains active readers/writers during storage migration cutover (`paused`/`frozen`) and uses a short TTL cache (`READ_AVAILABILITY_TTL_SECONDS = 2.0`) with `_cache_epoch` invalidation so concurrent asset reads avoid repeated NAS availability probes while keeping failure and cutover transitions consistent.
- **Thread-Safe LRU Color Cache (`backend/app/services/hybrid_similarity.py`)**: `HybridSimilarityScorer` caches extracted color histograms in an `OrderedDict` LRU (`DEFAULT_COLOR_CACHE_MAXSIZE = 2048`) protected by a `threading.Lock` for hybrid visual/tag/color similarity scoring and library classification.

### Frontend (`frontend/src/app/`)

The Angular 21 client is built around standalone `OnPush` components, Signals, and lazy-loaded routes:

- **Routing & State (`app.routes.ts`, `services/`, `services/web/`)**: Feature pages (`gallery`, `album`, `album-detail`, `favorites`, `tags`, `trash`, `admin`, `login`, `media/:mediaId`) load lazily. Typed HTTP clients under `services/web/` (`media-client.service.ts`, `storage-client.service.ts`, `admin-client.service.ts`, `albums-client.service.ts`, `tags-client.service.ts`, `auth-client.service.ts`, etc.) back Signal-driven stores (`auth.store.ts`, `gallery.store.ts`, `album.store.ts`).
- **Direct Browser Media Delivery & Silent Cookie Renewal (`auth.service.ts`, `auth-session.service.ts`, `media.service.ts`, `media-card`, `media-inspector-dialog`, `today-stories`)**: Replaces XHR Blob buffering and `BlobUrlCache` with native `<img src>` and `<video src>` requests authenticated via the `zukan_media_token` `HttpOnly` cookie, using `dominant_color` placeholders before decode, `POST /api/v1/auth/media-session` bootstrap, silent renewal at 70% TTL and on `visibilitychange`, and video URL version locking during metadata edits.
- **Shared Viewport Observer Pooling (`frontend/src/app/services/viewport-visibility.service.ts`)**: `ViewportVisibilityService` shares a single `IntersectionObserver` per `rootMargin` across all media cards and `LazyViewportDirective` targets instead of creating one observer per element.
- **Real-Time Event Stream & Resync (`frontend/src/app/services/server-events.service.ts`)**: `ServerEventsService` manages a single authenticated `EventSource` (`/api/v1/events`) with exponential backoff, visibility-change recovery, and `reconnected$` catch-up, replacing steady-state 3–5s polling across `UploadTrackerService`, `StoragePanelComponent`, `TaggerSettingsComponent`, and `AdminDashboardPageComponent` (keeping slow fallback polling only while disconnected).
- **Justified Layout Engine (`frontend/src/app/utils/justified-layout.utils.ts`)**: Computes responsive justified row geometry (`justifyRows`, `preferredRowHeight`, `aspectRatioForMedia`), timeline day/month groupings, and scroll metrics for the media browser.

---

## Multi-Phase Evolution & Production Upgrade Strategy

The roadmap below builds incrementally while respecting PostgreSQL 16 + Alembic, NAS safety, `restart.sh`, and `scripts/demo-refresh.sh`:

### Phase 2 — Media Delivery & Perceived Performance (Completed)

- **Aspect-preserving WebP previews, WebP posters & `dominant_color`**: Delivered via Alembic `0028_media_previews_and_cleanup`, `utils/thumbnails.py`, `GET /api/v1/media/{id}/preview`, and `preview_backfill_worker`, rendering `#rrggbb` placeholders before image decode.
- **Scoped `HttpOnly` media cookie & native browser delivery**: Delivered via `zukan_media_token`, `POST /api/v1/auth/media-session`, silent renewal, and direct `<img src>` / `<video src>` elements (removing `BlobUrlCache`), alongside single-owner API cleanup (`app_announcements`, `favorite_count`, `MetadataListScope`).
- **Optional Nginx `X-Accel-Redirect` (opt-in on production)**: Disabled by default; to enable zero-copy static and byte-range asset offload on production, mount the library read-only at `/library` inside the `frontend` Nginx container and set `X_ACCEL_REDIRECT_ENABLED=true` (and optionally `X_ACCEL_REDIRECT_PREFIX=/internal-library`) on the `api` service.

### Phase 3 — Event-Driven Worker Architecture & SSE Real-Time Push (Completed)

- **PostgreSQL `background_jobs` + `LISTEN/NOTIFY` queue**: Delivered via Alembic `0029_background_jobs`, `BackgroundJobRepository`/`BackgroundJobService`, `FOR UPDATE SKIP LOCKED` claiming, partial unique active `dedupe_key` enforcement, lease heartbeats, `job_reaper_worker` stale-job recovery, and `LISTEN zukan_jobs` wakeup.
- **Control Plane (`api`) vs Worker Plane (`worker`)**: Delivered via `backend/app/worker_main.py` and updated Compose templates (`EMBEDDED_WORKER=false` default on `api`; `EMBEDDED_WORKER=true` single-container fallback for E2E/dev/rollback).
- **SSE real-time push**: Delivered via `EventHub` (`LISTEN zukan_events`), `GET /api/v1/events` (`zukan_events_token` cookie, `StorageMiddleware` bypass, `X-Accel-Buffering: no`, Nginx `proxy_buffering off`), and `ServerEventsService` replacing steady-state 3–5s polling.
- **Production upgrade & zero-data-loss rollback runbook**:
  - **Upgrade**: Run `./restart.sh` (which pulls fast-forward commits, builds `api`, `worker`, and `frontend`, stops `api` and `worker`, runs `up -d --remove-orphans`, and triggers `scripts/demo-refresh.sh` when configured). If deploying with a custom `compose.homeserver.yml` (via `./deploy.sh`), mirror the `worker` service (`python -m backend.app.worker_main`, shared `storage_data`, `/library`, `model_cache`, and GPU reservation if used) and `EMBEDDED_WORKER: ${EMBEDDED_WORKER:-false}` on `api` before restarting.
  - **Rollback (zero data loss)**: Set `EMBEDDED_WORKER=true` on `api` and stop `worker` (`docker compose ... stop worker`), returning job execution to `api` without losing queued PostgreSQL `background_jobs` or library state.

### Phase 4 — Search Scale, Vector Indexing & Virtualized Feed

- **Generated normalized search columns + `pg_trgm` GIN**: Materialize normalized searchable text/tag columns via Alembic migrations with `pg_trgm` GIN indexes for fast substring and fuzzy filtering across tags, characters, series, filenames, and OCR text.
- **Two-stage HNSW `pgvector` similarity**: Add an HNSW index on media embeddings for fast approximate candidate retrieval in PostgreSQL, followed by exact hybrid re-ranking (visual + tags + color + series penalty) in `HybridSimilarityScorer`.
- **Row-level virtualized masonry/justified feed**: Virtualize rendered rows in the frontend media browser (rendering visible rows plus overscan with precomputed `JustifiedRow` heights) to keep DOM size and memory bounded on large libraries.
