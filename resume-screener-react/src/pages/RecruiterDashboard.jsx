import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
    fetchJobs,
    recruiterApplications,
    recruiterStats,
} from '../api';
import {
    Alert,
    Badge,
    Button,
    EmptyState,
    PipelineSummary,
    ScoreBar,
    StageProgress,
    TableSkeleton,
    formatDate,
} from '../components/Shared';
import { CandidateStageModal } from '../components/CandidateStageModal';
import { useDocumentTitle } from '../lib/useDocumentTitle';

const emptyFilters = { role_id: '', status: '', stage: '', search: '', proctor_severity: '' };
const PAGE_SIZE = 25;

const selectClass =
    'w-full px-3 py-2 bg-white text-slate-800 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors cursor-pointer';

const initialsFor = (name) => {
    const parts = String(name || '?').trim().split(/\s+/).filter(Boolean);
    return parts.slice(0, 2).map((part) => part[0]).join('').toUpperCase() || '?';
};

const RefreshIcon = ({ spinning = false }) => (
    <svg
        className={`w-4 h-4 ${spinning ? 'animate-spin' : ''}`}
        fill="none"
        viewBox="0 0 24 24"
        stroke="currentColor"
        aria-hidden="true"
    >
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
    </svg>
);

export default function RecruiterDashboard() {
    useDocumentTitle('Candidate Pool & ATS');
    const [filters, setFilters] = useState(emptyFilters);
    const [band, setBand] = useState('');
    const [applications, setApplications] = useState([]);
    const [pagination, setPagination] = useState({ total: 0, page: 1, totalPages: 0 });
    const [page, setPage] = useState(1);
    const [jobs, setJobs] = useState([]);
    const [stats, setStats] = useState(null);
    const [statsLoading, setStatsLoading] = useState(true);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [lastSynced, setLastSynced] = useState(null);
    const [selectedStageApp, setSelectedStageApp] = useState(null);
    const statsInFlightRef = useRef(false);
    const appsInFlightRef = useRef(false);
    const filtersRef = useRef(filters);
    filtersRef.current = filters;
    const bandRef = useRef(band);
    bandRef.current = band;
    const pageRef = useRef(page);
    pageRef.current = page;

    const loadStats = useCallback(async (silent = false) => {
        if (silent && statsInFlightRef.current) return;
        statsInFlightRef.current = true;
        if (!silent) setStatsLoading(true);
        try {
            const data = await recruiterStats();
            setStats(data);
        } catch {
            // Keep existing stats on silent poll failure
        } finally {
            statsInFlightRef.current = false;
            if (!silent) setStatsLoading(false);
        }
    }, []);

    const loadApplications = useCallback(async (currentFilters, silent = false, requestedPage = 1, bandFilter = '') => {
        if (silent && appsInFlightRef.current) return;
        appsInFlightRef.current = true;
        if (!silent) setLoading(true);
        setError('');
        try {
            const result = await recruiterApplications({
                ...currentFilters,
                ats_band: bandFilter,
                page: requestedPage,
                page_size: PAGE_SIZE,
            });
            setApplications(result.items || []);
            setPagination({
                total: result.total ?? 0,
                page: result.page ?? requestedPage,
                totalPages: result.total_pages ?? 0,
            });
            setLastSynced(new Date());
        } catch (err) {
            if (!silent) setError(err.message || 'Failed to load candidates.');
        } finally {
            appsInFlightRef.current = false;
            if (!silent) setLoading(false);
        }
    }, []);

    useEffect(() => {
        fetchJobs().then((result) => setJobs(result.items || [])).catch(() => { });
        loadStats();
    }, [loadStats]);

    useEffect(() => {
        let active = true;
        const timeout = setTimeout(() => {
            if (active) {
                loadApplications(filters, false, page, band);
            }
        }, filters.search ? 250 : 0);

        return () => {
            active = false;
            clearTimeout(timeout);
        };
    }, [filters, band, page, loadApplications]);

    // Poll on a relaxed cadence. The old 6s loop re-created itself on every
    // filter keystroke and queued overlapping 3s requests.
    useEffect(() => {
        let lastSync = 0;
        const syncNow = () => {
            if (document.visibilityState !== 'visible') return;
            const now = Date.now();
            if (now - lastSync < 2000) return;
            lastSync = now;
            loadStats(true);
            loadApplications(filtersRef.current, true, pageRef.current, bandRef.current);
        };

        const interval = setInterval(syncNow, 25000);
        window.addEventListener('focus', syncNow);
        document.addEventListener('visibilitychange', syncNow);

        return () => {
            clearInterval(interval);
            window.removeEventListener('focus', syncNow);
            document.removeEventListener('visibilitychange', syncNow);
        };
    }, [loadStats, loadApplications]);

    // Any filter change restarts at page 1 so a narrower result set never
    // lands on an out-of-range page.
    const updateFilter = (key, value) => {
        setFilters((current) => ({ ...current, [key]: value }));
        setPage(1);
    };

    const selectBand = (value) => {
        setBand(value);
        setPage(1);
    };

    const handleRefreshAll = () => {
        loadStats(false);
        loadApplications(filters, false, page, band);
    };

    const [timePeriod, setTimePeriod] = useState('all');
    const [customFrom, setCustomFrom] = useState('');
    const [customTo, setCustomTo] = useState('');

    const clearAll = () => {
        setFilters(emptyFilters);
        setBand('');
        setTimePeriod('all');
        setCustomFrom('');
        setCustomTo('');
        setPage(1);
    };

    // The ATS band is filtered server-side; time period filters applied dates.
    const visibleApplications = applications.filter((app) => {
        if (timePeriod === 'all') return true;
        const createdAt = app?.created_at ? new Date(app.created_at) : null;
        if (!createdAt || Number.isNaN(createdAt.getTime())) return false;
        const now = Date.now();
        if (timePeriod === '7d') return createdAt.getTime() >= now - 7 * 24 * 60 * 60 * 1000;
        if (timePeriod === '30d') return createdAt.getTime() >= now - 30 * 24 * 60 * 60 * 1000;
        if (timePeriod === '90d') return createdAt.getTime() >= now - 90 * 24 * 60 * 60 * 1000;
        if (timePeriod === 'custom') {
            if (customFrom) {
                const startMs = new Date(`${customFrom}T00:00:00`).getTime();
                if (createdAt.getTime() < startMs) return false;
            }
            if (customTo) {
                const endMs = new Date(`${customTo}T23:59:59.999`).getTime();
                if (createdAt.getTime() > endMs) return false;
            }
        }
        return true;
    });

    const syncedLabel = lastSynced
        ? lastSynced.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
        : null;

    return (
        <div className="page mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
            <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
                <div>
                    <span className="eyebrow">Recruiter workspace</span>
                    <h1 className="m-0 text-2xl font-semibold tracking-tight text-slate-900 sm:text-[1.75rem]">
                        Candidate pool
                    </h1>
                    <p className="m-0 mt-1.5 text-sm text-slate-500">
                        {stats ? `${stats.total} applications` : 'Loading pipeline'}
                        {syncedLabel ? ` \u00b7 Last synced ${syncedLabel}` : ''}
                    </p>
                </div>
                <div className="flex items-center gap-2">
                    <Button
                        variant="outline"
                        onClick={handleRefreshAll}
                        disabled={loading || statsLoading}
                        title="Refresh candidate pool"
                    >
                        <RefreshIcon spinning={loading || statsLoading} />
                        <span>Refresh</span>
                    </Button>
                </div>
            </header>

            <PipelineSummary
                stats={stats}
                loading={statsLoading}
                activeBand={band}
                onBandChange={selectBand}
            />

            {error ? (
                <div className="flex flex-col gap-3">
                    <Alert tone="error">{error}</Alert>
                    <div>
                        <Button variant="outline" onClick={handleRefreshAll}>
                            Retry
                        </Button>
                    </div>
                </div>
            ) : null}

            <section className="bg-white rounded-[10px] border border-slate-200 p-4">
                <div className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex items-center gap-2.5">
                        <span className="text-xs font-medium text-slate-600">Filters</span>
                        <span className="text-xs tabular-nums text-slate-500">
                            {applications.length} of {pagination.total} shown
                        </span>
                        {band ? (
                            <button
                                type="button"
                                onClick={() => selectBand('')}
                                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-700 transition-colors hover:bg-slate-100 cursor-pointer"
                                title="Clear ATS band filter"
                            >
                                <span>{band}</span>
                                <svg className="w-3 h-3 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M6 18L18 6M6 6l12 12" />
                                </svg>
                            </button>
                        ) : null}
                    </div>
                    <span
                        className="text-[11px] text-slate-500"
                        title="Rejected candidates are retained for 48 hours before auto-removal."
                    >
                        Rejected candidates auto-remove after 48h
                    </span>
                </div>

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-12">
                    <div className="relative flex items-center lg:col-span-3">
                        <svg className="pointer-events-none absolute left-3 h-4 w-4 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
                        </svg>
                        <input
                            type="search"
                            aria-label="Search candidates"
                            className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm text-slate-900 placeholder-slate-400 transition-colors focus:border-slate-400 focus:outline-none focus:ring-2 focus:ring-slate-900/10"
                            placeholder="Search name, email, or role..."
                            value={filters.search}
                            onChange={(event) => updateFilter('search', event.target.value)}
                        />
                    </div>
                    <div className="lg:col-span-2">
                        <select
                            aria-label="Filter by role"
                            className={selectClass}
                            value={filters.role_id}
                            onChange={(event) => updateFilter('role_id', event.target.value)}
                        >
                            <option value="">All roles</option>
                            {jobs.map((job) => <option key={job.id} value={job.id}>{job.title}</option>)}
                        </select>
                    </div>
                    <div className="lg:col-span-2">
                        <select
                            aria-label="Filter by status"
                            className={selectClass}
                            value={filters.status}
                            onChange={(event) => updateFilter('status', event.target.value)}
                        >
                            <option value="">All statuses</option>
                            {['Submitted', 'Shortlisted', 'On Hold', 'Rejected', 'Withdrawn'].map((status) => (
                                <option key={status} value={status}>{status}</option>
                            ))}
                        </select>
                    </div>
                    <div className="lg:col-span-2">
                        <select
                            aria-label="Filter by stage"
                            className={selectClass}
                            value={filters.stage}
                            onChange={(event) => updateFilter('stage', event.target.value)}
                        >
                            <option value="">All stages</option>
                            {['ATS', 'Technical Quiz', 'Interview', 'Offer', 'Closed'].map((stage) => (
                                <option key={stage} value={stage}>{stage}</option>
                            ))}
                        </select>
                    </div>
                    <div className="lg:col-span-2">
                        <select
                            aria-label="Filter by proctoring integrity level"
                            className={selectClass}
                            value={filters.proctor_severity}
                            onChange={(event) => updateFilter('proctor_severity', event.target.value)}
                            title="Proctoring integrity filter"
                        >
                            <option value="">All integrity levels</option>
                            <option value="SAFE">Safe (0-20)</option>
                            <option value="LOW">Low (21-40)</option>
                            <option value="MEDIUM">Medium (41-60)</option>
                            <option value="HIGH">High (61-80)</option>
                            <option value="CRITICAL">Critical (81-100)</option>
                        </select>
                    </div>
                    <div className="lg:col-span-1">
                        <button
                            type="button"
                            onClick={clearAll}
                            className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-600 transition-colors hover:bg-slate-50 hover:text-slate-900 active:scale-[0.98] cursor-pointer"
                            title="Reset all filters"
                        >
                            Reset
                        </button>
                    </div>
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
                    <span className="text-xs font-medium text-slate-500">Time period:</span>
                    {[
                        { value: 'all', label: 'All time' },
                        { value: '7d', label: 'Last 7 days' },
                        { value: '30d', label: 'Last 30 days' },
                        { value: '90d', label: 'Last 90 days' },
                        { value: 'custom', label: 'Custom range' },
                    ].map((opt) => (
                        <button
                            key={opt.value}
                            type="button"
                            onClick={() => setTimePeriod(opt.value)}
                            className={`rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer ${
                                timePeriod === opt.value
                                    ? 'bg-slate-900 text-white'
                                    : 'border border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                            }`}
                        >
                            {opt.label}
                        </button>
                    ))}
                    {timePeriod === 'custom' ? (
                        <div className="flex flex-wrap items-center gap-2 ml-1">
                            <input
                                type="date"
                                aria-label="From date"
                                className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700"
                                value={customFrom}
                                onChange={(e) => setCustomFrom(e.target.value)}
                            />
                            <span className="text-xs text-slate-400">to</span>
                            <input
                                type="date"
                                aria-label="To date"
                                className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700"
                                value={customTo}
                                onChange={(e) => setCustomTo(e.target.value)}
                            />
                        </div>
                    ) : null}
                </div>
            </section>

            {loading ? (
                <TableSkeleton rows={6} cols={7} />
            ) : visibleApplications.length ? (
                <div className="bg-white rounded-[10px] border border-slate-200 overflow-hidden">
                    <div className="table-wrap">
                        <table>
                            <thead>
                                <tr>
                                    <th>Candidate</th>
                                    <th>Role</th>
                                    <th>ATS / band</th>
                                    <th>Status</th>
                                    <th>Stage</th>
                                    <th>Applied</th>
                                    <th className="text-right">Actions</th>
                                </tr>
                            </thead>
                            <tbody>
                                {visibleApplications.map((app) => {
                                    const hasComposite =
                                        app.composite_score !== null && app.composite_score !== undefined;
                                    const score = hasComposite ? app.composite_score : app.overall_score;
                                    const bandLabel = hasComposite
                                        ? app.composite_provisional
                                            ? 'Composite \u00b7 Provisional'
                                            : 'Composite'
                                        : app.ats_band;

                                    return (
                                        <tr key={app.id}>
                                            <td>
                                                <div className="flex items-center gap-3">
                                                    <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-100 text-[11px] font-semibold text-slate-600">
                                                        {initialsFor(app.candidate?.full_name)}
                                                    </span>
                                                    <div className="min-w-0">
                                                        <strong className="truncate font-medium text-slate-900">
                                                            {app.candidate?.full_name || 'Unnamed candidate'}
                                                        </strong>
                                                        <small>
                                                            {app.candidate?.email ? (
                                                                <a href={`mailto:${app.candidate.email}`} className="email-link">
                                                                    {app.candidate.email}
                                                                </a>
                                                            ) : (
                                                                'No email'
                                                            )}
                                                        </small>
                                                    </div>
                                                </div>
                                            </td>
                                            <td className="text-slate-600">{app.role_title}</td>
                                            <td>
                                                <ScoreBar value={score} band={bandLabel} />
                                            </td>
                                            <td>
                                                <Badge status={app.decision_status} />
                                                {app.decision_status === 'Rejected' && app.purge_in_hours !== undefined && app.purge_in_hours !== null && (
                                                    <div>
                                                        <span className="purge-countdown" title="Rejected candidate auto-purges from dashboard after 48h">
                                                            Purges in {app.purge_in_hours}h
                                                        </span>
                                                    </div>
                                                )}
                                            </td>
                                            <td>
                                                <StageProgress
                                                    application={app}
                                                    onOpen={() => setSelectedStageApp(app)}
                                                />
                                            </td>
                                            <td className="text-xs text-slate-500">{formatDate(app.created_at)}</td>
                                            <td className="text-right">
                                                <Link
                                                    className="inline-flex items-center gap-1 rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-slate-800 active:scale-[0.98]"
                                                    to={`/recruiter/applications/${app.id}`}
                                                >
                                                    <span>Review</span>
                                                    <svg className="h-3 w-3 text-slate-300" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 5l7 7-7 7" />
                                                    </svg>
                                                </Link>
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                </div>
            ) : (
                <EmptyState
                    title="No candidates match these filters"
                    action={<Button variant="outline" onClick={clearAll}>Clear filters</Button>}
                >
                    {band
                        ? `No candidates in the ${band.toLowerCase()} band match the current search and filters.`
                        : 'Try clearing the filters or searching for a different name.'}
                </EmptyState>
            )}

            {pagination.totalPages > 1 ? (
                <nav
                    className="flex items-center justify-between gap-3 rounded-[10px] border border-slate-200 bg-white px-4 py-3"
                    aria-label="Candidate pagination"
                >
                    <span className="text-xs tabular-nums text-slate-500">
                        Page {pagination.page} of {pagination.totalPages}
                    </span>
                    <div className="flex items-center gap-2">
                        <Button
                            variant="outline"
                            onClick={() => setPage((current) => Math.max(1, current - 1))}
                            disabled={page <= 1}
                        >
                            Previous
                        </Button>
                        <Button
                            variant="outline"
                            onClick={() => setPage((current) => Math.min(pagination.totalPages, current + 1))}
                            disabled={page >= pagination.totalPages}
                        >
                            Next
                        </Button>
                    </div>
                </nav>
            ) : null}

            {/* Candidate Stage & Performance Scorecard Modal */}
            {selectedStageApp && (
                <CandidateStageModal
                    application={selectedStageApp}
                    onClose={() => setSelectedStageApp(null)}
                />
            )}
        </div>
    );
}
