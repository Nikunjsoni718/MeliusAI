// Set PGLITE_MODULE_PATH to an existing PGlite module; this test uses no remote database.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const { PGlite } = await import(process.env.PGLITE_MODULE_PATH ? pathToFileURL(process.env.PGLITE_MODULE_PATH).href : '@electric-sql/pglite');
const db = new PGlite();
const uid = '00000000-0000-0000-0000-000000000001';
const stranger = '00000000-0000-0000-0000-000000000002';
const folder = '00000000-0000-0000-0000-000000000003';
const event = '00000000-0000-0000-0000-000000000004';
const state = '00000000-0000-0000-0000-000000000005';
const diff = '00000000-0000-0000-0000-000000000006';
const oldFolder = '00000000-0000-0000-0000-000000000008';
const oldState = '00000000-0000-0000-0000-000000000009';
const oldDiff = '00000000-0000-0000-0000-000000000010';
const base = 'a'.repeat(40), head = 'b'.repeat(40);
try {
  await db.exec(`
    create role anon; create role authenticated; create role service_role bypassrls;
    create schema auth;
    create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
    create function auth.role() returns text language sql stable as $$ select current_setting('request.jwt.claim.role', true) $$;
    grant usage on schema auth, public to anon, authenticated, service_role;
    create table public.profiles(id uuid primary key);
    create table public.project_folders(id uuid primary key, user_id uuid references profiles(id), score integer, evaluation_score integer,
      score_delta integer, delta_summary text, executive_summary text, audit_summary jsonb, pros text[], cons text[], recommendations text[], audit_findings jsonb, has_been_audited boolean);
    insert into profiles values ('${uid}'), ('${stranger}');
    insert into project_folders(id,user_id,score,evaluation_score,has_been_audited) values ('${folder}','${uid}',70,70,true);
  `);
  await db.exec(await readFile(new URL('../supabase/migrations/202609050001_workspace_cumulative_diffs.sql', import.meta.url), 'utf8'));
  await db.query('insert into project_folders(id,user_id,score,evaluation_score,has_been_audited) values($1,$2,75,75,true)', [oldFolder, uid]);
  await db.query('insert into workspace_repository_states(id,workspace_id,user_id,repository,branch,last_verified_commit_sha) values($1,$2,$3,$4,$5,$6)', [oldState, oldFolder, uid, 'owner/old', 'main', base]);
  await db.query("insert into workspace_diffs(id,repository_state_id,baseline_version,base_sha,head_sha,audit_kind,total_insertions,total_deletions,files,status,audit_report,verified_at) values($1,$2,0,$3,$4,'baseline',0,0,'[]','verified',$5,'2026-01-01T00:00:00Z')", [oldDiff, oldState, base, head, { score: 75 }]);
  await db.exec(await readFile(new URL('../supabase/migrations/202612230001_repository_score_history.sql', import.meta.url), 'utf8'));
  let rows = (await db.query('select score,audit_at from repository_score_history where folder_id=$1', [folder])).rows;
  assert.deepEqual(rows, [{ score: 70, audit_at: null }], 'legacy score is undated');
  assert.equal((await db.query('select score from repository_score_history where event_key=$1', [`diff:${oldDiff}`])).rows[0].score, 75, 'verified repository history is backfilled');

  const payload = { score: 85, evaluation_score: 85, delta_summary: 'done', executive_summary: 'summary', audit_summary: 'summary', pros: [], cons: [], recommendations: [], audit_findings: {} };
  await db.exec(`set request.jwt.claim.sub = '${uid}'; set request.jwt.claim.role = 'authenticated';`);
  const commit = () => db.query('select public.commit_repository_audit($1,$2,$3,$4)', [folder, uid, payload, event]);
  await commit();
  await commit();
  rows = (await db.query('select score,audit_at from repository_score_history where folder_id=$1 order by recorded_at, id', [folder])).rows;
  assert.equal(rows.length, 2, 'full-audit retries are idempotent');
  assert.equal(rows.filter((r) => r.score === 85 && r.audit_at).length, 1);
  await assert.rejects(() => db.query('select public.commit_repository_audit($1,$2,$3,$4)', [folder, stranger, payload, event]), /NOT_AUTHORIZED/);

  await db.exec(`create function public.reject_history() returns trigger language plpgsql as $$ begin raise exception 'HISTORY_FAILED'; end $$;
    create trigger reject_history before insert on repository_score_history for each row execute function public.reject_history();`);
  await assert.rejects(() => db.query('select public.commit_repository_audit($1,$2,$3,$4)', [folder, uid, { ...payload, score: 90, evaluation_score: 90 }, '00000000-0000-0000-0000-000000000007']), /HISTORY_FAILED/);
  assert.equal((await db.query('select evaluation_score from project_folders where id=$1', [folder])).rows[0].evaluation_score, 85, 'history failure rolls back the score');
  await db.exec('drop trigger reject_history on repository_score_history');

  await db.query('insert into workspace_repository_states(id,workspace_id,user_id,repository,branch,last_verified_commit_sha) values($1,$2,$3,$4,$5,$6)', [state, folder, uid, 'owner/repo', 'main', base]);
  await db.query('insert into workspace_diffs(id,repository_state_id,baseline_version,base_sha,head_sha,audit_kind,total_insertions,total_deletions,files) values($1,$2,0,$3,$4,$5,1,0,$6)', [diff, state, base, head, 'incremental', [{ path: 'a.ts' }]]);
  const report = { score: 88, pros: [], cons: [], recommendations: [], finding_impacts: {}, executive_summary: 'Updated "auth" path.\nIt\'s ready.', delta_summary: 'done', engine_version: 'repository-audit-v2.2.3' };
  const readSummaries = async () => (await db.query(
    'select executive_summary, audit_summary, jsonb_typeof(audit_summary) as kind from project_folders where id=$1', [folder])).rows[0];
  // The original finalizer extracted text with ->> even when the live column was JSONB.
  await assert.rejects(() => db.query('select public.finalize_verified_audit($1,$2,0,$3)', [diff, uid, report]),
    (error) => error.code === '42804' && error.message.includes('audit_summary'));
  const repair = await readFile(new URL('../supabase/migrations/202612240001_finalize_verified_audit_summary.sql', import.meta.url), 'utf8');
  await db.exec(repair);
  await db.exec(repair);
  await db.exec('create trigger reject_history before insert on repository_score_history for each row execute function public.reject_history()');
  await assert.rejects(() => db.query('select public.finalize_verified_audit($1,$2,0,$3)', [diff, uid, report]), /HISTORY_FAILED/);
  assert.equal((await db.query('select evaluation_score from project_folders where id=$1', [folder])).rows[0].evaluation_score, 85, 'tracked audit rolls back with its history');
  assert.equal((await db.query('select status from workspace_diffs where id=$1', [diff])).rows[0].status, 'pending');
  await db.exec('drop trigger reject_history on repository_score_history');
  await db.query('select public.finalize_verified_audit($1,$2,0,$3)', [diff, uid, report]);
  await db.query('select public.finalize_verified_audit($1,$2,0,$3)', [diff, uid, report]);
  assert.equal((await db.query("select count(*)::int as n from repository_score_history where event_key=$1", [`diff:${diff}`])).rows[0].n, 1, 'diff retries produce one event');
  assert.equal((await db.query('select score from project_folders where id=$1', [folder])).rows[0].score, 88);
  assert.deepEqual(await readSummaries(), {
    executive_summary: report.executive_summary, audit_summary: report.executive_summary, kind: 'string',
  }, 'ordinary summary text persists without extra quoting');
  const emptyDiff = '00000000-0000-0000-0000-000000000011';
  await db.query("insert into workspace_diffs(id,repository_state_id,baseline_version,base_sha,head_sha,audit_kind,total_insertions,total_deletions,files) values($1,$2,1,$3,$4,'incremental',0,0,'[]')", [emptyDiff, state, head, 'c'.repeat(40)]);
  const structured = { overview: 'Reviewed', evidence: [{ file: 'server.js', verified: true }] };
  await db.query('select public.finalize_verified_audit($1,$2,1,$3)', [emptyDiff, uid, { ...report, audit_summary: structured }]);
  assert.deepEqual(await readSummaries(), {
    executive_summary: report.executive_summary, audit_summary: structured, kind: 'object',
  }, 'explicit structured summaries retain their JSON shape');
  assert.equal((await db.query('select count(*)::int as n from repository_score_history where event_key=$1', [`diff:${emptyDiff}`])).rows[0].n, 0, 'empty incremental changes do not create audit points');
  const sameHead = 'c'.repeat(40);
  const saved = await db.query("select public.save_workspace_diff($1,$2,2,$3,$3,$4,'baseline') as diff",
    [state, uid, sameHead, { files: [], total_insertions: 0, total_deletions: 0 }]);
  const refresh = saved.rows[0].diff.id;
  await db.query("select public.mark_workspace_diff_failed($1,$2,'DIFF_PERSISTENCE_FAILED')", [refresh, uid]);
  const retry = await db.query("select public.save_workspace_diff($1,$2,2,$3,$3,$4,'baseline') as diff",
    [state, uid, sameHead, { files: [], total_insertions: 0, total_deletions: 0 }]);
  assert.equal(retry.rows[0].diff.id, refresh, 'a failed refresh reuses its diff');
  const useInput = process.argv.includes('--refresh-report');
  let v2Report = { ...report, score: 75, engine_version: 'repository-audit-v2.2.4' };
  if (useInput) {
    let input = '';
    for await (const chunk of process.stdin) input += chunk;
    v2Report = JSON.parse(input);
  }
  const finalized = await db.query('select public.finalize_verified_audit($1,$2,2,$3) as report', [refresh, uid, v2Report]);
  await db.query('select public.finalize_verified_audit($1,$2,2,$3)', [refresh, uid, v2Report]);
  assert.equal((await db.query('select count(*)::int as n from repository_score_history where event_key=$1', [`diff:${refresh}`])).rows[0].n, 1, 'same-head engine refresh records one event');
  const persisted = (await db.query('select previous_verified_report, last_verified_commit_sha from workspace_repository_states where id=$1', [state])).rows[0];
  assert.deepEqual(persisted.previous_verified_report, v2Report);
  assert.equal(persisted.previous_verified_report.engine_version, 'repository-audit-v2.2.4');
  assert.equal(persisted.last_verified_commit_sha, sameHead);
  assert.deepEqual(await readSummaries(), {
    executive_summary: v2Report.executive_summary, audit_summary: v2Report.executive_summary, kind: 'string',
  }, 'the production refresh payload falls back to the executive summary');
  assert.equal((await db.query('select status from workspace_diffs where id=$1', [refresh])).rows[0].status, 'verified');
  await db.exec(`set role authenticated; set request.jwt.claim.sub = '${stranger}';`);
  assert.equal((await db.query('select count(*)::int as n from repository_score_history')).rows[0].n, 0, 'RLS hides other users history');
  console.log(useInput ? JSON.stringify(finalized.rows[0].report) : 'Repository score history migration checks passed');
} finally { await db.close(); }
