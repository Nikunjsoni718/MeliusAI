import { notFound } from 'next/navigation';
import { cookies } from 'next/headers';

import { ProfileDashboard } from '@/components/dashboard/profile-dashboard';
import { WorkspaceDataHydration } from '@/components/providers/workspace-data-hydration';
import { loadServerSpectatorProfile } from '@/lib/server/spectate-profile';
import { loadWorkspaceBootstrap } from '@/lib/server/workspace-bootstrap';
import { workspaceCacheKeys } from '@/lib/workspace-cache';

export const dynamic = 'force-dynamic';

export default async function ProfilePage({ params }: { params: Promise<{ username: string }> }) {
  const { username: encodedUsername } = await params;
  let username = '';

  try {
    username = decodeURIComponent(encodedUsername).trim().replace(/^@+/, '');
  } catch {
    notFound();
  }

  const bootstrap = await loadWorkspaceBootstrap();
  const result = username
    ? await loadServerSpectatorProfile(username, bootstrap.accessToken)
    : { kind: 'not-found' as const };

  // A missing or unavailable response can be caused by an unhydrated OAuth
  // session or a transient upstream failure. Let the client resolve auth and
  // retry instead of rendering an unrecoverable server-only fallback.
  if (!username) notFound();
  if (result.kind === 'not-found' && !bootstrap.viewer.user) {
    const authCookiePresent = (await cookies()).getAll().some(({ name, value }) =>
      name.startsWith('sb-') && name.includes('-auth-token') && Boolean(value)
    );
    // Preserve the normal public 404 for requests with no Supabase session to
    // hydrate. A request carrying an auth cookie gets the client recovery path.
    if (!authCookiePresent) notFound();
  }

  const viewerId = bootstrap.viewer.user?.id ?? null;
  const initialPayload = result.kind === 'success' ? result.payload : null;

  return (
    <WorkspaceDataHydration
      entries={
        initialPayload
          ? [
              {
                key: workspaceCacheKeys.spectatorProfile(username, viewerId),
                value: initialPayload,
              },
            ]
          : []
      }
    >
      <ProfileDashboard
        insideWorkspaceShell
        initialSpectatorProfile={initialPayload}
        profileUsername={username}
      />
    </WorkspaceDataHydration>
  );
}
