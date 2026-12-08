import { expect, test, type Page } from '@playwright/test';
import { seedAuthenticatedSession } from './helpers/auth';

type TagItem = {
  id: number;
  name: string;
  media_count: number;
  category: number;
  category_name: string;
  category_key: string;
};

type MetadataItem = {
  id: string;
  name: string;
  media_count: number;
};

function matchesQuery(value: string, query: string): boolean {
  const normalize = (input: string) => input.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const normalizedValue = normalize(value);
  const normalizedQuery = normalize(query);
  return !normalizedQuery || normalizedValue.includes(normalizedQuery);
}

function querySeen(requests: URL[], expectedFragment: string): boolean {
  const normalize = (input: string) => input.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  const normalized = normalize(expectedFragment);
  return requests.some((request) => {
    const q = normalize(request.searchParams.get('q') ?? '');
    return q.includes(normalized);
  });
}

async function waitForQuery(requests: URL[], expectedFragment: string): Promise<void> {
  await expect.poll(() => querySeen(requests, expectedFragment)).toBeTruthy();
}

async function registerMetadataManagerRoutes(page: Page) {
  const tagRequests: URL[] = [];
  const characterRequests: URL[] = [];
  const seriesRequests: URL[] = [];

  let tags: TagItem[] = [
    { id: 11, name: 'legacy', media_count: 2, category: 0, category_name: 'general', category_key: 'general' },
    { id: 12, name: 'shared', media_count: 4, category: 0, category_name: 'general', category_key: 'general' },
  ];
  let characters: MetadataItem[] = [
    { id: 'char-saber', name: 'Saber', media_count: 20 },
    { id: 'char-artoria', name: 'Artoria', media_count: 7 },
  ];
  let series: MetadataItem[] = [
    { id: 'series-fate', name: 'Fate', media_count: 20 },
    { id: 'series-fsn', name: 'Fate/stay night', media_count: 9 },
  ];

  await page.route('**/api/v1/tags**', async (route) => {
    const url = new URL(route.request().url());
    tagRequests.push(url);
    const q = url.searchParams.get('q') ?? '';
    const items = tags.filter((item) => matchesQuery(item.name, q));
    await route.fulfill({
      json: {
        items,
        total: items.length,
        next_cursor: null,
        has_more: false,
        page_size: 100,
      },
    });
  });

  await page.route('**/api/v1/character-names**', async (route) => {
    const url = new URL(route.request().url());
    characterRequests.push(url);
    const q = url.searchParams.get('q') ?? '';
    const items = characters.filter((item) => matchesQuery(item.name, q));
    await route.fulfill({
      json: {
        items,
        total: items.length,
        next_cursor: null,
        has_more: false,
        page_size: 100,
      },
    });
  });

  await page.route('**/api/v1/series-names**', async (route) => {
    const url = new URL(route.request().url());
    seriesRequests.push(url);
    const q = url.searchParams.get('q') ?? '';
    const items = series.filter((item) => matchesQuery(item.name, q));
    await route.fulfill({
      json: {
        items,
        total: items.length,
        next_cursor: null,
        has_more: false,
        page_size: 100,
      },
    });
  });

  await page.route('**/api/v1/tags/11/actions/merge', async (route) => {
    const body = route.request().postDataJSON() as { target_tag_id: number };
    expect(body.target_tag_id).toBe(12);
    tags = tags
      .filter((item) => item.id !== 11)
      .map((item) => item.id === 12 ? { ...item, media_count: 6 } : item);
    await route.fulfill({ json: { matched_media: 2, updated_media: 2, trashed_media: 0, already_trashed: 0, deleted_tag: true, deleted_source: true } });
  });

  await page.route('**/api/v1/tags/12/actions/remove-from-media', async (route) => {
    tags = [];
    await route.fulfill({ json: { matched_media: 6, updated_media: 6, trashed_media: 0, already_trashed: 0, deleted_tag: true, deleted_source: true } });
  });

  await page.route('**/api/v1/character-names/Saber/actions/merge', async (route) => {
    const body = route.request().postDataJSON() as { target_name: string };
    expect(body.target_name).toBe('Artoria');
    characters = characters
      .filter((item) => item.name !== 'Saber')
      .map((item) => item.name === 'Artoria' ? { ...item, media_count: 27 } : item);
    await route.fulfill({ json: { matched_media: 20, updated_media: 20, trashed_media: 0, already_trashed: 0, deleted_tag: false, deleted_source: true } });
  });

  await page.route('**/api/v1/character-names/Artoria/actions/remove-from-media', async (route) => {
    characters = [];
    await route.fulfill({ json: { matched_media: 27, updated_media: 27, trashed_media: 0, already_trashed: 0, deleted_tag: false, deleted_source: true } });
  });

  await page.route('**/api/v1/series-names/Fate/actions/merge', async (route) => {
    const body = route.request().postDataJSON() as { target_name: string };
    expect(body.target_name).toBe('Fate/stay night');
    series = series
      .filter((item) => item.name !== 'Fate')
      .map((item) => item.name === 'Fate/stay night' ? { ...item, media_count: 29 } : item);
    await route.fulfill({ json: { matched_media: 20, updated_media: 20, trashed_media: 0, already_trashed: 0, deleted_tag: false, deleted_source: true } });
  });

  await page.route('**/api/v1/series-names/Fate%2Fstay%20night/actions/remove-from-media', async (route) => {
    series = [];
    await route.fulfill({ json: { matched_media: 29, updated_media: 29, trashed_media: 0, already_trashed: 0, deleted_tag: false, deleted_source: true } });
  });

  return { tagRequests, characterRequests, seriesRequests };
}

async function openMergeDialog(page: Page, itemName: string): Promise<void> {
  const card = page.locator('article.metadata-item').filter({ hasText: itemName }).first();
  await card.getByRole('button', { name: 'Merge' }).click();
  const dialog = page.locator('mat-dialog-container');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('input')).toBeVisible();
}

async function confirmRemoval(page: Page, itemName: string): Promise<void> {
  const card = page.locator('article.metadata-item').filter({ hasText: itemName }).first();
  await card.getByRole('button', { name: 'Remove from media' }).click();
  await expect(page.locator('mat-dialog-container')).toBeVisible();
  await page.locator('mat-dialog-container').getByRole('button', { name: /Remove/ }).last().click();
  await expect(page.locator('mat-dialog-container')).toHaveCount(0);
}

function resultBanner(page: Page, text: string) {
  return page.locator('.result-banner[role="status"]').filter({ hasText: text });
}

test('manages tags, characters, and series from the metadata manager', async ({ page }) => {
  const { tagRequests, characterRequests, seriesRequests } = await registerMetadataManagerRoutes(page);
  await seedAuthenticatedSession(page);

  await page.goto('/tags');

  await expect(page.getByRole('heading', { name: 'Tags' })).toBeVisible();
  await expect(page.locator('article.metadata-item').filter({ hasText: 'legacy' })).toBeVisible();
  expect(tagRequests.length).toBeGreaterThan(0);
  expect(tagRequests.every((request) => !request.searchParams.has('scope'))).toBeTruthy();

  await openMergeDialog(page, 'legacy');
  const tagDialog = page.locator('mat-dialog-container');
  await tagDialog.locator('input').fill('shared');
  await expect(tagDialog.getByRole('option', { name: /shared/i })).toBeVisible();
  await tagDialog.getByRole('option', { name: /shared/i }).click();
  await expect(tagDialog.getByText('2 media using "Legacy" will use "Shared" instead.')).toBeVisible();
  await tagDialog.getByRole('button', { name: 'Merge into Shared' }).click();
  await expect(resultBanner(page, 'Merged "Legacy" into "Shared" on 2 media.')).toBeVisible();
  await expect(page.locator('article.metadata-item').filter({ hasText: 'legacy' })).toHaveCount(0);

  await confirmRemoval(page, 'shared');
  await expect(resultBanner(page, 'Removed "Shared" from 6 media. The source tag no longer has any remaining references.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'No tags found' })).toBeVisible();

  await page.getByRole('tab', { name: 'Characters' }).click();
  await expect(page.getByRole('heading', { name: 'Characters' })).toBeVisible();
  expect(characterRequests.length).toBeGreaterThan(0);
  expect(characterRequests.every((request) => !request.searchParams.has('scope'))).toBeTruthy();

  await openMergeDialog(page, 'Saber');
  const characterDialog = page.locator('mat-dialog-container');
  await characterDialog.locator('input').fill('Artoria');
  await waitForQuery(characterRequests, 'Artoria');
  await expect(characterDialog.getByRole('option', { name: /Artoria/i })).toBeVisible();
  await characterDialog.getByRole('option', { name: /Artoria/i }).click();
  await expect(characterDialog.getByText('20 media using "Saber" will use "Artoria" instead.')).toBeVisible();
  await characterDialog.getByRole('button', { name: 'Merge into Artoria' }).click();
  await expect(resultBanner(page, 'Merged "Saber" into "Artoria" on 20 media. The source character name was fully cleaned up.')).toBeVisible();
  await expect(page.locator('article.metadata-item').filter({ hasText: 'Saber' })).toHaveCount(0);

  await confirmRemoval(page, 'Artoria');
  await expect(resultBanner(page, 'Removed "Artoria" from 27 media. The source character name no longer has any remaining references.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'No characters found' })).toBeVisible();

  await page.getByRole('tab', { name: 'Series' }).click();
  await expect(page.getByRole('heading', { name: 'Series' })).toBeVisible();
  expect(seriesRequests.length).toBeGreaterThan(0);
  expect(seriesRequests.every((request) => !request.searchParams.has('scope'))).toBeTruthy();

  await openMergeDialog(page, 'Fate');
  const seriesDialog = page.locator('mat-dialog-container');
  await seriesDialog.locator('input').fill('Fate/stay night');
  await waitForQuery(seriesRequests, 'Fate/stay night');
  await expect(seriesDialog.getByRole('option', { name: /Fate\/stay night/i })).toBeVisible();
  await seriesDialog.getByRole('option', { name: /Fate\/stay night/i }).click();
  await expect(seriesDialog.getByText('20 media using "Fate" will use "Fate/stay night" instead.')).toBeVisible();
  await seriesDialog.getByRole('button', { name: 'Merge into Fate/stay night' }).click();
  await expect(resultBanner(page, 'Merged "Fate" into "Fate/stay night" on 20 media. The source series name was fully cleaned up.')).toBeVisible();
  await expect(page.locator('article.metadata-item').filter({ hasText: /^Fate$/ })).toHaveCount(0);

  await confirmRemoval(page, 'Fate/stay night');
  await expect(resultBanner(page, 'Removed "Fate/stay night" from 29 media. The source series name no longer has any remaining references.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'No series found' })).toBeVisible();
});
