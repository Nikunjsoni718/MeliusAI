import { redirect } from 'next/navigation';

import { getAuthenticatedDestination } from '@/lib/auth-session-routing';
import { createSupabaseServerClient, hasSupabaseServerEnv } from '@/lib/supabase/server';

export default async function ProfileRedirectPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  if (!hasSupabaseServerEnv()) {
    redirect('/auth/login');
  }

  const supabase = await createSupabaseServerClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();

  if (!user) {
    redirect('/auth/login');
  }

  const callbackParams = await searchParams;
  const destination = new URL(getAuthenticatedDestination(user), 'https://meliusai.internal');

  for (const parameter of ['error', 'error_code', 'error_description']) {
    const value = callbackParams[parameter];
    if (typeof value === 'string' && value) {
      destination.searchParams.set(parameter, value);
    }
  }

  redirect(`${destination.pathname}${destination.search}`);
}
