import { expect, test, type Page, type Route } from '@playwright/test';
import { seedAuthenticatedSession } from './helpers/auth';

const PNG_1X1 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9WlAbWQAAAAASUVORK5CYII=',
  'base64',
);

const GIF_1X1 = Buffer.from('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==', 'base64');

const MP4_1X1 = Buffer.from(
  'AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAANcbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAASwAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAod0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAASwAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAABAAAAAQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAEsAAAIAAABAAAAAAH/bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAAAoAAAADABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABqm1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAWpzdGJsAAAAvnN0c2QAAAAAAAAAAQAAAK5hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAABAAEABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDEgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANGF2Y0MBZAAK/+EAF2dkAAqs2V7ARAAAAwAEAAADAFA8SJZYAQAGaOvjyyLA/fj4AAAAABBwYXNwAAAAAQAAAAEAAAAUYnRydAAAAAAAAExaAAAAAAAAABhzdHRzAAAAAAAAAAEAAAADAAAEAAAAABRzdHNzAAAAAAAAAAEAAAABAAAAKGN0dHMAAAAAAAAAAwAAAAEAAAgAAAAAAQAADAAAAAABAAAEAAAAABxzdHNjAAAAAAAAAAEAAAABAAAAAwAAAAEAAAAgc3RzegAAAAAAAAAAAAAAAwAAAsUAAAAMAAAADAAAABRzdGNvAAAAAAAAAAEAAAOMAAAAYXVkdGEAAABZbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAbWRpcmFwcGwAAAAAAAAAAAAAAAAsaWxzdAAAACSpdG9vAAAAHGRhdGEAAAABAAAAAExhdmY2MS43LjEwMwAAAAhmcmVlAAAC5W1kYXQAAAKuBgX//6rcRem95tlIt5Ys2CDZI+7veDI2NCAtIGNvcmUgMTY0IHIzMTA4IDMxZTE5ZjkgLSBILjI2NC9NUEVHLTQgQVZDIGNvZGVjIC0gQ29weWxlZnQgMjAwMy0yMDIzIC0gaHR0cDovL3d3dy52aWRlb2xhbi5vcmcveDI2NC5odG1sIC0gb3B0aW9uczogY2FiYWM9MSByZWY9MyBkZWJsb2NrPTE6MDowIGFuYWx5c2U9MHgzOjB4MTEzIG1lPWhleCBzdWJtZT03IHBzeT0xIHBzeV9yZD0xLjAwOjAuMDAgbWl4ZWRfcmVmPTEgbWVfcmFuZ2U9MTYgY2hyb21hX21lPTEgdHJlbGxpcz0xIDh4OGRjdD0xIGNxbT0wIGRlYWR6b25lPTIxLDExIGZhc3RfcHNraXA9MSBjaHJvbWFfcXBfb2Zmc2V0PS0yIHRocmVhZHM9MSBsb29rYWhlYWRfdGhyZWFkcz0xIHNsaWNlZF90aHJlYWRzPTAgbnI9MCBkZWNpbWF0ZT0xIGludGVybGFjZWQ9MCBibHVyYXlfY29tcGF0PTAgY29uc3RyYWluZWRfaW50cmE9MCBiZnJhbWVzPTMgYl9weXJhbWlkPTIgYl9hZGFwdD0xIGJfYmlhcz0wIGRpcmVjdD0xIHdlaWdodGI9MSBvcGVuX2dvcD0wIHdlaWdodHA9MiBrZXlpbnQ9MjUwIGtleWludF9taW49MTAgc2NlbmVjdXQ9NDAgaW50cmFfcmVmcmVzaD0wIHJjX2xvb2thaGVhZD00MCByYz1jcmYgbWJ0cmVlPTEgY3JmPTIzLjAgcWNvbXA9MC42MCBxcG1pbj0wIHFwbWF4PTY5IHFwc3RlcD00IGlwX3JhdGlvPTEuNDAgYXE9MToxLjAwAIAAAAAPZYiEAD///vdonwKbXmG5AAAACEGaImxDf/7gAAAACAGeQXkN/7qB',
  'base64',
);

function mediaItem(
  id: string,
  mediaType: 'image' | 'gif' | 'video',
  overrides: Partial<Record<string, unknown>> = {},
) {
  const mimeType =
    mediaType === 'video' ? 'video/mp4' : mediaType === 'gif' ? 'image/gif' : 'image/png';

  return {
    id,
    filename: `${id}.${mediaType === 'video' ? 'mp4' : mediaType === 'gif' ? 'gif' : 'png'}`,
    original_filename: `${id}-original.${mediaType === 'video' ? 'mp4' : mediaType === 'gif' ? 'gif' : 'png'}`,
    media_type: mediaType,
    metadata: {
      file_size: 100,
      width: 1200,
      height: 800,
      duration_seconds: mediaType === 'video' ? 4 : null,
      frame_count: mediaType === 'video' ? 96 : null,
      mime_type: mimeType,
      captured_at: '2026-03-28T12:00:00Z',
    },
    version: 1,
    uploaded_at: '2026-03-28T12:00:00Z',
    deleted_at: null,
    tags: mediaType === 'image' ? ['starter-tag'] : [],
    ocr_text_override: null as string | null,
    is_nsfw: false,
    tagging_status: 'done',
    tagging_error: null,
    thumbnail_status: 'done',
    poster_status: mediaType === 'video' ? 'done' : 'not_applicable',
    ocr_text: mediaType === 'image' ? 'Detected line' : null,
    is_favorited: false,
    ...overrides,
  };
}

function mediaDetail(media: ReturnType<typeof mediaItem>) {
  return {
    ...media,
    tag_details: [],
    external_refs:
      media.id === 'm1'
        ? [
            {
              id: 'ref-1',
              provider: 'pixiv',
              external_id: '123',
              url: 'https://example.com/art/123',
            },
          ]
        : [],
    entities:
      media.id === 'm1'
        ? [
            {
              id: 'entity-1',
              entity_type: 'character',
              entity_id: null,
              name: 'Saber Alter',
              role: 'primary',
              source: 'manual',
              confidence: 0.95 as number | null,
            },
          ]
        : [],
  };
}

async function registerViewerRoutes(page: Page) {
  const state = new Map([
    ['m1', mediaDetail(mediaItem('m1', 'image'))],
    ['m2', mediaDetail(mediaItem('m2', 'gif'))],
    ['m3', mediaDetail(mediaItem('m3', 'video'))],
  ]);
  const patchBodies: Array<Record<string, unknown>> = [];

  await page.route('**/api/v1/media/search**', async (route: Route) => {
    await route.fulfill({
      json: {
        items: Array.from(state.values()).map(
          ({ tag_details: _tagDetails, external_refs: _refs, entities: _entities, ...media }) =>
            media,
        ),
        total: state.size,
        next_cursor: null,
        has_more: false,
        page_size: 20,
      },
    });
  });

  await page.route('**/api/v1/media/timeline**', async (route: Route) => {
    await route.fulfill({
      json: { buckets: [{ year: 2026, month: 3, count: state.size }] },
    });
  });

  await page.route('**/api/v1/media/*/preview*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/media/*/thumbnail*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/media/*/poster*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/media/*/file*', async (route: Route) => {
    const id = new URL(route.request().url()).pathname.split('/').slice(-2)[0]!;
    const media = state.get(id);
    const body =
      media?.media_type === 'gif'
        ? GIF_1X1
        : media?.media_type === 'video'
          ? MP4_1X1
          : PNG_1X1;
    const contentType = media?.metadata.mime_type ?? 'application/octet-stream';
    await route.fulfill({ status: 200, contentType, body });
  });

  await page.route('**/api/v1/media/character-suggestions**', async (route: Route) => {
    await route.fulfill({
      json: [
        { name: 'Rin Tohsaka', media_count: 4 },
        { name: 'Sakura Matou', media_count: 2 },
      ],
    });
  });

  await page.route('**/api/v1/tags**', async (route: Route) => {
    await route.fulfill({
      json: {
        items: [
          {
            id: 1,
            name: 'hero',
            category: 0,
            category_name: 'general',
            category_key: 'general',
            media_count: 12,
          },
          {
            id: 2,
            name: 'starter-tag',
            category: 0,
            category_name: 'general',
            category_key: 'general',
            media_count: 8,
          },
        ],
        total: 2,
        next_cursor: null,
        has_more: false,
        page_size: 20,
      },
    });
  });

  await page.route(/\/api\/v1\/media\/m\d+$/, async (route: Route) => {
    const request = route.request();
    const id = request.url().split('/').pop()!;
    if (request.method() === 'GET') {
      await route.fulfill({ json: state.get(id) });
      return;
    }
    if (request.method() === 'PATCH') {
      const body = request.postDataJSON() as {
        tags: string[];
        entities: Array<{ entity_type: 'character'; name: string }>;
        ocr_text_override: string | null;
      };
      patchBodies.push(body);
      const current = state.get(id)!;
      const updated = {
        ...current,
        tags: body.tags,
        ocr_text_override: body.ocr_text_override,
        version: current.version + 1,
        entities: body.entities.map((entity, index) => ({
          id: `entity-${index + 1}`,
          entity_type: entity.entity_type,
          entity_id: null,
          name: entity.name,
          role: 'primary',
          source: 'manual',
          confidence: null,
        })),
      };
      state.set(id, updated);
      await route.fulfill({ json: updated });
      return;
    }
    await route.fallback();
  });

  return { patchBodies };
}

async function registerScrollableViewerRoutes(page: Page) {
  const items = Array.from({ length: 36 }, (_, index) => {
    const day = String(28 - Math.floor(index / 12)).padStart(2, '0');
    const hour = String(23 - (index % 12)).padStart(2, '0');
    return mediaDetail(
      mediaItem(`scroll-${index + 1}`, 'image', {
        filename: `scroll-${index + 1}.png`,
        original_filename: `scroll-${index + 1}-original.png`,
        metadata: {
          file_size: 100,
          width: index % 3 === 0 ? 900 : 1200,
          height: index % 3 === 0 ? 1200 : 800,
          duration_seconds: null,
          frame_count: null,
          mime_type: 'image/png',
          captured_at: `2026-03-${day}T${hour}:00:00Z`,
        },
        uploaded_at: `2026-03-${day}T${hour}:00:00Z`,
        tags: [],
        ocr_text: null,
      }),
    );
  });
  const state = new Map(items.map((item) => [item.id, item]));

  await page.route('**/api/v1/media/search**', async (route: Route) => {
    await route.fulfill({
      json: {
        items: items.map(
          ({ tag_details: _tagDetails, external_refs: _refs, entities: _entities, ...media }) =>
            media,
        ),
        total: items.length,
        next_cursor: null,
        has_more: false,
        page_size: 160,
      },
    });
  });

  await page.route('**/api/v1/media/timeline**', async (route: Route) => {
    await route.fulfill({
      json: { buckets: [{ year: 2026, month: 3, count: items.length }] },
    });
  });

  await page.route('**/api/v1/media/*/preview*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/media/*/thumbnail*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/media/*/poster*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/media/*/file*', async (route: Route) => {
    await route.fulfill({ status: 200, contentType: 'image/png', body: PNG_1X1 });
  });

  await page.route('**/api/v1/tags**', async (route: Route) => {
    await route.fulfill({ json: { items: [], total: 0, next_cursor: null, has_more: false, page_size: 20 } });
  });

  await page.route(/\/api\/v1\/media\/scroll-\d+$/, async (route: Route) => {
    const id = route.request().url().split('/').pop()!;
    await route.fulfill({ json: state.get(id) });
  });
}

test.describe('Media viewer', () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await page.goto('/');
    await page.evaluate(() => {
      localStorage.clear();
      sessionStorage.clear();
    });
  });

  test('opens from the gallery, navigates media, and saves tag/character/OCR edits', async ({
    page,
  }) => {
    await seedAuthenticatedSession(page);
    const { patchBodies } = await registerViewerRoutes(page);
    await page.goto('/');
    await expect(page).toHaveURL('/');

    const firstCard = page.locator('.media-card').first();
    await expect(firstCard).toBeVisible();
    await firstCard.click();
    await expect(page).toHaveURL('/gallery/media/m1');

    const viewer = page.locator('zukan-media-inspector-dialog');
    await expect(viewer).toBeVisible();
    await expect(viewer).toContainText('m1.png');
    await expect(viewer.locator('img')).toBeVisible();

    await viewer.getByRole('button', { name: 'Next media' }).click();
    await expect(page).toHaveURL('/gallery/media/m2');
    await expect(viewer).toContainText('m2.gif');
    await expect(viewer.locator('img')).toBeVisible();

    await page.goBack();
    await expect(page).toHaveURL('/');
    await expect(firstCard).toBeVisible();
    await firstCard.click();
    await expect(page).toHaveURL('/gallery/media/m1');

    await viewer.getByRole('button', { name: 'Next media' }).click();
    await viewer.getByRole('button', { name: 'Next media' }).click();
    await expect(page).toHaveURL('/gallery/media/m3');
    await expect(viewer).toContainText('m3.mp4');
    await expect(viewer.locator('video')).toBeVisible();

    await viewer.getByRole('button', { name: 'Previous media' }).click();
    await viewer.getByRole('button', { name: 'Previous media' }).click();
    await expect(page).toHaveURL('/gallery/media/m1');
    await expect(viewer).toContainText('m1.png');

    await viewer.getByRole('button', { name: 'Edit' }).click();
    const characterInput = viewer.getByRole('combobox', { name: 'Add character' });
    const tagInput = viewer.getByRole('combobox', { name: 'Add tag' });
    await characterInput.fill('Rin Tohsaka');
    await characterInput.press('Enter');
    await tagInput.fill('hero');
    await tagInput.press('Enter');
    await viewer.getByLabel('OCR override').fill('Manual OCR text');
    await viewer.getByRole('button', { name: 'Save' }).click();

    await expect.poll(() => patchBodies.length, { timeout: 5000 }).toBe(1);
    expect(patchBodies[0]).toEqual({
      tags: ['starter_tag', 'hero'],
      entities: [
        { entity_type: 'character', name: 'Saber Alter' },
        { entity_type: 'character', name: 'Rin Tohsaka' },
      ],
      ocr_text_override: 'Manual OCR text',
      is_nsfw_override: null,
      is_sensitive_override: null,
      version: 1,
    });

    await expect(viewer).toContainText('Manual OCR text');
    await expect(viewer).toContainText('Rin Tohsaka');
    await expect(viewer).toContainText('Hero');
  });

  test('preserves the latest gallery position through repeated inspector returns', async ({ page }) => {
    await seedAuthenticatedSession(page);
    await registerScrollableViewerRoutes(page);
    await page.goto('/');
    await expect(page).toHaveURL('/');

    for (const [iteration, index] of [25, 7, 31, 13].entries()) {
      const mediaId = `scroll-${index + 1}`;
      const targetCard = page.locator(`zukan-media-card[data-media-id="${mediaId}"]`);
      if (iteration > 0) {
        await page.mouse.wheel(0, index > 18 ? 900 : -900);
      }
      await targetCard.scrollIntoViewIfNeeded();
      await expect(targetCard).toBeInViewport();
      const scrollYBeforeOpen = await page.evaluate(() => window.scrollY);
      const cardTopBeforeOpen = await targetCard.evaluate((node) => node.getBoundingClientRect().top);
      const cardBox = await targetCard.boundingBox();
      expect(scrollYBeforeOpen).toBeGreaterThan(0);
      expect(cardBox).not.toBeNull();

      await page.mouse.click(
        (cardBox?.x ?? 0) + (cardBox?.width ?? 0) / 2,
        (cardBox?.y ?? 0) + (cardBox?.height ?? 0) / 2,
      );
      await expect(page).toHaveURL(`/gallery/media/${mediaId}`);
      await expect(page.locator('zukan-media-inspector-dialog')).toContainText(`${mediaId}.png`);

      await page.goBack();
      await expect(page).toHaveURL('/');
      await expect.poll(
        async () => Math.abs(
          (await targetCard.evaluate((node) => node.getBoundingClientRect().top)) - cardTopBeforeOpen,
        ),
        { timeout: 5000 },
      ).toBeLessThanOrEqual(5);
      await expect(targetCard).toBeInViewport();
    }
  });

  test('zooms with Ctrl + scroll and pans the image while page scrolling is enabled', async ({ page }) => {
    await seedAuthenticatedSession(page);
    await registerViewerRoutes(page);
    await page.route('**/api/v1/media/m1/file*', async (route) => {
      await route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800"><rect width="1200" height="800" fill="steelblue"/></svg>',
      });
    });
    await page.goto('/gallery/media/m1');

    const viewer = page.locator('zukan-media-inspector-dialog');
    await expect(viewer).toHaveClass(/inspector--page-scroll/);
    const image = viewer.locator('.inspector-media--image');
    await expect(image).toBeVisible();
    const transform = () => image.evaluate((element) => {
      const matrix = new DOMMatrix(getComputedStyle(element).transform);
      return { zoom: matrix.a, x: matrix.e, y: matrix.f };
    });

    await image.hover();
    await page.mouse.wheel(0, -400);
    await expect.poll(transform).toEqual({ zoom: 1, x: 0, y: 0 });
    await page.keyboard.down('Control');
    await page.mouse.wheel(0, -400);
    await expect.poll(async () => (await transform()).zoom).toBeCloseTo(1.6);
    await page.keyboard.up('Control');
    await expect(image).toHaveAttribute('draggable', 'false');

    await page.mouse.wheel(0, -100);

    const before = await transform();
    await page.mouse.down();
    await page.mouse.move(400, 350, { steps: 5 });
    await page.mouse.up();
    await expect.poll(async () => {
      const after = await transform();
      return Math.abs(after.x - before.x) + Math.abs(after.y - before.y);
    }).toBeGreaterThan(10);
    await expect(page).toHaveURL('/gallery/media/m1');
    await expect.poll(async () => (await transform()).zoom).toBeCloseTo(1.6);

    await page.keyboard.down('Control');
    await page.mouse.wheel(0, 400);
    await expect.poll(transform).toEqual({ zoom: 1, x: 0, y: 0 });
    await page.keyboard.up('Control');
    await expect(image).toHaveAttribute('draggable', 'true');
    await expect(image).toHaveCSS('cursor', 'zoom-in');
    await image.click();
    await expect.poll(async () => (await transform()).zoom).toBe(2);
    await expect(image).toHaveCSS('cursor', 'grab');
    await image.click();
    await expect.poll(transform).toEqual({ zoom: 1, x: 0, y: 0 });
  });

  test('opens a shared media URL directly for an authenticated user', async ({ page }) => {
    await seedAuthenticatedSession(page);
    await registerViewerRoutes(page);

    await page.goto('/media/m1');

    const viewer = page.locator('zukan-media-inspector-dialog');
    await expect(page).toHaveURL('/media/m1');
    await expect(viewer).toContainText('m1.png');
    await expect(viewer.locator('img')).toBeVisible();
    await expect(viewer.getByRole('button', { name: 'Previous media' })).toBeDisabled();
    await expect(viewer.getByRole('button', { name: 'Next media' })).toBeDisabled();
  });
});
