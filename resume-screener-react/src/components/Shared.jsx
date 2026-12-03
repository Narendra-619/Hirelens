import React from 'react';

export const Card = ({ children, className = '', ...props }) => (
    <div className={`card ${className}`} {...props}>
        {children}
    </div>
);

export const Button = ({
    children,
    variant = 'primary',
    type = 'button',
    onClick,
    disabled,
    className = '',
    title,
    ...props
}) => (
    <button
        type={type}
        className={`btn btn-${variant} ${className}`}
        onClick={onClick}
        disabled={disabled}
        title={title}
        {...props}
    >
        {children}
    </button>
);

export const Badge = ({ status }) => {
    const normalized = String(status || 'unknown').toLowerCase().replace(/\s+/g, '-');
    return <span className={`status-badge status-${normalized}`}>{status}</span>;
};

export const Spinner = ({ label = 'Loading...', size = 22, className = '' }) => (
    <div className={`loading-state flex flex-col items-center justify-center p-4 text-xs text-slate-500 ${className}`}>
        <div className="spinner-ring">
            <span className="spinner-circle inline-block border-2 border-indigo-600 border-t-transparent rounded-full animate-spin" style={{ width: size, height: size }} />
        </div>
        {label ? <span className="loading-label mt-2 text-xs font-medium text-slate-500">{label}</span> : null}
    </div>
);

/* -------------------------------------------------------------------------- */
/* Skeleton Components                                                        */
/* -------------------------------------------------------------------------- */

export const Skeleton = ({ width, height, radius, className = '', style = {} }) => (
    <div
        className={`skeleton bg-slate-100 animate-pulse ${className}`}
        style={{
            width: width !== undefined ? width : undefined,
            height: height !== undefined ? height : undefined,
            borderRadius: radius !== undefined ? radius : undefined,
            ...style,
        }}
    />
);

export const SkeletonText = ({ lines = 3, widths = ['100%', '85%', '60%'] }) => (
    <div className="space-y-2">
        {Array.from({ length: lines }).map((_, index) => (
            <Skeleton
                key={index}
                className="h-3 rounded"
                width={widths[index % widths.length] || '100%'}
            />
        ))}
    </div>
);

export const StatCardSkeleton = ({ tone = 'default' }) => (
    <div className={`bg-white rounded-[10px] border border-slate-200 p-5 flex flex-col justify-between stat-${tone}`}>
        <div className="flex justify-between items-center">
            <Skeleton className="w-24 h-3.5 rounded" />
            <Skeleton className="w-4 h-4 rounded-full" />
        </div>
        <Skeleton className="w-16 h-8 rounded my-2" />
        <Skeleton className="w-28 h-3 rounded" />
    </div>
);

export const TableSkeleton = ({ rows = 5, cols = 7 }) => {
    return (
        <div className="bg-white rounded-[10px] border border-slate-200 overflow-hidden">
            <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse">
                    <thead>
                        <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-500">
                            <th className="p-4">Candidate</th>
                            <th className="p-4">Role</th>
                            <th className="p-4">ATS / band</th>
                            <th className="p-4">Status</th>
                            <th className="p-4">Stage</th>
                            <th className="p-4">Applied</th>
                            <th className="p-4" />
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                        {Array.from({ length: rows }).map((_, rIdx) => (
                            <tr key={rIdx}>
                                {Array.from({ length: cols }).map((_, cIdx) => (
                                    <td key={cIdx} className="p-4">
                                        <Skeleton className="h-4 w-20 rounded" />
                                        {cIdx === 0 ? (
                                            <Skeleton className="h-3 w-32 rounded mt-1.5" />
                                        ) : null}
                                    </td>
                                ))}
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
};

export const ApplicationCardSkeleton = () => (
    <div className="bg-white rounded-[10px] border border-slate-200 p-6 flex flex-col justify-between">
        <div className="flex justify-between items-start gap-4">
            <div className="flex-1 space-y-2">
                <Skeleton className="w-20 h-3 rounded" />
                <Skeleton className="w-36 h-5 rounded" />
                <div className="flex gap-2">
                    <Skeleton className="w-16 h-5 rounded-full" />
                    <Skeleton className="w-20 h-5 rounded-full" />
                </div>
            </div>
            <Skeleton className="w-14 h-14 rounded-full shrink-0" />
        </div>
        <div className="flex justify-between items-center mt-5 pt-4 border-t border-slate-100">
            <Skeleton className="w-28 h-3 rounded" />
            <Skeleton className="w-20 h-8 rounded-lg" />
        </div>
    </div>
);

export const CandidateDetailSkeleton = ({ isCandidate = false }) => (
    <div className="max-w-7xl mx-auto px-4 py-8 space-y-6">
        <Skeleton className="w-32 h-4 rounded" />

        <section className="bg-white rounded-[10px] border border-slate-200 p-6 flex flex-col md:flex-row md:items-center justify-between gap-6">
            <div className="flex-1 space-y-2.5">
                <Skeleton className="w-32 h-3.5 rounded" />
                <Skeleton className="w-64 h-8 rounded" />
                <Skeleton className="w-48 h-4 rounded" />
                <div className="flex gap-2 flex-wrap pt-1">
                    <Skeleton className="w-20 h-6 rounded-full" />
                    <Skeleton className="w-24 h-6 rounded-full" />
                    <Skeleton className="w-20 h-6 rounded-full" />
                    <Skeleton className="w-28 h-6 rounded-full" />
                </div>
            </div>
            <div className="flex items-center gap-4">
                <Skeleton className="w-24 h-24 rounded-full shrink-0" />
                <div className="flex flex-col gap-2">
                    <Skeleton className="w-24 h-8 rounded-lg" />
                    {!isCandidate ? <Skeleton className="w-24 h-8 rounded-lg" /> : null}
                </div>
            </div>
        </section>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            <div className="bg-white rounded-[10px] border border-slate-200 p-6 space-y-3">
                <Skeleton className="w-16 h-3 rounded" />
                <Skeleton className="w-28 h-6 rounded" />
                <div className="grid grid-cols-3 gap-3">
                    <Skeleton className="h-10 rounded-lg" />
                    <Skeleton className="h-10 rounded-lg" />
                    <Skeleton className="h-10 rounded-lg" />
                </div>
            </div>
            <div className="bg-white rounded-[10px] border border-slate-200 p-6 space-y-3">
                <Skeleton className="w-20 h-3 rounded" />
                <Skeleton className="w-32 h-5 rounded" />
                <SkeletonText lines={3} />
            </div>
        </div>

        <div className="flex gap-2.5">
            <Skeleton className="w-28 h-9 rounded-lg" />
            <Skeleton className="w-28 h-9 rounded-lg" />
            <Skeleton className="w-28 h-9 rounded-lg" />
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <div className="bg-white rounded-[10px] border border-slate-200 p-6 space-y-3">
                <Skeleton className="w-28 h-5 rounded" />
                <Skeleton className="h-7 rounded" />
                <Skeleton className="h-7 rounded" />
                <Skeleton className="h-7 rounded" />
                <Skeleton className="h-7 rounded" />
            </div>
            <div className="bg-white rounded-[10px] border border-slate-200 p-6 space-y-3">
                <Skeleton className="w-32 h-5 rounded" />
                <div className="flex gap-2 flex-wrap">
                    <Skeleton className="w-20 h-6 rounded-md" />
                    <Skeleton className="w-24 h-6 rounded-md" />
                    <Skeleton className="w-16 h-6 rounded-md" />
                    <Skeleton className="w-28 h-6 rounded-md" />
                </div>
                <SkeletonText lines={2} />
            </div>
        </div>
    </div>
);

export const ScoreCircle = ({ value, size = 'large' }) => {
    const score = value === null || value === undefined ? null : Number(value);
    const tone =
        score === null
            ? 'muted'
            : score >= 80
              ? 'strong'
              : score >= 70
                ? 'good'
                : score >= 50
                  ? 'warn'
                  : 'bad';
    return (
        <div
            className={`score-circle score-${size} score-${tone}`}
            style={{ '--percentage': `${score || 0}%` }}
        >
            <span className="score-value">{score === null ? '\u2014' : Math.round(score)}</span>
        </div>
    );
};

export const ProgressBar = ({ label, value, color }) => {
    const safeValue = value === null || value === undefined ? 0 : Math.max(0, Math.min(100, Number(value)));
    return (
        <div className="progress-row">
            <div className="progress-label">
                <span>{label}</span>
                <span>{value === null || value === undefined ? '\u2014' : `${Math.round(safeValue)}%`}</span>
            </div>
            <div className="progress-track">
                <div
                    className="progress-fill"
                    style={{ width: `${safeValue}%`, background: color || undefined }}
                />
            </div>
        </div>
    );
};

export const StatCard = ({ label, value, hint, tone = 'default', loading = false }) => {
    if (loading) {
        return <StatCardSkeleton tone={tone} />;
    }

    return (
        <div className={`stat-card stat-${tone}`}>
            <div className="stat-top">
                <span>{label}</span>
            </div>
            <strong>{value !== undefined && value !== null ? value : '\u2014'}</strong>
            {hint ? <small>{hint}</small> : null}
        </div>
    );
};

const ATS_BANDS = [
    { label: 'Strong match', value: 'Strong Match', key: 'strong_match', dot: 'bg-emerald-600' },
    { label: 'Shortlist', value: 'Shortlist Recommended', key: 'shortlist_recommended', dot: 'bg-indigo-500' },
    { label: 'Needs review', value: 'Needs Review', key: 'needs_review', dot: 'bg-amber-500' },
    { label: 'Low match', value: 'Low Match', key: 'low_match', dot: 'bg-rose-300' },
];

export const PipelineSummary = ({ stats, loading = false, activeBand = '', onBandChange }) => {
    const interactive = typeof onBandChange === 'function';
    if (loading || !stats) {
        return (
            <section className="bg-white rounded-[10px] border border-slate-200 p-5">
                <div className="flex flex-col lg:flex-row gap-6">
                    <div className="flex items-end gap-6 lg:min-w-[220px]">
                        <div className="space-y-2">
                            <Skeleton className="w-20 h-3 rounded" />
                            <Skeleton className="w-16 h-9 rounded" />
                        </div>
                        <div className="space-y-2 pb-1">
                            <Skeleton className="w-14 h-3 rounded" />
                            <Skeleton className="w-12 h-5 rounded" />
                        </div>
                    </div>
                    <div className="flex-1 space-y-3">
                        <Skeleton className="w-28 h-3 rounded" />
                        <Skeleton className="w-full h-2 rounded-full" />
                        <div className="flex gap-2">
                            <Skeleton className="w-24 h-6 rounded" />
                            <Skeleton className="w-24 h-6 rounded" />
                            <Skeleton className="w-24 h-6 rounded" />
                            <Skeleton className="w-24 h-6 rounded" />
                        </div>
                    </div>
                </div>
            </section>
        );
    }

    const total = Number(stats.total) || 0;
    const average = stats.average_score === null || stats.average_score === undefined
        ? '\u2014'
        : Number(stats.average_score).toFixed(1);
    const scoredTotal = ATS_BANDS.reduce((sum, band) => sum + (Number(stats[band.key]) || 0), 0);
    const barTotal = Math.max(total, scoredTotal) || 1;

    return (
        <section className="bg-white rounded-[10px] border border-slate-200">
            <div className="flex flex-col lg:flex-row">
                <div className="flex items-end gap-7 border-b border-slate-200 p-5 lg:min-w-[230px] lg:border-b-0 lg:border-r">
                    <div>
                        <span className="label">Applications</span>
                        <strong className="mt-0.5 block text-[2rem] font-semibold leading-none tracking-tight tabular-nums text-slate-900">
                            {total}
                        </strong>
                    </div>
                    <div className="pb-0.5">
                        <span className="label">Avg ATS</span>
                        <strong className="mt-0.5 block text-lg font-semibold leading-none tabular-nums text-slate-700">
                            {average}
                        </strong>
                    </div>
                </div>

                <div className="min-w-0 flex-1 p-5">
                    <div className="mb-3 flex items-center justify-between gap-3">
                        <span className="text-xs font-medium text-slate-600">ATS distribution</span>
                        {activeBand ? (
                            <button
                                type="button"
                                onClick={() => onBandChange('')}
                                className="text-[11px] font-medium text-indigo-700 hover:text-indigo-800 cursor-pointer"
                            >
                                Clear band
                            </button>
                        ) : interactive ? (
                            <span className="text-[11px] text-slate-500">Click a band to filter</span>
                        ) : null}
                    </div>

                    <div className="flex h-2 w-full gap-0.5 overflow-hidden rounded-full bg-slate-100">
                        {ATS_BANDS.map((band) => {
                            const count = Number(stats[band.key]) || 0;
                            if (!count || !scoredTotal) return null;
                            const barClass = `h-full ${band.dot}`;
                            return interactive ? (
                                <button
                                    key={band.value}
                                    type="button"
                                    onClick={() => onBandChange(activeBand === band.value ? '' : band.value)}
                                    className={`${barClass} transition-opacity hover:opacity-80`}
                                    style={{ width: `${(count / barTotal) * 100}%` }}
                                    title={`${band.label}: ${count}`}
                                    aria-label={`Filter by ${band.label}: ${count} applications`}
                                />
                            ) : (
                                <span
                                    key={band.value}
                                    className={barClass}
                                    style={{ width: `${(count / barTotal) * 100}%` }}
                                    title={`${band.label}: ${count}`}
                                />
                            );
                        })}
                    </div>

                    <div className="mt-3 flex flex-wrap gap-1">
                        {ATS_BANDS.map((band) => {
                            const count = Number(stats[band.key]) || 0;
                            const active = activeBand === band.value;
                            const chipClass = `inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] transition-colors ${
                                active
                                    ? 'border-slate-300 bg-slate-100 text-slate-900'
                                    : 'border-transparent text-slate-600'
                            }`;
                            return interactive ? (
                                <button
                                    key={band.value}
                                    type="button"
                                    aria-pressed={active}
                                    onClick={() => onBandChange(active ? '' : band.value)}
                                    className={`${chipClass} cursor-pointer hover:bg-slate-50 hover:text-slate-900`}
                                >
                                    <span className={`h-1.5 w-1.5 rounded-full ${band.dot}`} />
                                    <span>{band.label}</span>
                                    <span className="font-semibold tabular-nums text-slate-900">{count}</span>
                                </button>
                            ) : (
                                <span key={band.value} className={chipClass}>
                                    <span className={`h-1.5 w-1.5 rounded-full ${band.dot}`} />
                                    <span>{band.label}</span>
                                    <span className="font-semibold tabular-nums text-slate-900">{count}</span>
                                </span>
                            );
                        })}
                    </div>
                </div>
            </div>
        </section>
    );
};

export const ScoreBar = ({ value, band }) => {
    const score = value === null || value === undefined ? null : Number(value);
    const clamped = score === null ? 0 : Math.max(0, Math.min(100, score));
    const tone =
        score === null
            ? 'bg-slate-200'
            : score >= 80
              ? 'bg-emerald-600'
              : score >= 70
                ? 'bg-indigo-500'
                : score >= 50
                  ? 'bg-amber-500'
                  : 'bg-rose-300';

    return (
        <div className="min-w-[96px]">
            <div className="flex items-baseline gap-2">
                <span className="table-score text-sm">{score === null ? '\u2014' : score.toFixed(1)}</span>
                {band ? <span className="text-[11px] text-slate-500">{band}</span> : null}
            </div>
            <div className="mt-1.5 h-1 w-24 overflow-hidden rounded-full bg-slate-100">
                <div className={`h-full rounded-full ${tone}`} style={{ width: `${clamped}%` }} />
            </div>
        </div>
    );
};

const roundTone = (status) => {
    const normalized = String(status || 'Pending').toLowerCase();
    if (normalized === 'passed') return 'bg-emerald-600';
    if (normalized === 'under review') return 'bg-amber-500';
    if (normalized === 'failed' || normalized === 'rejected') return 'bg-rose-500';
    return 'bg-slate-300';
};

const STAGE_META = {
    ATS: { label: 'R1 \u00b7 ATS', index: 0 },
    'Technical Quiz': { label: 'R2 \u00b7 Technical', index: 1 },
    Interview: { label: 'R3 \u00b7 Interview', index: 2 },
    Offer: { label: 'Offer extended', index: 3 },
    Closed: { label: 'Closed', index: -1 },
};

export const StageProgress = ({ application, onOpen }) => {
    const meta = STAGE_META[application.current_stage] || STAGE_META.ATS;
    const rounds = [
        { label: 'R1', status: application.overall_score === null || application.overall_score === undefined ? 'Pending' : 'Passed' },
        { label: 'R2', status: application.round_2?.round_status || 'Pending' },
        { label: 'R3', status: application.round_3?.round_status || 'Pending' },
    ];

    return (
        <button
            type="button"
            onClick={onOpen}
            className="group flex flex-col items-start gap-1.5 text-left cursor-pointer"
            title="Open stage breakdown and multi-round scorecard"
        >
            <span className="text-xs font-medium text-slate-700 transition-colors group-hover:text-indigo-700">
                {meta.label}
            </span>
            <span className="flex items-center gap-1">
                {rounds.map((round, index) => (
                    <React.Fragment key={round.label}>
                        {index > 0 ? <span className="h-px w-2.5 bg-slate-300" /> : null}
                        <span
                            className={`h-1.5 w-1.5 rounded-full ${roundTone(round.status)}`}
                            title={`${round.label}: ${round.status}`}
                        />
                    </React.Fragment>
                ))}
            </span>
        </button>
    );
};

export const Alert = ({ children, tone = 'error' }) => {
    const toneClasses = {
        error: 'bg-rose-50 text-rose-800 border-rose-200',
        warning: 'bg-amber-50 text-amber-800 border-amber-200',
        success: 'bg-emerald-50 text-emerald-800 border-emerald-200',
        info: 'bg-indigo-50 text-indigo-800 border-indigo-200',
    }[tone] || 'bg-slate-50 text-slate-800 border-slate-200';
    return (
        <div className={`p-4 rounded-xl border text-xs font-medium leading-relaxed ${toneClasses}`}>
            {children}
        </div>
    );
};

export const EmptyState = ({ title, children, action }) => (
    <div className="bg-white rounded-[10px] border border-slate-200 p-12 text-center max-w-lg mx-auto my-8">
        <h3 className="text-base font-semibold text-slate-900 mb-2">{title}</h3>
        {children ? <div className="text-xs text-slate-500 mb-6 leading-relaxed">{children}</div> : null}
        {action}
    </div>
);

export const Tabs = ({ tabs, active, onChange }) => (
    <div className="flex border-b border-slate-200 gap-2 overflow-x-auto" role="tablist">
        {tabs.map((tab) => (
            <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active === tab.id}
                className={`px-4 py-2 text-xs font-semibold border-b-2 transition-colors -mb-px cursor-pointer whitespace-nowrap ${
                    active === tab.id
                        ? 'border-indigo-600 text-indigo-600'
                        : 'border-transparent text-slate-500 hover:text-slate-800 hover:border-slate-300'
                }`}
                onClick={() => onChange(tab.id)}
            >
                {tab.label}
            </button>
        ))}
    </div>
);

export const formatDate = (value) => {
    if (!value) return '\u2014';
    return new Date(value).toLocaleDateString(undefined, {
        day: 'numeric',
        month: 'short',
        year: 'numeric',
    });
};

export const formatDateTime = (value) => {
    if (!value) return '\u2014';
    return new Date(value).toLocaleString(undefined, {
        day: 'numeric',
        month: 'short',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
    });
};

export const formatScore = (value) =>
    value === null || value === undefined ? '\u2014' : Number(value).toFixed(1);
