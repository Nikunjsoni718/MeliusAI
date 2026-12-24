'use client';

import { useEffect, useMemo, useState } from 'react';
import { PROFILE_SPECTATOR_BASE_URL } from '@/lib/spectate-profile-shared';
import { createSupabaseBrowserClient, hasSupabaseBrowserEnv } from '@/lib/supabase/client';

type Point = { id: string; score: number; audit_at: string };
type Baseline = { id: string; score: number; audit_at: null };
type History = { points: Point[]; baseline: Baseline | null };
type Period = 1 | 7 | 28;
const DAY = 24 * 60 * 60 * 1000;

export function ScoreTrajectory({ folderId, revision, isOwner, onViewFindings }: {
  folderId: string;
  revision: string;
  isOwner: boolean;
  onViewFindings?: () => void;
}) {
  const [period, setPeriod] = useState<Period>(28);
  const [history, setHistory] = useState<History | null>(null);
  const [error, setError] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      setHistory(null);
      setError(false);
      try {
        let token: string | undefined;
        if (hasSupabaseBrowserEnv()) {
          const { data } = await createSupabaseBrowserClient().auth.getSession();
          token = data.session?.access_token;
        }
        const response = await fetch(`${PROFILE_SPECTATOR_BASE_URL}/api/repository-score-history/${encodeURIComponent(folderId)}`, {
          cache: 'no-store', signal: controller.signal,
          headers: token ? { Authorization: `Bearer ${token}` } : undefined,
        });
        if (!response.ok) throw new Error('Unable to load score history');
        const data = await response.json() as History;
        if (!controller.signal.aborted) {
          setHistory(data);
          setNow(Date.now());
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      }
    }
    void load();
    return () => controller.abort();
  }, [folderId, revision]);

  const chart = useMemo(() => {
    const start = now - period * DAY;
    const points = (history?.points ?? []).filter((point) =>
      Number.isFinite(Date.parse(point.audit_at)) && Number.isFinite(point.score)
    ).sort((a, b) => Date.parse(a.audit_at) - Date.parse(b.audit_at) || a.id.localeCompare(b.id));
    const prior = points.filter((point) => Date.parse(point.audit_at) < start).at(-1);
    const visible = points.filter((point) => Date.parse(point.audit_at) >= start && Date.parse(point.audit_at) <= now);
    const first = prior ?? visible[0];
    const last = visible.at(-1);
    const delta = last && first && last.id !== first.id ? last.score - first.score : null;
    const scores = visible.length ? visible.map((point) => point.score) : prior ? [prior.score] : [];
    const low = scores.length ? Math.max(0, Math.min(...scores) - 5) : 0;
    const high = scores.length ? Math.min(100, Math.max(...scores) + 5) : 100;
    const x = (time: number) => 42 + ((time - start) / (period * DAY)) * 534;
    const y = (score: number) => 170 - ((score - low) / (high - low || 1)) * 140;
    return { start, prior, visible, delta, low, high, x, y };
  }, [history, now, period]);

  const line = chart.visible.map((point, index) => `${index ? 'L' : 'M'} ${chart.x(Date.parse(point.audit_at))} ${chart.y(point.score)}`).join(' ');
  const selectedPoint = chart.visible.find((point) => point.id === selected);
  const selectedIndex = chart.visible.findIndex((point) => point.id === selected);
  const previous = selectedIndex > 0 ? chart.visible[selectedIndex - 1] : chart.prior;

  return (
    <section className="mt-6 min-w-0 rounded-xl border border-slate-800 bg-slate-950/80 p-4 sm:p-6" aria-label="Score Trajectory">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">Score Trajectory</h3>
          <p className="mt-1 text-xs text-slate-400">Engineering progress across repository audits</p>
        </div>
        <div className="inline-flex rounded-full border border-slate-700 bg-slate-900 p-1" aria-label="Trajectory period">
          {([1, 7, 28] as const).map((value) => (
            <button key={value} type="button" aria-pressed={period === value}
              onClick={() => { setPeriod(value); setSelected(null); setNow(Date.now()); }}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition ${period === value ? 'bg-cyan-500/15 text-cyan-300' : 'text-slate-400 hover:text-cyan-200'}`}>
              {value === 1 ? '24hrs' : `${value} days`}
            </button>
          ))}
        </div>
      </div>
      {error ? <p className="mt-8 text-sm text-slate-400" role="status">Score history could not be loaded. Please try again later.</p> : !history ?
        <p className="mt-8 text-sm text-slate-400" role="status">Loading score history...</p> : (
          <>
            <p className="mt-5 text-xs text-slate-400">Period change <span className="ml-1 font-semibold text-cyan-300">{chart.delta === null ? '—' : `${chart.delta > 0 ? '+' : ''}${chart.delta} pts`}</span></p>
            {(chart.visible.length > 0 || chart.prior) ? (
              <div className="relative mt-2 w-full min-w-0">
                <svg viewBox="0 0 600 200" className="block h-auto w-full overflow-visible" role="group" aria-label="Repository audit scores over time">
                  <defs><linearGradient id={`trajectory-gradient-${folderId}`} x1="0" x2="0" y1="0" y2="1"><stop stopColor="#22d3ee" stopOpacity="0.22" /><stop offset="1" stopColor="#22d3ee" stopOpacity="0" /></linearGradient></defs>
                  {[0, 0.5, 1].map((fraction) => {
                    const gridY = 30 + fraction * 140;
                    return <g key={fraction}><line x1="42" x2="576" y1={gridY} y2={gridY} stroke="#94a3b8" strokeOpacity="0.10" /><text x="35" y={gridY + 4} textAnchor="end" fill="#64748b" fontSize="10">{Math.round(chart.high - fraction * (chart.high - chart.low))}</text></g>;
                  })}
                  {chart.visible.length > 1 && <path d={`${line} L ${chart.x(Date.parse(chart.visible[chart.visible.length - 1].audit_at))} 170 L ${chart.x(Date.parse(chart.visible[0].audit_at))} 170 Z`} fill={`url(#trajectory-gradient-${folderId})`} />}
                  {chart.visible.length > 1 && <path d={line} fill="none" stroke="#22d3ee" strokeWidth="2.5" strokeLinejoin="round" />}
                  {chart.visible.length === 1 && <line x1="42" x2="576" y1={chart.y(chart.visible[0].score)} y2={chart.y(chart.visible[0].score)} stroke="#22d3ee" strokeOpacity="0.18" strokeDasharray="4 5" />}
                  {chart.visible.length === 0 && chart.prior && <line x1="42" x2="576" y1={chart.y(chart.prior.score)} y2={chart.y(chart.prior.score)} stroke="#22d3ee" strokeOpacity="0.7" strokeDasharray="5 5" />}
                  {chart.visible.map((point) => <circle key={point.id} cx={chart.x(Date.parse(point.audit_at))} cy={chart.y(point.score)} r="5" fill="#22d3ee" stroke="#082f49" strokeWidth="2" tabIndex={0} role="button" aria-label={`${point.score} out of 100, ${new Date(point.audit_at).toLocaleString()}`} onFocus={() => setSelected(point.id)} onBlur={() => setSelected(null)} onMouseEnter={() => setSelected(point.id)} onMouseLeave={() => setSelected(null)} onClick={() => setSelected(point.id)} onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelected(point.id); } }} className="cursor-pointer outline-none drop-shadow-[0_0_5px_rgba(34,211,238,0.6)] focus:stroke-white" />)}
                  <text x="42" y="193" fill="#64748b" fontSize="10">{period === 1 ? new Date(chart.start).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }) : new Date(chart.start).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}</text><text x="576" y="193" textAnchor="end" fill="#64748b" fontSize="10">Now</text>
                </svg>
                {selectedPoint && <div className="mt-2 inline-block rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-200" role="status"><strong className="text-cyan-300">{selectedPoint.score}/100</strong> · {new Date(selectedPoint.audit_at).toLocaleString()}{previous ? ` · ${selectedPoint.score - previous.score > 0 ? '+' : ''}${selectedPoint.score - previous.score} pts` : ''}</div>}
              </div>
            ) : null}
            {chart.visible.length === 0 && chart.prior ? <p className="mt-3 text-xs text-slate-400">No new audits in this period · Holding at {chart.prior.score}/100</p> : !chart.visible.length && !chart.prior ? <p className="mt-6 text-sm text-slate-400">No dated repository audits in this period.</p> : null}
            {history.baseline && <p className="mt-3 text-xs text-slate-500">Undated baseline: {history.baseline.score}/100</p>}
            {isOwner ? (
              chart.visible.length === 1 && !chart.prior && !history.baseline ? (
                <p className="mt-3 text-xs leading-5 text-slate-400">
                  One audit is just your baseline. Improve your project a bit more and <span className="text-cyan-300">re-audit</span> to watch your <span className="text-cyan-300">score trajectory</span> climb.
                  {onViewFindings ? <button type="button" onClick={onViewFindings} className="ml-1 font-medium text-cyan-300 transition hover:text-cyan-200">View Findings →</button> : null}
                </p>
              ) : chart.visible.length === 0 && chart.prior && period !== 28 ? (
                <p className="mt-3 text-xs leading-5 text-slate-400">No new audits in this window yet—ship a quick fix and <span className="text-cyan-300">re-audit</span> to push your score higher.</p>
              ) : chart.visible.length >= 2 ? (
                <p className="mt-3 text-xs leading-5 text-slate-400">Every fix compounds—resolve one more Finding and <span className="text-cyan-300">re-audit</span> to set a new peak.</p>
              ) : null
            ) : chart.visible.length > 0 || chart.prior || history.baseline ? (
              <p className="mt-3 text-xs leading-5 text-slate-400">Verified engineering score progression across audited commits.</p>
            ) : null}
          </>
        )}
    </section>
  );
}
