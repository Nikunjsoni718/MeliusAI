begin;

create table public.repository_score_history (
  id uuid primary key default gen_random_uuid(),
  folder_id uuid not null references public.project_folders(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade,
  score integer not null check (score between 0 and 98),
  audit_at timestamptz,
  recorded_at timestamptz not null default now(),
  event_key text not null,
  unique (folder_id, event_key)
);
create index repository_score_history_time_idx on public.repository_score_history(folder_id, audit_at, id);
alter table public.repository_score_history enable row level security;
revoke all on public.repository_score_history from public, anon, authenticated;
grant select on public.repository_score_history to authenticated;
grant all on public.repository_score_history to service_role;
create policy "Owners read repository score history" on public.repository_score_history
  for select to authenticated using (user_id = auth.uid());

-- Only verified folder-level reports are evidence of previous repository audits.
insert into public.repository_score_history(folder_id, user_id, score, audit_at, event_key)
select s.workspace_id, s.user_id, least(98, greatest(0, (d.audit_report->>'score')::integer)),
       d.verified_at, 'diff:' || d.id::text
from public.workspace_diffs d
join public.workspace_repository_states s on s.id = d.repository_state_id
where d.status = 'verified' and d.verified_at is not null
  and (d.audit_kind = 'baseline' or jsonb_array_length(d.files) > 0)
  and jsonb_typeof(d.audit_report->'score') = 'number'
  and case when (d.audit_report->>'score') ~ '^[0-9]{1,3}$'
    then (d.audit_report->>'score')::integer between 0 and 100 else false end
on conflict (folder_id, event_key) do nothing;

insert into public.repository_score_history(folder_id, user_id, score, audit_at, event_key)
select f.id, f.user_id, least(98, greatest(0, coalesce(f.evaluation_score, f.score)::integer)), null, 'legacy-baseline'
from public.project_folders f
where f.has_been_audited is true and coalesce(f.evaluation_score, f.score) is not null
  and not exists (select 1 from public.repository_score_history h where h.folder_id = f.id)
on conflict (folder_id, event_key) do nothing;

-- This trigger runs inside the existing verified-diff finalization transaction.
-- It deliberately ignores sync-only empty incremental diffs and verified retries.
create function public.record_verified_repository_score() returns trigger
language plpgsql security definer set search_path = '' as $$
declare state_row public.workspace_repository_states;
begin
  if new.status = 'verified' and old.status is distinct from 'verified'
     and (new.audit_kind = 'baseline' or jsonb_array_length(new.files) > 0) then
    select * into strict state_row from public.workspace_repository_states where id = new.repository_state_id;
    insert into public.repository_score_history(folder_id, user_id, score, audit_at, event_key)
    values (state_row.workspace_id, state_row.user_id, (new.audit_report->>'score')::integer,
            new.verified_at, 'diff:' || new.id::text)
    on conflict (folder_id, event_key) do nothing;
  end if;
  return new;
end $$;
create trigger record_verified_repository_score after update on public.workspace_diffs
for each row execute function public.record_verified_repository_score();

-- Full audits without a GitHub diff commit the report and history atomically.
create function public.commit_repository_audit(p_folder_id uuid, p_user_id uuid, p_payload jsonb, p_event_id uuid)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare folder public.project_folders; projection public.project_folders; score_value integer;
begin
  if auth.role() is distinct from 'service_role' and auth.uid() is distinct from p_user_id then
    raise exception 'NOT_AUTHORIZED';
  end if;
  select * into folder from public.project_folders
    where id = p_folder_id and user_id = p_user_id for update;
  if not found then raise exception 'WORKSPACE_NOT_FOUND'; end if;
  if jsonb_typeof(p_payload->'evaluation_score') is distinct from 'number' then
    raise exception 'INVALID_SCORE';
  end if;
  score_value := (p_payload->>'evaluation_score')::integer;
  if score_value < 0 or score_value > 98 then raise exception 'INVALID_SCORE'; end if;
  if exists (select 1 from public.repository_score_history where folder_id = p_folder_id and event_key = 'full:' || p_event_id::text) then
    return p_payload;
  end if;
  if folder.has_been_audited is true and coalesce(folder.evaluation_score, folder.score) is not null
     and not exists (select 1 from public.repository_score_history where folder_id = p_folder_id) then
    insert into public.repository_score_history(folder_id, user_id, score, event_key)
    values (p_folder_id, p_user_id, least(98, greatest(0, coalesce(folder.evaluation_score, folder.score)::integer)), 'legacy-baseline');
  end if;
  projection := jsonb_populate_record(null::public.project_folders, p_payload);
  update public.project_folders set score = score_value, evaluation_score = score_value,
    delta_summary = projection.delta_summary, executive_summary = projection.executive_summary,
    audit_summary = projection.audit_summary, pros = projection.pros, cons = projection.cons,
    recommendations = projection.recommendations, audit_findings = projection.audit_findings,
    has_been_audited = true where id = p_folder_id and user_id = p_user_id;
  insert into public.repository_score_history(folder_id, user_id, score, audit_at, event_key)
    values (p_folder_id, p_user_id, score_value, now(), 'full:' || p_event_id::text);
  return p_payload;
end $$;
revoke all on function public.commit_repository_audit(uuid, uuid, jsonb, uuid) from public, anon;
grant execute on function public.commit_repository_audit(uuid, uuid, jsonb, uuid) to authenticated, service_role;

-- Keep the folder projection and its score consistent with the tracked event.
create or replace function public.finalize_verified_audit(
  p_diff_id uuid,
  p_user_id uuid,
  p_expected_version bigint,
  p_report jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  s public.workspace_repository_states;
  d public.workspace_diffs;
  score_value integer;
  projection public.project_folders;
  previous_folder public.project_folders;
begin
  select s0.* into s
  from public.workspace_repository_states s0
  join public.workspace_diffs d0 on d0.repository_state_id = s0.id
  where d0.id = p_diff_id and s0.user_id = p_user_id
  for update of s0;

  if not found or not exists (
    select 1
    from public.project_folders
    where id = s.workspace_id and user_id = p_user_id
  ) then
    raise exception 'WORKSPACE_NOT_FOUND';
  end if;

  select * into strict d
  from public.workspace_diffs
  where id = p_diff_id
  for update;

  if d.status = 'verified' then
    if s.baseline_version <> d.baseline_version + 1
       or s.last_verified_commit_sha <> d.head_sha then
      raise exception 'VERIFY_CONFLICT';
    end if;
    return d.audit_report;
  end if;

  if d.baseline_version <> p_expected_version
     or s.baseline_version <> p_expected_version
     or s.last_verified_commit_sha <> d.base_sha then
    raise exception 'VERIFY_CONFLICT';
  end if;

  if jsonb_typeof(p_report) is distinct from 'object'
     or jsonb_typeof(p_report->'score') is distinct from 'number'
     or jsonb_typeof(p_report->'pros') is distinct from 'array'
     or jsonb_typeof(p_report->'cons') is distinct from 'array'
     or jsonb_typeof(p_report->'recommendations') is distinct from 'array'
     or jsonb_typeof(p_report->'finding_impacts') is distinct from 'object'
     or jsonb_typeof(p_report->'executive_summary') is distinct from 'string'
     or jsonb_typeof(p_report->'delta_summary') is distinct from 'string'
     or p_report ? 'score_delta'
     or p_report ? 'scoreDelta' then
    raise exception 'INVALID_DIFF';
  end if;

  score_value := (p_report->>'score')::integer;
  if score_value < 15 or score_value > 98 then
    raise exception 'INVALID_DIFF';
  end if;

  select * into strict previous_folder from public.project_folders
    where id = s.workspace_id and user_id = p_user_id for update;
  if previous_folder.has_been_audited is true and coalesce(previous_folder.evaluation_score, previous_folder.score) is not null
     and not exists (select 1 from public.repository_score_history where folder_id = s.workspace_id) then
    insert into public.repository_score_history(folder_id, user_id, score, event_key)
    values (s.workspace_id, p_user_id, least(98, greatest(0, coalesce(previous_folder.evaluation_score, previous_folder.score)::integer)), 'legacy-baseline');
  end if;

  projection := jsonb_populate_record(null::public.project_folders, p_report);

  update public.project_folders
    set score = score_value,
        evaluation_score = score_value,
        score_delta = null,
        delta_summary = p_report->>'delta_summary',
        executive_summary = p_report->>'executive_summary',
        audit_summary = p_report->>'executive_summary',
        pros = projection.pros,
        cons = projection.cons,
        recommendations = projection.recommendations,
        audit_findings = p_report->'finding_impacts',
        has_been_audited = true
    where id = s.workspace_id and user_id = p_user_id;

  if not found then
    raise exception 'WORKSPACE_NOT_FOUND';
  end if;

  update public.workspace_diffs
    set audit_report = p_report,
        status = 'verified',
        error_code = null,
        verified_at = now(),
        updated_at = now()
    where id = d.id;

  update public.workspace_repository_states
    set last_verified_commit_sha = d.head_sha,
        baseline_version = baseline_version + 1,
        previous_verified_report = p_report,
        verified_at = now(),
        updated_at = now()
    where id = s.id;

  return p_report;
end;
$$;


commit;
