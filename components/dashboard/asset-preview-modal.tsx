'use client';

import Image from 'next/image';
import { useEffect, useId, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ChevronDown } from 'lucide-react';

import { ShareScoreModal } from '@/components/dashboard/share-score-modal';
import {
  hasExplicitAuditStrengths,
  normalizeAuditReport,
  resolveAuditDirective,
  type AuditFinding,
} from '@/lib/audit-report-normalizer';
import {
  AUDIT_CAPTURE_TARGET_ID,
  downloadFullAuditReport,
} from '@/lib/download-audit-report';
import { createSupabaseBrowserClient, hasSupabaseBrowserEnv } from '@/lib/supabase/client';
import { ScoreTrajectory } from '@/components/dashboard/score-trajectory';

const officeViewerExtensions = new Set(['ppt', 'pptx', 'xls', 'xlsx', 'doc', 'docx']);
const imageExtensions = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'svg', 'avif']);
const videoExtensions = new Set(['mp4', 'mov', 'webm', 'ogg', 'mkv']);
const audioExtensions = new Set(['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac']);
const auditTextFileExtensions = new Set([
  'c',
  'cc',
  'cjs',
  'cpp',
  'cs',
  'css',
  'cxx',
  'dart',
  'ex',
  'exs',
  'go',
  'h',
  'hpp',
  'hs',
  'htm',
  'html',
  'ipynb',
  'java',
  'js',
  'json',
  'jsx',
  'kt',
  'kts',
  'lua',
  'm',
  'md',
  'mjs',
  'mm',
  'php',
  'pl',
  'py',
  'r',
  'rb',
  'rs',
  'scala',
  'scss',
  'sh',
  'sql',
  'svelte',
  'swift',
  'toml',
  'ts',
  'tsx',
  'txt',
  'vue',
  'xml',
  'yaml',
  'yml',
]);
const AUDIT_REPORT_VISIBLE_ITEMS_LIMIT = 5;
type AuditReportMode = 'proof' | 'upskilling';
const previewProjectSelect =
  'id, name, title, file_url, file_type, description, evaluation_score, logic_score, score, delta_summary, ai_summary, audit_summary, pros, cons, recommendations, audit_findings, updated_at, github_synced_at';

export type PreviewProject = {
  id?: string;
  name?: string | null;
  title?: string;
  file_name?: string | null;
  file_url?: string | null;
  preview_url?: string | null;
  file_extension?: string | null;
  mime_type?: string | null;
  file_type?: string | null;
  user_description?: string | null;
  bio?: string | null;
  raw_text?: string | null;
  text_preview?: string | null;
  description?: string | null;
  executive_summary?: string | null;
  summary?: string | null;
  ai_summary?: string | null;
  audit_summary?: string | null;
  score?: number | null;
  delta_summary?: string | null;
  evaluation_score?: number | null;
  has_been_audited?: boolean | null;
  logic_score?: number | null;
  previous_score?: number | null;
  last_improved_summary?: string | null;
  pros?: string[] | null;
  cons?: string[] | null;
  recommendations?: string[] | null;
  audit_findings?: unknown;
  audit_data?: unknown;
  auditData?: unknown;
  audit_report?: unknown;
  auditReport?: unknown;
  updated_at?: string | null;
  github_synced_at?: string | null;
};

export type AuditPreviewAsset = PreviewProject & {
  kind: 'file' | 'folder';
  name: string;
  previewUrl?: string | null;
};

type AssetPreviewModalProps = {
  asset: AuditPreviewAsset | null;
  canVerify?: boolean;
  canViewRecommendations?: boolean;
  hideAudit?: boolean;
  isReAuditing?: boolean;
  onReAudit?: () => void;
  onAuditCommitted?: (projectId: string, projectPatch: Partial<PreviewProject>) => void;
  onProjectUpdated?: (projectId: string, projectPatch: Partial<PreviewProject>) => void;
  onClose: () => void;
  publicProfileUsername?: string | null;
};

type VerifyAssetResponse = {
  success?: boolean;
  error?: string;
  report?: {
    calculatedScore?: number;
    score?: number;
    ai_summary?: string;
    user_description?: string;
    executiveSummary?: string;
    pros?: string[];
    cons?: string[];
    strengths?: string[];
    weaknesses?: string[];
    recommendations?: string[];
    finding_impacts?: unknown;
    strategicRecommendations?: string[];
    last_improved_summary?: string;
  };
  project?: PreviewProject;
  reportText?: string;
  ai_summary?: string;
  user_description?: string;
  description?: string;
  executive_summary?: string;
  summary?: string;
  score?: number;
  delta_summary?: string | null;
  previous_score?: number;
  last_improved_summary?: string;
  improvement_summary?: string;
  grade?: string;
  strengths?: string[];
  weaknesses?: string[];
  pros?: string[];
  cons?: string[];
  recommendations?: string[];
  finding_impacts?: unknown;
  audit_data?: unknown;
  auditData?: unknown;
  audit_report?: unknown;
  auditReport?: unknown;
};

type PendingAuditUpdate = {
  projectId: string;
  patch: Partial<PreviewProject>;
  score: number | null;
  deltaSummary: string | null;
};

function getAuditScore(project: PreviewProject) {
  for (const value of [project.evaluation_score, project.score, project.logic_score]) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      return Math.max(0, Math.min(98, Math.round(value)));
    }
  }

  return null;
}

function getDeltaSummary(project: PreviewProject) {
  return typeof project.delta_summary === 'string' && project.delta_summary.trim()
    ? project.delta_summary.trim()
    : null;
}

function confirmsPendingAuditUpdate(project: PreviewProject, pendingUpdate: PendingAuditUpdate) {
  return (
    getAuditScore(project) === pendingUpdate.score &&
    getDeltaSummary(project) === pendingUpdate.deltaSummary
  );
}

function getFileExtensionFromUrlOrName(previewUrl: string | null, fileName: string | null) {
  const fromName = fileName?.split('.').pop()?.trim().toLowerCase();

  if (fromName) {
    return fromName;
  }

  if (!previewUrl) {
    return '';
  }

  try {
    const url = new URL(previewUrl);
    return url.pathname.split('.').pop()?.trim().toLowerCase() ?? '';
  } catch {
    return previewUrl.split('?')[0]?.split('#')[0]?.split('.').pop()?.trim().toLowerCase() ?? '';
  }
}

function getViewerSrc(previewUrl: string | null, fileName: string | null) {
  if (!previewUrl) {
    return null;
  }

  const extension = getFileExtensionFromUrlOrName(previewUrl, fileName);

  if (officeViewerExtensions.has(extension)) {
    return `https://view.officeapps.live.com/op/view.aspx?src=${encodeURIComponent(previewUrl)}`;
  }

  return previewUrl;
}

function getFallbackFileName(previewUrl: string | null) {
  if (!previewUrl) {
    return 'Asset Preview';
  }

  try {
    const url = new URL(previewUrl);
    return decodeURIComponent(url.pathname.split('/').pop() ?? 'Asset Preview') || 'Asset Preview';
  } catch {
    return decodeURIComponent(previewUrl.split('/').pop() ?? 'Asset Preview') || 'Asset Preview';
  }
}

function getPreviewExtension(previewUrl: string | null, fileName: string | null, project?: PreviewProject | null) {
  return (
    project?.file_extension?.trim().toLowerCase() ||
    getFileExtensionFromUrlOrName(previewUrl, fileName) ||
    project?.file_type?.trim().toLowerCase() ||
    ''
  );
}

function shouldForceUtf8CodeRead(previewUrl: string | null, fileName: string | null, project?: PreviewProject | null) {
  return auditTextFileExtensions.has(getPreviewExtension(previewUrl, fileName, project));
}

function appendCacheBuster(src: string, cacheKey: string) {
  if (src.startsWith('blob:') || src.startsWith('data:')) {
    return src;
  }

  try {
    const url = new URL(src);
    url.searchParams.set('t', cacheKey);
    return url.toString();
  } catch {
    const hashIndex = src.indexOf('#');
    const pathAndQuery = hashIndex >= 0 ? src.slice(0, hashIndex) : src;
    const hash = hashIndex >= 0 ? src.slice(hashIndex) : '';
    const separator = pathAndQuery.includes('?') ? '&' : '?';
    return `${pathAndQuery}${separator}t=${encodeURIComponent(cacheKey)}${hash}`;
  }
}

async function readRemoteTextAsUtf8(src: string) {
  const response = await fetch(src, { cache: 'no-store' });

  if (!response.ok) {
    throw new Error('Unable to read code content.');
  }

  return response.text();
}

function getProjectAssetText(project: PreviewProject | null | undefined, previewName: string) {
  return (
    project?.raw_text?.trim() ||
    project?.text_preview?.trim() ||
    project?.ai_summary?.trim() ||
    project?.audit_summary?.trim() ||
    project?.description?.trim() ||
    project?.file_name?.trim() ||
    previewName
  );
}

function AuditReportIdentity({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle: string;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
      <div className="min-w-0">
        <h2 className="truncate text-xl font-bold tracking-tight text-slate-50">{title}</h2>
        <p className="mt-1 truncate text-xs text-slate-500">{subtitle}</p>
      </div>
      {actions ? <div className="flex w-fit flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}

function AuditSummary({ summary }: { summary: string }) {
  if (!summary) {
    return null;
  }

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-4">
      <p className="text-[10px] font-bold uppercase tracking-[0.22em] text-cyan-400">Audit Summary</p>
      <div className="prose prose-invert prose-sm mt-3 max-w-none text-gray-300 leading-relaxed prose-headings:mb-2 prose-headings:mt-4 prose-headings:text-slate-100 prose-h2:text-base prose-h2:font-semibold prose-p:my-2 prose-strong:text-slate-100 prose-ul:my-2 prose-li:my-1 prose-li:marker:text-cyan-300">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{summary}</ReactMarkdown>
      </div>
    </div>
  );
}

function AuditScoreGauge({ score }: { score: number }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-xl border border-slate-800 bg-slate-900/40 p-5">
      <div className="relative flex h-32 w-32 items-center justify-center">
        <div
          data-audit-score-arc="css"
          data-score={score}
          className="absolute inset-0 rounded-full border border-slate-800"
          style={{
            animation: 'none',
            background: `conic-gradient(from 90deg, rgba(34,211,238,0.9) ${score * 3.6}deg, rgba(15,23,42,0.95) 0deg)`,
            opacity: 1,
            transition: 'none',
            visibility: 'visible',
          }}
        />
        <div className="relative flex h-24 w-24 flex-col items-center justify-center rounded-full border border-slate-800 bg-slate-950">
          <span className="text-3xl font-bold text-white">{score}</span>
          <span className="text-[10px] uppercase tracking-[0.18em] text-slate-500">/100</span>
        </div>
      </div>
    </div>
  );
}

function MetricList({ title, items }: { title: string; items: AuditFinding[] }) {
  const toneClasses = {
    card: 'border-emerald-500/10 bg-emerald-500/[0.02]',
    heading: 'text-emerald-200',
    marker: 'text-emerald-300',
  };

  return (
    <div className={`rounded-xl border p-4 ${toneClasses.card}`}>
      <h4 className={`text-[10px] font-bold uppercase tracking-[0.2em] ${toneClasses.heading}`}>{title}</h4>
      <ul className="mt-3 grid gap-3 sm:grid-cols-2">
        {items.length > 0 ? (
          items.map((item, index) => (
            <li
              key={`${title}-${item.text}-${index}`}
              className="flex min-w-0 items-start gap-2 rounded-md border border-emerald-500/10 bg-emerald-500/[0.02] p-3 text-sm font-medium leading-relaxed text-white/90"
            >
              <span aria-hidden="true" className={`mt-0.5 shrink-0 text-sm leading-none ${toneClasses.marker}`}>
                ✓
              </span>
              <span className="min-w-0 flex-1">{item.text}</span>
            </li>
          ))
        ) : (
          <li className="text-xs italic leading-relaxed text-slate-500">No verified strengths were identified.</li>
        )}
      </ul>
    </div>
  );
}

function ProofOfWorkHighlights({ score, strengths }: { score: number; strengths: AuditFinding[] }) {
  return (
    <div className="grid gap-4 lg:grid-cols-[190px_minmax(0,1fr)]">
      <AuditScoreGauge score={score} />
      <MetricList title="Verified Strengths" items={strengths} />
    </div>
  );
}

function UpskillingWorkspace({
  weaknesses,
  directives,
  canViewRecommendations = false,
  showAllWeaknesses,
  onShowAllWeaknessesChange,
}: {
  weaknesses: AuditFinding[];
  directives: AuditFinding[];
  canViewRecommendations?: boolean;
  showAllWeaknesses: boolean;
  onShowAllWeaknessesChange: (value: boolean) => void;
}) {
  const directiveIdPrefix = useId();
  const [openFindingKeys, setOpenFindingKeys] = useState<Set<string>>(() => new Set());
  const remainingCount = weaknesses.length - AUDIT_REPORT_VISIBLE_ITEMS_LIMIT;
  const visibleWeaknesses = showAllWeaknesses
    ? weaknesses
    : weaknesses.slice(0, AUDIT_REPORT_VISIBLE_ITEMS_LIMIT);

  return (
    <section id="findings-panel" role="tabpanel" aria-labelledby="findings-tab" className="rounded-xl border border-rose-500/10 bg-rose-500/[0.02] p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h3 className="text-[10px] font-bold uppercase tracking-[0.2em] text-rose-200">Areas for Improvement</h3>
          {canViewRecommendations ? <p className="mt-1 text-xs leading-5 text-slate-400">Apply the concrete fixes below, then run a fresh audit to verify the result.</p> : null}
        </div>
      </div>
      <div className="mt-3 space-y-3">
        {weaknesses.length > 0 ? visibleWeaknesses.map((item, index) => {
          const findingKey = `${item.findingId ?? item.text}-${index}`;
          const directive = resolveAuditDirective(item, index, directives);
          const directiveRegionId = `${directiveIdPrefix}-directive-${index}`;
          const isExpanded = openFindingKeys.has(findingKey);

          return (
            <article key={findingKey} className={`rounded-lg border p-3 ${
              item.severityTier === 'critical' || item.severityTier === 'high'
                ? 'border-red-500/25 bg-red-950/20'
                : item.severityTier === 'medium'
                  ? 'border-orange-500/25 bg-orange-950/20'
                  : item.severityTier === 'low'
                    ? 'border-yellow-500/20 bg-yellow-950/15'
                    : 'border-rose-500/10 bg-rose-500/[0.025]'
            }`}>
              <p className="text-sm leading-relaxed text-white">{item.text}</p>
              {item.location ? (
                <dl className="mt-3 text-xs leading-5 text-slate-400">
                  <div className="min-w-0">
                    <dt className="inline font-semibold text-slate-300">File: </dt>
                    <dd className="inline break-words font-mono text-[11px] text-cyan-100/80">{item.location}</dd>
                  </div>
                </dl>
              ) : null}
              {canViewRecommendations && directive ? (
                <>
                  <button
                    type="button"
                    onClick={() => setOpenFindingKeys((current) => {
                      const next = new Set(current);
                      if (next.has(findingKey)) next.delete(findingKey);
                      else next.add(findingKey);
                      return next;
                    })}
                    aria-expanded={isExpanded}
                    aria-controls={directiveRegionId}
                    data-image-export-ignore="true"
                    className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-cyan-500/20 bg-cyan-500/10 px-3 py-1.5 text-xs font-medium text-cyan-400 transition hover:bg-cyan-500/15 hover:text-cyan-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 focus-visible:ring-offset-2 focus-visible:ring-offset-slate-950"
                  >
                    <span>{isExpanded ? 'Hide recommendation' : 'View recommendation'}</span>
                    <ChevronDown aria-hidden="true" className={`h-3.5 w-3.5 transition-transform ${isExpanded ? 'rotate-180' : ''}`} />
                  </button>
                  {isExpanded ? (
                    <div id={directiveRegionId} role="region" data-html2canvas-ignore="true" data-image-export-ignore="true" className="mt-3 rounded-r-md rounded-bl-md border-l-4 border-cyan-500 bg-cyan-900/10 p-4">
                      <p className="text-[10px] font-bold uppercase tracking-[0.18em] text-cyan-300">Actionable Steps</p>
                      <p className="mt-2 text-sm leading-relaxed text-gray-300">{directive.text}</p>
                    </div>
                  ) : null}
                </>
              ) : null}
            </article>
          );
        }) : <p className="text-xs italic text-slate-500">No verified findings were generated.</p>}
        {weaknesses.length > AUDIT_REPORT_VISIBLE_ITEMS_LIMIT ? (
          <button
            type="button"
            onClick={() => onShowAllWeaknessesChange(!showAllWeaknesses)}
            aria-expanded={showAllWeaknesses}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700/80 bg-slate-900/40 px-3 py-1.5 text-xs font-medium text-slate-300 transition hover:border-cyan-500/50 hover:bg-cyan-500/10 hover:text-cyan-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 focus-visible:ring-offset-2 focus-visible:ring-offset-slate-950"
          >
            <span>{showAllWeaknesses ? 'Show less' : `Show ${remainingCount} more findings`}</span>
            <ChevronDown
              aria-hidden="true"
              className={`h-3.5 w-3.5 transition-transform ${showAllWeaknesses ? 'rotate-180' : ''}`}
            />
          </button>
        ) : null}
      </div>
    </section>
  );
}

export function AssetPreviewModal({
  asset,
  canVerify = true,
  canViewRecommendations = false,
  hideAudit = false,
  isReAuditing = false,
  onReAudit,
  onAuditCommitted,
  onProjectUpdated,
  onClose,
  publicProfileUsername,
}: AssetPreviewModalProps) {
  const [isPortalMounted, setIsPortalMounted] = useState(false);
  const [liveProject, setLiveProject] = useState<PreviewProject | null>(asset ?? null);
  const [isVerifying, setIsVerifying] = useState(false);
  const [isExpandedViewer, setIsExpandedViewer] = useState(false);
  const [isShareModalOpen, setIsShareModalOpen] = useState(false);
  const [isDownloadingReport, setIsDownloadingReport] = useState(false);
  const [auditMode, setAuditMode] = useState<AuditReportMode>('proof');
  const [showAllWeaknesses, setShowAllWeaknesses] = useState(false);
  const [downloadFeedback, setDownloadFeedback] = useState<string | null>(null);
  const [verificationError, setVerificationError] = useState<string | null>(null);
  const [isProjectLinkCopied, setIsProjectLinkCopied] = useState(false);
  const auditCaptureRef = useRef<HTMLDivElement | null>(null);
  const projectLinkCopiedTimeoutRef = useRef<number | null>(null);
  const onProjectUpdatedRef = useRef(onProjectUpdated);
  const projectRefreshRevisionRef = useRef(0);
  const pendingAuditUpdateRef = useRef<PendingAuditUpdate | null>(null);
  const supabase = useMemo(
    () => (hasSupabaseBrowserEnv() ? createSupabaseBrowserClient() : null),
    []
  );
  const [previewCacheNonce, setPreviewCacheNonce] = useState(() => Date.now());
  const [code, setCode] = useState('');
  const [codePreview, setCodePreview] = useState<{
    url: string | null;
    isLoading: boolean;
    error: string | null;
  }>({
    url: null,
    isLoading: false,
    error: null,
  });
  const isFolder = asset?.kind === 'folder';
  const activePreviewUrl =
    liveProject?.file_url ?? asset?.previewUrl ?? asset?.file_url ?? asset?.preview_url ?? null;
  const previewName =
    liveProject?.name ??
    liveProject?.title ??
    asset?.name ??
    asset?.title ??
    getFallbackFileName(activePreviewUrl);
  const auditTitle = liveProject?.name ?? liveProject?.title ?? previewName;
  const auditSubtitle = isFolder ? 'Workspace Audit' : liveProject?.file_name ?? previewName;
  const previewCacheKey = `${liveProject?.updated_at ?? liveProject?.github_synced_at ?? 'current'}-${previewCacheNonce}`;
  const codeFetchUrl = useMemo(
    () => (activePreviewUrl ? appendCacheBuster(activePreviewUrl, previewCacheKey) : null),
    [activePreviewUrl, previewCacheKey]
  );
  const viewerSrc = useMemo(
    () => getViewerSrc(activePreviewUrl, previewName),
    [activePreviewUrl, previewName]
  );
  const extension = getPreviewExtension(activePreviewUrl, previewName, liveProject);
  const isCodeOnlyWorkspaceFile = hideAudit && !isFolder;
  const shouldRenderTextPreview =
    isCodeOnlyWorkspaceFile || shouldForceUtf8CodeRead(activePreviewUrl, previewName, liveProject);
  const renderedTextPreview = codePreview.url === codeFetchUrl ? code : null;
  const normalizedAudit = useMemo(() => normalizeAuditReport(liveProject), [liveProject]);
  const score = normalizedAudit.score ?? 0;
  // Supabase retains the exhaustive audit baseline. Strengths stay compact,
  // while findings can be expanded on demand below.
  const pros = normalizedAudit.findings.strengths.slice(0, AUDIT_REPORT_VISIBLE_ITEMS_LIMIT);
  const weaknesses = normalizedAudit.findings.weaknesses;
  const recommendations = normalizedAudit.findings.recommendations;
  const hasWorkspaceAuditReport =
    isFolder &&
    liveProject?.has_been_audited === true &&
    Boolean(
      liveProject.executive_summary?.trim() ||
        liveProject.audit_summary?.trim() ||
        liveProject.ai_summary?.trim() ||
        pros.length > 0 ||
        weaknesses.length > 0 ||
        recommendations.length > 0
    );
  const isWorkspaceAuditEmptyState = isFolder && !hasWorkspaceAuditReport;
  const fileTypeBadge = extension ? `${extension.toUpperCase()} File` : 'Asset File';
  const verificationInProgress = isVerifying || isReAuditing;
  const executiveSummaryMarkdown = normalizedAudit.summary;
  const publicProjectShareUrl =
    typeof window !== 'undefined' && liveProject?.id && publicProfileUsername
      ? `${window.location.origin}/profile/${publicProfileUsername}?projectId=${liveProject.id}`
      : '';

  useEffect(() => {
    setIsPortalMounted(true);
  }, []);

  useEffect(() => {
    onProjectUpdatedRef.current = onProjectUpdated;
  }, [onProjectUpdated]);

  useEffect(() => {
    const incomingProject = asset ?? null;
    const pendingAuditUpdate = pendingAuditUpdateRef.current;

    if (pendingAuditUpdate && pendingAuditUpdate.projectId !== incomingProject?.id) {
      pendingAuditUpdateRef.current = null;
    }

    setLiveProject(() => {
      const activePendingUpdate = pendingAuditUpdateRef.current;
      if (
        incomingProject &&
        activePendingUpdate &&
        activePendingUpdate.projectId === incomingProject.id
      ) {
        return { ...incomingProject, ...activePendingUpdate.patch };
      }

      return incomingProject;
    });
  }, [asset]);

  useEffect(() => {
    setPreviewCacheNonce(Date.now());
    setIsExpandedViewer(false);
    setIsShareModalOpen(false);
    setIsDownloadingReport(false);
    setAuditMode('proof');
    setShowAllWeaknesses(false);
    setDownloadFeedback(null);
    setIsProjectLinkCopied(false);
  }, [asset?.id]);

  useEffect(() => {
    return () => {
      if (projectLinkCopiedTimeoutRef.current !== null) {
        window.clearTimeout(projectLinkCopiedTimeoutRef.current);
      }
    };
  }, []);

  async function handleCopyProjectLink() {
    if (!publicProjectShareUrl) {
      return;
    }

    try {
      await navigator.clipboard.writeText(publicProjectShareUrl);
    } catch {
      return;
    }

    setIsProjectLinkCopied(true);
    if (projectLinkCopiedTimeoutRef.current !== null) {
      window.clearTimeout(projectLinkCopiedTimeoutRef.current);
    }
    projectLinkCopiedTimeoutRef.current = window.setTimeout(() => {
      setIsProjectLinkCopied(false);
      projectLinkCopiedTimeoutRef.current = null;
    }, 2_000);
  }

  useEffect(() => {
    if (!supabase || !asset?.id || isFolder) {
      return;
    }

    let isActive = true;
    const projectId = asset.id;

    const refreshProject = async () => {
      const refreshRevision = projectRefreshRevisionRef.current;
      const projectResult = await supabase
        .from('projects')
        .select(previewProjectSelect)
        .eq('id', projectId)
        .maybeSingle();

      if (!isActive || refreshRevision !== projectRefreshRevisionRef.current) {
        return;
      }

      if (projectResult.error) {
        console.warn('Unable to refresh the asset preview from projects:', projectResult.error);
        return;
      }

      if (projectResult.data) {
        const freshProject = projectResult.data as PreviewProject;
        const pendingAuditUpdate = pendingAuditUpdateRef.current;
        if (pendingAuditUpdate?.projectId === projectId) {
          if (!confirmsPendingAuditUpdate(freshProject, pendingAuditUpdate)) {
            return;
          }
          pendingAuditUpdateRef.current = null;
        }
        setLiveProject((currentProject) => ({ ...currentProject, ...freshProject }));
        setPreviewCacheNonce(Date.now());
        onProjectUpdatedRef.current?.(freshProject.id ?? projectId, freshProject);
      }
    };

    const refreshOnFocus = () => {
      void refreshProject();
    };

    void refreshProject();
    window.addEventListener('focus', refreshOnFocus);
    const projectChannel = supabase
      .channel(`asset-preview-${projectId}`)
      .on(
        'postgres_changes',
        {
          event: 'UPDATE',
          schema: 'public',
          table: 'projects',
          filter: `id=eq.${projectId}`,
        },
        refreshOnFocus
      )
      .subscribe();

    return () => {
      isActive = false;
      window.removeEventListener('focus', refreshOnFocus);
      void supabase.removeChannel(projectChannel);
    };
  }, [asset?.id, isFolder, supabase]);

  useEffect(() => {
    if (!codeFetchUrl || !shouldRenderTextPreview) {
      setCode('');
      setCodePreview({ url: null, isLoading: false, error: null });
      return;
    }

    let isActive = true;
    setCode('');
    setCodePreview({ url: codeFetchUrl, isLoading: true, error: null });

    void readRemoteTextAsUtf8(codeFetchUrl)
      .then((text) => {
        if (isActive) {
          setCode(text);
          setCodePreview({ url: codeFetchUrl, isLoading: false, error: null });
        }
      })
      .catch(() => {
        if (isActive) {
          setCode('');
          setCodePreview({
            url: codeFetchUrl,
            isLoading: false,
            error: 'Preview not available for this file yet.',
          });
        }
      });

    return () => {
      isActive = false;
    };
  }, [codeFetchUrl, shouldRenderTextPreview]);

  useEffect(() => {
    if (!asset) {
      return;
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (isShareModalOpen) {
          setIsShareModalOpen(false);
          return;
        }

        setIsExpandedViewer(false);
        onClose();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [asset, isShareModalOpen, onClose]);

  if (!isPortalMounted || !asset || (!isFolder && (!activePreviewUrl || !viewerSrc))) {
    return null;
  }

  async function handleDownloadFullReport() {
    if (!auditCaptureRef.current || isDownloadingReport) {
      return;
    }

    setIsDownloadingReport(true);
    setDownloadFeedback(null);

    try {
      await new Promise<void>((resolve) => {
        window.requestAnimationFrame(() => {
          window.requestAnimationFrame(() => resolve());
        });
      });
      await downloadFullAuditReport(auditCaptureRef.current, liveProject?.title ?? previewName);
      setDownloadFeedback('Full audit report downloaded.');
    } catch (error) {
      console.error('Full audit report download failed:', error);
      setDownloadFeedback('The full report could not be downloaded. Please try again.');
    } finally {
      setIsDownloadingReport(false);
    }
  }

  async function handleRunAIVerification(projectId: string, event?: MouseEvent<HTMLButtonElement>) {
    event?.preventDefault();
    event?.stopPropagation();

    if (!liveProject || isVerifying) {
      return;
    }

    setIsVerifying(true);
    setVerificationError(null);

    try {
      if (!activePreviewUrl) {
        throw new Error('MeliusAI verification requires a file URL.');
      }

      const filename = liveProject.name || liveProject.title || liveProject.file_name || previewName;
      const response = await fetch('/api/verify-asset', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          projectId,
          fileUrl: activePreviewUrl,
          filename,
        }),
      });
      const data = (await response.json()) as VerifyAssetResponse;

      if (!response.ok) {
        throw new Error(data.error || 'MeliusAI verification failed.');
      }

      const normalizedResponse = normalizeAuditReport(data);
      const strengthResponse = data.report && hasExplicitAuditStrengths(data.report)
        ? normalizeAuditReport(data.report)
        : normalizedResponse;
      const existingAudit = normalizeAuditReport(liveProject);
      const normalizedScore = normalizedResponse.score ?? existingAudit.score;
      const executiveSummary = normalizedResponse.summary || existingAudit.summary;
      const strengthsList =
        hasExplicitAuditStrengths(data) || normalizedResponse.strengths.length > 0
          ? strengthResponse.strengths
          : existingAudit.strengths;
      const weaknessesList =
        normalizedResponse.weaknesses.length > 0
          ? normalizedResponse.weaknesses
          : existingAudit.weaknesses;
      const recommendationList =
        normalizedResponse.recommendations.length > 0
          ? normalizedResponse.recommendations
          : existingAudit.recommendations;
      const projectPatch: Partial<PreviewProject> = {
        ...(data.project ?? {}),
        score: normalizedScore,
        evaluation_score: normalizedScore,
        logic_score: normalizedScore,
        ai_summary: executiveSummary || liveProject.ai_summary,
        user_description: executiveSummary || liveProject.user_description,
        audit_summary: executiveSummary || liveProject.audit_summary,
        executive_summary: executiveSummary || liveProject.executive_summary,
        summary: executiveSummary || liveProject.summary,
        pros: strengthsList,
        cons: weaknessesList,
        recommendations: recommendationList,
        audit_findings:
          data.finding_impacts ??
          data.report?.finding_impacts ??
          data.project?.audit_findings ??
          liveProject.audit_findings,
        last_improved_summary:
          data.last_improved_summary ??
          data.improvement_summary ??
          data.report?.last_improved_summary ??
          data.project?.last_improved_summary ??
          liveProject.last_improved_summary,
        previous_score:
          data.previous_score ?? data.project?.previous_score ?? liveProject.previous_score,
        delta_summary:
          data.delta_summary !== undefined
            ? data.delta_summary
            : data.project?.delta_summary !== undefined
              ? data.project.delta_summary
              : liveProject.delta_summary,
        description:
          (data.description ?? data.project?.description ?? executiveSummary) || liveProject.description,
      };
      const updatedProject = { ...liveProject, ...projectPatch };
      pendingAuditUpdateRef.current = {
        projectId,
        patch: projectPatch,
        score: getAuditScore(updatedProject),
        deltaSummary: getDeltaSummary(updatedProject),
      };
      projectRefreshRevisionRef.current += 1;

      setLiveProject((currentProject) => ({
        ...(currentProject ?? liveProject),
        ...projectPatch,
      }));
      onProjectUpdated?.(projectId, projectPatch);
      onAuditCommitted?.(projectId, projectPatch);
      setPreviewCacheNonce(Date.now());
    } catch (error) {
      console.error('Preview modal AI verification failed:', error);
      setVerificationError(error instanceof Error ? error.message : 'MeliusAI verification failed.');
    } finally {
      setIsVerifying(false);
    }
  }

  function renderReAuditButton({ className = '', fullWidth = false }: { className?: string; fullWidth?: boolean } = {}) {
    if (!canVerify || (isFolder && (!onReAudit || isWorkspaceAuditEmptyState))) {
      return null;
    }

    return (
      <button
        type="button"
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          if (isFolder) {
            onReAudit?.();
            return;
          }
          if (liveProject?.id) {
            void handleRunAIVerification(liveProject.id, event);
          }
        }}
        disabled={!liveProject?.id || verificationInProgress}
        className={`rounded-full border border-cyan-500/30 bg-cyan-500/10 px-4 py-2 text-xs font-semibold text-cyan-200 transition hover:border-cyan-400/50 hover:bg-cyan-500/15 disabled:cursor-not-allowed disabled:border-slate-800 disabled:bg-slate-900/40 disabled:text-slate-600 ${fullWidth ? 'w-full' : ''} ${className}`}
      >
        {verificationInProgress ? 'Re-auditing with MeliusAI...' : 'Re-Audit with MeliusAI'}
      </button>
    );
  }

  const modal = (
    <div className="fixed inset-0 z-[9999] h-full w-full bg-black/90 backdrop-blur-md flex items-center justify-center p-4 animate-fadeIn max-md:z-[13000]">
      <div
        className={`relative w-full max-w-5xl bg-slate-950 border border-slate-800 rounded-xl overflow-hidden flex flex-col transition-all duration-300 ${
          isExpandedViewer ? 'max-h-[85vh]' : 'max-h-[90vh] overflow-y-auto'
        }`}
      >
        <div className="sticky top-0 z-30 flex flex-wrap items-center justify-end gap-2 border-b border-slate-900/70 bg-slate-950/90 p-3 backdrop-blur">
          {!isFolder && !isCodeOnlyWorkspaceFile ? (
            <button
              type="button"
              onClick={() => setIsExpandedViewer((currentValue) => !currentValue)}
              className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-400 shadow-sm transition-all hover:text-cyan-400 max-md:min-h-11 max-md:text-sm"
              aria-pressed={isExpandedViewer}
            >
              {isExpandedViewer ? 'Exit Focus Mode' : 'Full Focus Mode'}
            </button>
          ) : null}
          {!isCodeOnlyWorkspaceFile ? (
            <div
              role="tablist"
              aria-label="Scorecard and findings views"
              className="inline-flex rounded-full border border-slate-700/80 bg-slate-900/90 p-1 shadow-inner shadow-black/30"
            >
              <button
                id="scorecard-tab"
                type="button"
                role="tab"
                aria-selected={auditMode === 'proof'}
                aria-controls="scorecard-panel"
                onClick={() => setAuditMode('proof')}
                className={`rounded-full border border-transparent px-3 py-1.5 text-[11px] font-medium transition max-md:px-2.5 ${
                  auditMode === 'proof'
                    ? 'border-cyan-500/30 bg-cyan-500/15 text-cyan-100'
                    : 'text-slate-400 hover:text-cyan-100'
                }`}
              >
                Scorecard
              </button>
              <button
                id="findings-tab"
                type="button"
                role="tab"
                aria-selected={auditMode === 'upskilling'}
                aria-controls="findings-panel"
                onClick={() => setAuditMode('upskilling')}
                className={`rounded-full border border-transparent px-3 py-1.5 text-[11px] font-medium transition max-md:px-2.5 ${
                  auditMode === 'upskilling'
                    ? 'border-cyan-500/30 bg-cyan-500/15 text-cyan-100'
                    : 'text-slate-400 hover:text-cyan-100'
                }`}
              >
                Findings
              </button>
            </div>
          ) : null}
          <button
            type="button"
            onClick={() => {
              setIsShareModalOpen(false);
              setIsExpandedViewer(false);
              onClose();
            }}
            className="flex h-8 w-8 items-center justify-center rounded-lg border border-slate-700/80 bg-slate-950/80 text-slate-400 shadow-xl backdrop-blur transition hover:border-rose-500/50 hover:text-rose-200 max-md:h-11 max-md:w-11"
            aria-label="Close asset preview"
          >
            ×
          </button>
        </div>

        {verificationError ? (
          <p className="mx-4 mt-4 rounded-xl border border-rose-400/25 bg-rose-500/10 px-4 py-3 text-sm leading-5 text-rose-100" role="alert">
            {verificationError}
          </p>
        ) : null}

        {!isFolder && viewerSrc && activePreviewUrl ? (
        <div
          className={`w-full ${
            isExpandedViewer || isCodeOnlyWorkspaceFile
              ? 'h-[75vh] md:h-[80vh] rounded-xl'
              : 'aspect-video md:h-[45vh] rounded-t-xl border-b border-slate-800'
          } bg-black relative overflow-hidden transition-all duration-300`}
        >
          {shouldRenderTextPreview ? (
            <div className="h-full w-full overflow-auto bg-[#050b17] text-left">
              <div className="sticky top-0 z-10 flex items-center justify-between border-b border-white/10 bg-[#050b17]/95 px-4 py-2 text-xs text-slate-400 backdrop-blur">
                <span>{extension || 'code'}</span>
                <span>Text Preview</span>
              </div>
              <pre className="m-0 min-h-full p-4 font-mono text-xs leading-6 text-slate-200">
                <code className="block whitespace-pre-wrap break-words">
                  {renderedTextPreview ??
                    (codePreview.isLoading ? 'Loading code preview...' : codePreview.error ?? 'Preview not available.')}
                </code>
              </pre>
            </div>
          ) : videoExtensions.has(extension) ? (
            <video src={activePreviewUrl} controls autoPlay className="w-full h-full object-contain" />
          ) : imageExtensions.has(extension) ? (
            <Image
              src={activePreviewUrl}
              alt={previewName}
              fill
              unoptimized
              className="object-contain"
              sizes="(max-width: 768px) 100vw, 896px"
            />
          ) : audioExtensions.has(extension) ? (
            <div className="flex h-full w-full flex-col items-center justify-center gap-5 bg-slate-950 px-8 text-center">
              <div className="rounded-full border border-cyan-500/20 bg-cyan-500/10 px-4 py-2 text-xs font-semibold uppercase tracking-[0.2em] text-cyan-200">
                Audio Asset
              </div>
              <audio src={activePreviewUrl} controls autoPlay className="w-full max-w-2xl" />
            </div>
          ) : (
            <iframe
              title={previewName}
              src={viewerSrc}
              className="h-full w-full bg-black"
              allow="autoplay; fullscreen"
            />
          )}
        </div>
        ) : null}

        {!isExpandedViewer && !isCodeOnlyWorkspaceFile ? (
          <>
            <div className="flex h-auto max-h-none flex-col gap-4 overflow-visible border-t border-slate-800 bg-black p-6 animate-fadeIn">
              <AuditReportIdentity
                title={auditTitle}
                subtitle={auditSubtitle}
                actions={
                  <>
                    {!isFolder && liveProject?.id && publicProfileUsername ? (
                      <button
                        type="button"
                        onClick={() => void handleCopyProjectLink()}
                        className="rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wider text-slate-200 transition hover:border-cyan-400/50 hover:text-cyan-100"
                      >
                        {isProjectLinkCopied ? 'Copied!' : 'Copy Link'}
                      </button>
                    ) : null}
                    {!isFolder ? (
                      <span className="rounded-md border border-slate-800 bg-slate-900 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wider text-cyan-400">
                        {fileTypeBadge}
                      </span>
                    ) : null}
                  </>
                }
              />

              {isWorkspaceAuditEmptyState ? (
                <div className="flex flex-col items-center gap-4">
                  <div className="w-full max-w-[240px]">
                    <AuditScoreGauge score={score} />
                  </div>
                  <section className="w-full rounded-xl border border-cyan-400/20 bg-cyan-500/[0.04] px-6 py-8 text-center shadow-[0_0_28px_rgba(34,211,238,0.06)]">
                    <p className="mx-auto max-w-2xl text-sm leading-6 text-slate-300">
                      This preliminary assessment is based on the workspace file average. Run a full workspace audit for evidence-based findings and engineering directives.
                    </p>
                    {canVerify && onReAudit ? (
                      <button
                        type="button"
                        onClick={onReAudit}
                        disabled={verificationInProgress}
                        aria-busy={verificationInProgress}
                        className="mt-5 rounded-full bg-cyan-500 px-5 py-2.5 text-xs font-bold text-slate-950 shadow-[0_0_20px_rgba(34,211,238,0.22)] transition hover:bg-cyan-400 disabled:cursor-wait disabled:opacity-60"
                      >
                        {verificationInProgress ? 'Generating Workspace Audit...' : 'Generate Workspace Audit'}
                      </button>
                    ) : null}
                  </section>
                </div>
              ) : auditMode === 'proof' ? (
                <section id="scorecard-panel" role="tabpanel" aria-labelledby="scorecard-tab" className="space-y-4">
                  <AuditSummary summary={executiveSummaryMarkdown} />
                  <div className="flex flex-wrap justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => void handleDownloadFullReport()}
                      disabled={isDownloadingReport}
                      className="inline-flex items-center rounded-full border border-cyan-400/50 bg-cyan-500/20 px-4 py-2 text-xs font-bold text-cyan-50 shadow-[0_0_18px_rgba(34,211,238,0.12)] transition hover:border-cyan-300 hover:bg-cyan-500/30 disabled:cursor-wait disabled:opacity-60"
                    >
                      {isDownloadingReport ? 'Preparing Full Report...' : 'Download Summary'}
                    </button>
                    <button
                      type="button"
                      onClick={() => setIsShareModalOpen(true)}
                      disabled={!publicProjectShareUrl}
                      className="inline-flex items-center rounded-full border border-slate-700 bg-slate-900/70 px-4 py-2 text-xs font-semibold text-slate-200 transition hover:border-sky-400/50 hover:bg-sky-500/10 hover:text-sky-100 disabled:cursor-not-allowed disabled:opacity-50"
                      aria-label={`Share your ${score} out of 100 MeliusAI engineering audit`}
                    >
                      Share Audit
                    </button>
                    {renderReAuditButton()}
                  </div>
                  <ProofOfWorkHighlights score={score} strengths={pros} />
                </section>
              ) : (
                <div className="space-y-4">
                  <div className="flex flex-wrap justify-end gap-2">{renderReAuditButton()}</div>
                  <UpskillingWorkspace
                    weaknesses={weaknesses}
                    directives={recommendations}
                    canViewRecommendations={canViewRecommendations}
                    showAllWeaknesses={showAllWeaknesses}
                    onShowAllWeaknessesChange={setShowAllWeaknesses}
                  />
                  {canVerify && (!isFolder || (onReAudit && !isWorkspaceAuditEmptyState)) ? (
                    <section className="rounded-xl border border-cyan-500/15 bg-cyan-500/[0.035] px-4 py-4 text-center">
                      <p className="text-sm leading-6 text-slate-300">Applied the fixes? Re-audit with MeliusAI to verify the updated engineering work.</p>
                      <div className="mt-3 flex justify-center">{renderReAuditButton()}</div>
                    </section>
                  ) : null}
                </div>
              )}

              {isFolder && auditMode === 'proof' && liveProject?.id ? (
                <ScoreTrajectory
                  folderId={liveProject.id}
                  revision={`${liveProject.updated_at ?? ''}:${score}:${isReAuditing}`}
                  isOwner={canViewRecommendations}
                  onViewFindings={hasWorkspaceAuditReport ? () => setAuditMode('upskilling') : undefined}
                />
              ) : null}

              {downloadFeedback ? (
                <p className="m-0 text-right text-xs text-slate-400" role="status" aria-live="polite">
                  {downloadFeedback}
                </p>
              ) : null}
            </div>

            <div
              id={AUDIT_CAPTURE_TARGET_ID}
              ref={auditCaptureRef}
              aria-hidden="true"
              className="fixed left-[-10000px] top-0 w-[1024px] bg-black p-6 text-left"
            >
              <div className="flex flex-col gap-4">
                <AuditReportIdentity title={auditTitle} subtitle={auditSubtitle} />
                <AuditSummary summary={executiveSummaryMarkdown} />
                <ProofOfWorkHighlights score={score} strengths={pros} />
              </div>
            </div>
          </>
        ) : null}
      </div>

      {isShareModalOpen && publicProjectShareUrl ? (
        <ShareScoreModal
          score={score}
          shareUrl={publicProjectShareUrl}
          onClose={() => {
            setIsShareModalOpen(false);
          }}
        />
      ) : null}
    </div>
  );

  return createPortal(modal, document.body);
}
