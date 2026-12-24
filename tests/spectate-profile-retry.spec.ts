import { expect, test } from '@playwright/test';
import { fetchSpectateProfileWithRetry } from '../lib/spectate-profile';

test.describe.configure({ mode: 'serial' });
const originalFetch = globalThis.fetch;

test.afterEach(() => { globalThis.fetch = originalFetch; });

test('retries a transient upstream failure and returns the profile', async () => {
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    return new Response('{}', { status: calls === 1 ? 503 : 200 });
  };
  const response = await fetchSpectateProfileWithRetry('developer', { accessToken: null });
  expect(response.status).toBe(200);
  expect(calls).toBe(2);
});

test('re-reads a rotated session after an unauthorized response', async () => {
  const tokens: Array<string | null> = [];
  globalThis.fetch = async (_input, init) => {
    tokens.push(new Headers(init?.headers).get('Authorization'));
    return new Response('{}', { status: tokens.length === 1 ? 401 : 200 });
  };
  const supabase = { auth: { getSession: async () => ({ data: { session: { access_token: 'new-token' } }, error: null }) } };
  const response = await fetchSpectateProfileWithRetry('developer', { accessToken: 'old-token', supabase });
  expect(response.status).toBe(200);
  expect(tokens).toEqual(['Bearer old-token', 'Bearer new-token']);
});

test('retries a newly authenticated missing profile but not a public 404', async () => {
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    return new Response('{}', { status: calls === 1 ? 404 : 200 });
  };
  const supabase = { auth: { getSession: async () => ({ data: { session: { access_token: 'token' } }, error: null }) } };
  expect((await fetchSpectateProfileWithRetry('developer', { accessToken: 'token', supabase })).status).toBe(200);
  expect(calls).toBe(2);
  calls = 0;
  expect((await fetchSpectateProfileWithRetry('missing', { accessToken: null })).status).toBe(404);
  expect(calls).toBe(1);
});

test('stops after three failed requests', async () => {
  let calls = 0;
  globalThis.fetch = async () => { calls += 1; throw new Error('network unavailable'); };
  await expect(fetchSpectateProfileWithRetry('developer', { accessToken: null })).rejects.toThrow('network unavailable');
  expect(calls).toBe(3);
});
