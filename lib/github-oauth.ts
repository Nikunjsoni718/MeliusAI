export const GITHUB_OAUTH_SCOPES = 'repo read:user user:email offline_access';

/**
 * Keep Supabase OAuth callbacks on the same browser origin in every
 * environment. The server callback validates the relative destination before
 * it exchanges the PKCE code and persists GitHub credentials.
 */
export function getGitHubOAuthCallbackUrl(nextPath?: string) {
  const callbackUrl = new URL('/auth/callback', window.location.origin);

  if (nextPath) {
    callbackUrl.searchParams.set('next', nextPath);
  }

  return callbackUrl.toString();
}
