import { TestBed } from '@angular/core/testing';
import { MatSnackBar } from '@angular/material/snack-bar';
import { of } from 'rxjs';
import { LookalikeGroupPage } from '../../models/lookalikes';
import { MediaRead } from '../../models/media';
import { MediaNavigator } from '../../services/media-navigator.service';
import { MediaClientService } from '../../services/web/media-client.service';
import { DuplicatesComponent } from './duplicates.component';

function media(id: string, width = 100, height = 100, size = 1000): MediaRead {
  return {
    id,
    filename: `${id}.png`,
    original_filename: `${id}.png`,
    media_type: 'image',
    metadata: { width, height, file_size: size } as MediaRead['metadata'],
    version: 1,
    uploaded_at: '2026-01-01T00:00:00Z',
    deleted_at: null,
    tags: [],
    ocr_text_override: null,
    is_nsfw: false,
    tagging_status: 'done',
    tagging_error: null,
    thumbnail_status: 'done',
    poster_status: 'not_applicable',
    ocr_text: null,
    is_favorited: false,
  } as MediaRead;
}

function page(): LookalikeGroupPage {
  return {
    total_groups: 2,
    total_items: 5,
    pending_fingerprints: 3,
    offset: 0,
    limit: 12,
    groups: [
      {
        key: 'a',
        items: [media('a1', 2000, 2000), media('a2'), media('a3')],
        suggested_keep_id: 'a1',
        same_dimensions: false,
        max_distance: 2,
      },
      {
        key: 'b',
        items: [media('b1'), media('b2')],
        suggested_keep_id: 'b1',
        same_dimensions: true,
        max_distance: 0,
      },
    ],
  };
}

describe('DuplicatesComponent', () => {
  let client: {
    getLookalikes: ReturnType<typeof vi.fn>;
    keepLookalikes: ReturnType<typeof vi.fn>;
    ignoreLookalikes: ReturnType<typeof vi.fn>;
    createStack: ReturnType<typeof vi.fn>;
  };
  const snackBar = { open: vi.fn() };

  function create(): DuplicatesComponent {
    TestBed.configureTestingModule({
      imports: [DuplicatesComponent],
      providers: [
        { provide: MediaClientService, useValue: client },
        { provide: MatSnackBar, useValue: snackBar },
        { provide: MediaNavigator, useValue: { open: vi.fn() } },
      ],
    });
    TestBed.overrideComponent(DuplicatesComponent, {
      // Child components import MatSnackBarModule, which would win over the TestBed provider.
      set: { template: '', providers: [{ provide: MatSnackBar, useValue: snackBar }] },
    });
    return TestBed.createComponent(DuplicatesComponent).componentInstance;
  }

  beforeEach(() => {
    client = {
      getLookalikes: vi.fn(() => of(page())),
      keepLookalikes: vi.fn(() =>
        of({ kept_id: 'a1', trashed: 2, albums_merged: 1, sources_merged: 0, favorite_merged: false }),
      ),
      ignoreLookalikes: vi.fn(() => of({ processed: 1, skipped: 0 })),
      createStack: vi.fn(() => of({ cover_id: 'b1', items: [media('b1'), media('b2')] })),
    };
    snackBar.open.mockClear();
  });

  it('loads groups and pre-selects the suggested copy to keep', () => {
    const component = create();
    expect(client.getLookalikes).toHaveBeenCalledWith(0, 12);
    expect(component.groups().length).toBe(2);
    expect(component.pendingFingerprints()).toBe(3);
    const [group] = component.groups();
    expect(component.keptCount(group)).toBe(1);
    expect(component.trashCount(group)).toBe(2);
    expect(component.isKept(group, group.items[0])).toBe(true);
  });

  it('keeps the ticked copies and trashes the rest', () => {
    const component = create();
    const [group] = component.groups();
    component.toggleKeep(group, group.items[2]);
    component.keepSelected(group);
    expect(client.keepLookalikes).toHaveBeenCalledWith(['a1', 'a3'], ['a2']);
    expect(component.groups().map((g) => g.key)).toEqual(['b']);
    expect(snackBar.open.mock.calls[0][0]).toContain('Carried over: 1 album');
  });

  it('stacks a group under the first kept item and can mark groups as different', () => {
    const component = create();
    const groupB = component.groups()[1];
    component.stack(groupB);
    expect(client.createStack).toHaveBeenCalledWith('b1', ['b1', 'b2']);

    const groupA = component.groups()[0];
    component.notDuplicates(groupA);
    expect(client.ignoreLookalikes).toHaveBeenCalledWith(['a1', 'a2', 'a3']);
  });

  it('does nothing when every copy is kept', () => {
    const component = create();
    const [group] = component.groups();
    component.toggleKeep(group, group.items[1]);
    component.toggleKeep(group, group.items[2]);
    component.keepSelected(group);
    expect(client.keepLookalikes).not.toHaveBeenCalled();
  });

  it('keeps "load more" available after groups were resolved', () => {
    // Like the backend: a resolved group is gone from the next response.
    let left = Array.from({ length: 30 }, (_, i) => ({
      key: `g${i}`,
      items: [media(`g${i}a`), media(`g${i}b`)],
      suggested_keep_id: `g${i}a`,
      same_dimensions: true,
      max_distance: 0,
    }));
    client.getLookalikes.mockImplementation((offset: number, limit: number) =>
      of({ ...page(), total_groups: left.length, offset, groups: left.slice(offset, offset + limit) }),
    );
    client.keepLookalikes.mockImplementation((keep: string[]) => {
      left = left.filter((group) => group.items[0].id !== keep[0]);
      return of({ kept_id: keep[0], trashed: 1, albums_merged: 0, sources_merged: 0, favorite_merged: false });
    });

    const component = create();
    for (let i = 0; i < 8; i++) {
      component.keepSelected(component.groups()[0]);
    }
    component.load();
    expect(component.hasMore()).toBe(true);

    while (component.hasMore()) {
      component.load();
    }
    expect(component.groups().map((group) => group.key)).toEqual(left.map((group) => group.key));
  });
});
