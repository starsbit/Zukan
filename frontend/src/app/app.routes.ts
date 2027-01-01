import { Routes, UrlMatcher } from '@angular/router';
import { authGuard } from './guards/auth.guard';
import { noDemoGuard } from './guards/no-demo.guard';
import { guestGuard } from './guards/guest.guard';

const loadMediaInspectorPage = () =>
  import('./pages/media-inspector/media-inspector-page.component').then(
    (m) => m.MediaInspectorPageComponent,
  );

const mediaDetailChildren: Routes = [
  {
    path: 'media/:mediaId',
    loadComponent: loadMediaInspectorPage,
  },
];

export const galleryMatcher: UrlMatcher = (segments) => {
  if (segments.length === 0) {
    return { consumed: [] };
  }
  return segments[0]?.path === 'gallery' ? { consumed: segments.slice(0, 1) } : null;
};

export const routes: Routes = [
  {
    path: 'login',
    loadComponent: () =>
      import('./pages/login-page/login-page.component').then((m) => m.LoginPageComponent),
    canActivate: [guestGuard],
  },
  {
    path: 'browse',
    redirectTo: 'gallery',
    pathMatch: 'full',
  },
  {
    path: 'media/:mediaId',
    loadComponent: loadMediaInspectorPage,
    canActivate: [authGuard],
  },
  {
    matcher: galleryMatcher,
    loadComponent: () =>
      import('./pages/gallery/gallery.component').then((m) => m.GalleryComponent),
    canActivate: [authGuard],
    children: mediaDetailChildren,
  },
  {
    path: 'admin',
    loadComponent: () =>
      import('./pages/admin-dashboard/admin-dashboard-page.component').then(
        (m) => m.AdminDashboardPageComponent,
      ),
    canActivate: [authGuard, noDemoGuard],
  },
  {
    path: 'album/:albumId',
    loadComponent: () =>
      import('./pages/album-detail/album-detail.component').then((m) => m.AlbumDetailComponent),
    canActivate: [authGuard],
    children: mediaDetailChildren,
  },
  {
    path: 'album',
    loadComponent: () => import('./pages/album/album.component').then((m) => m.AlbumComponent),
    canActivate: [authGuard],
  },
  {
    path: 'favorites',
    loadComponent: () =>
      import('./pages/favorites/favorites.component').then((m) => m.FavoritesComponent),
    canActivate: [authGuard],
    children: mediaDetailChildren,
  },
  {
    path: 'tags',
    loadComponent: () =>
      import('./pages/metadata-manager/metadata-manager-page.component').then(
        (m) => m.MetadataManagerPageComponent,
      ),
    canActivate: [authGuard],
  },
  {
    path: 'duplicates',
    loadComponent: () =>
      import('./pages/duplicates/duplicates.component').then((m) => m.DuplicatesComponent),
    canActivate: [authGuard],
    children: mediaDetailChildren,
  },
  {
    path: 'trash',
    loadComponent: () => import('./pages/trash/trash.component').then((m) => m.TrashComponent),
    canActivate: [authGuard],
    children: mediaDetailChildren,
  },
  {
    path: '**',
    redirectTo: '',
  },
];
