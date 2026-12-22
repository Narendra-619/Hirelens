import React from 'react';
import { Card, ProgressBar, formatDateTime, formatScore } from './Shared';

/* -------------------------------------------------------------------------- */
/* Pure Inline SVG Icons                                                      */
/* -------------------------------------------------------------------------- */

const CheckCircleIcon = ({ size = 15 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" className="shrink-0">
        <polyline points="20 6 9 17 4 12" />
    </svg>
);

const AlertTriangleIcon = ({ size = 15 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" className="shrink-0">
        <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
        <line x1="12" y1="9" x2="12" y2="13" />
        <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
);

const ArrowRightIcon = ({ size = 14 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" className="shrink-0">
        <line x1="5" y1="12" x2="19" y2="12" />
        <polyline points="12 5 19 12 12 19" />
    </svg>
);

const scoreItems = [
    ['skills_score', 'Skills match'],
    ['experience_score', 'Experience relevance'],
    ['education_score', 'Education'],
    ['projects_score', 'Projects'],
    ['presentation_score', 'ATS / presentation'],
];

export const ScoreBreakdown = ({ analysis }) => {
    if (!analysis) return null;
    return (
        <Card className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4 mb-6">
                <div>
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-400">Report card</span>
                    <h2 className="text-xl font-bold text-slate-900 mt-1 mb-0">ATS Score Breakdown</h2>
                </div>
                <div className="text-right">
                    <span className="text-2xl font-bold text-slate-900">{formatScore(analysis.ats_score)}</span>
                    <span className="text-xs text-slate-500 ml-1">/ 100</span>
                </div>
            </div>
            <div className="space-y-4">
                {scoreItems.map(([key, label]) => (
                    <ProgressBar key={key} label={label} value={analysis[key]} />
                ))}
            </div>
        </Card>
    );
};

export const SkillsCard = ({ analysis }) => {
    if (!analysis) return null;
    const preferred = analysis.candidate_feedback?.preferred_matched || [];
    return (
        <Card className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm space-y-5">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4">
                <div>
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-400">Evidence coverage</span>
                    <h2 className="text-xl font-bold text-slate-900 mt-1 mb-0">Skills Match</h2>
                </div>
                <span className="text-xs font-medium text-slate-500 bg-slate-100 px-2.5 py-1 rounded-full">
                    {analysis.matched_skills?.length || 0} required matched
                </span>
            </div>

            <div>
                <h3 className="text-xs font-bold uppercase tracking-wider text-emerald-800 mb-2.5">
                    Matched Required Skills
                </h3>
                <div className="flex flex-wrap gap-2">
                    {analysis.matched_skills?.length ? (
                        analysis.matched_skills.map((skill) => (
                            <span key={skill} className="inline-flex items-center px-3 py-1 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                {skill}
                            </span>
                        ))
                    ) : (
                        <span className="text-xs text-slate-400">No direct keyword matches.</span>
                    )}
                </div>
            </div>

            <div>
                <h3 className="text-xs font-bold uppercase tracking-wider text-indigo-800 mb-2.5">
                    Preferred Matches
                </h3>
                <div className="flex flex-wrap gap-2">
                    {preferred.length ? (
                        preferred.map((skill) => (
                            <span key={skill} className="inline-flex items-center px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                                {skill}
                            </span>
                        ))
                    ) : (
                        <span className="text-xs text-slate-400">No preferred skills matched.</span>
                    )}
                </div>
            </div>

            <div>
                <h3 className="text-xs font-bold uppercase tracking-wider text-rose-800 mb-2.5">
                    Missing Required Skills
                </h3>
                <div className="flex flex-wrap gap-2">
                    {analysis.missing_skills?.length ? (
                        analysis.missing_skills.map((skill) => (
                            <span key={skill} className="inline-flex items-center px-3 py-1 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200">
                                {skill}
                            </span>
                        ))
                    ) : (
                        <span className="text-xs text-slate-400">No required skills are missing.</span>
                    )}
                </div>
            </div>
        </Card>
    );
};

export const ListBlock = ({ title, items, tone = '' }) => {
    if (!items?.length) return null;
    const isPositive = tone === 'positive' || tone === 'good';
    const isWarning = tone === 'warning' || tone === 'warn' || tone === 'danger';
    const isImprovements = tone === 'improvements' || tone === 'action';

    const containerStyle = isPositive
        ? 'bg-emerald-50/50 border border-emerald-200/70'
        : isWarning
        ? 'bg-amber-50/50 border border-amber-200/70'
        : isImprovements
        ? 'bg-slate-900 text-white border border-slate-800 shadow-sm'
        : 'bg-slate-50 border border-slate-200';

    const headerTitleStyle = isPositive
        ? 'text-emerald-900'
        : isWarning
        ? 'text-amber-900'
        : isImprovements
        ? 'text-slate-100'
        : 'text-slate-800';

    const badgeStyle = isPositive
        ? 'bg-emerald-100 text-emerald-800'
        : isWarning
        ? 'bg-amber-100 text-amber-800'
        : isImprovements
        ? 'bg-slate-800 text-slate-300'
        : 'bg-slate-200 text-slate-700';

    const iconColor = isPositive
        ? 'text-emerald-600'
        : isWarning
        ? 'text-amber-500'
        : isImprovements
        ? 'text-indigo-400'
        : 'text-slate-400';

    const textColor = isImprovements ? 'text-slate-300' : 'text-slate-700';

    const IconComponent = isPositive ? CheckCircleIcon : isWarning ? AlertTriangleIcon : ArrowRightIcon;

    return (
        <div className={`rounded-xl p-5 space-y-3 ${containerStyle}`}>
            <div className="flex items-center justify-between">
                <h3 className={`text-xs font-bold uppercase tracking-wider ${headerTitleStyle}`}>
                    {title}
                </h3>
                <span className={`text-[11px] font-bold px-2 py-0.5 rounded-full ${badgeStyle}`}>
                    {items.length}
                </span>
            </div>
            <ul className="space-y-2.5 m-0 p-0 list-none">
                {items.map((item, index) => (
                    <li key={`${title}-${index}`} className="flex items-start gap-2.5">
                        <span className={`mt-0.5 ${iconColor}`}>
                            <IconComponent size={14} />
                        </span>
                        <span className={`text-xs leading-relaxed ${textColor}`}>
                            {typeof item === 'string' ? item : JSON.stringify(item)}
                        </span>
                    </li>
                ))}
            </ul>
        </div>
    );
};

export const ResumeFeedbackSection = ({ analysis }) => {
    if (!analysis) return null;
    const feedback = analysis.candidate_feedback || {};
    const strengths = analysis.strengths?.length ? analysis.strengths : feedback.top_strengths;
    const weaknesses = analysis.weaknesses?.length ? analysis.weaknesses : feedback.biggest_gaps;
    const skillGaps = analysis.missing_skills?.length ? analysis.missing_skills : feedback.missing_skills;
    const improvements = analysis.improvements?.length ? analysis.improvements : feedback.improvements;
    const evidence = feedback.evidence || {};
    const confidence = feedback.ai_confidence;

    return (
        <Card className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4 mb-6 flex-wrap gap-3">
                <div>
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-400">Resume review</span>
                    <h2 className="text-xl font-bold text-slate-900 mt-1 mb-0">Resume Feedback</h2>
                </div>
                {confidence ? (
                    <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                        <span className="w-1.5 h-1.5 rounded-full bg-indigo-600 animate-pulse" />
                        <span>AI Confidence: <strong className="font-bold">{Math.round(confidence * 100)}%</strong></span>
                    </div>
                ) : null}
            </div>

            {feedback.summary ? (
                <div className="p-4 rounded-xl bg-slate-50 border border-slate-200 text-sm text-slate-700 leading-relaxed mb-6">
                    <p className="m-0">{feedback.summary}</p>
                </div>
            ) : null}

            {evidence.skills ? (
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 p-4 bg-slate-50 rounded-xl border border-slate-200 mb-6 text-center">
                    <div>
                        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">Required Coverage</span>
                        <div className="text-xl font-bold text-slate-900 mt-1">{Math.round(evidence.skills.coverage || 0)}%</div>
                    </div>
                    <div>
                        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">Contextual Evidence</span>
                        <div className="text-xl font-bold text-slate-900 mt-1">{Math.round(evidence.skills.contextual_relevance || 0)}%</div>
                    </div>
                    <div>
                        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">ATS Keyword Coverage</span>
                        <div className="text-xl font-bold text-slate-900 mt-1">{Math.round((evidence.ats?.keyword_coverage || 0) * 100)}%</div>
                    </div>
                </div>
            ) : null}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-5 mb-5">
                <ListBlock title="Strengths" items={strengths} tone="positive" />
                <ListBlock title="Weaknesses" items={weaknesses} tone="warning" />
            </div>

            <div className="p-5 rounded-xl border border-rose-100 bg-rose-50/40 mb-5 space-y-3">
                <div className="flex items-center justify-between">
                    <span className="text-xs font-bold uppercase tracking-wider text-rose-900">Identified Skill Gaps</span>
                    {skillGaps?.length ? <span className="text-[11px] font-bold bg-rose-200 text-rose-800 px-2 py-0.5 rounded-full">{skillGaps.length}</span> : null}
                </div>
                <div className="flex flex-wrap gap-2">
                    {skillGaps?.length ? (
                        skillGaps.map((skill) => (
                            <span key={skill} className="inline-flex items-center px-3 py-1 rounded-full text-xs font-semibold bg-white text-rose-700 border border-rose-200 shadow-sm">
                                {skill}
                            </span>
                        ))
                    ) : (
                        <span className="text-xs text-slate-500">
                            No core required skills are missing.
                        </span>
                    )}
                </div>
            </div>

            <div className="mb-5">
                <ListBlock title="Recommended improvements" items={improvements} tone="improvements" />
            </div>

            {analysis.recommendation_reasoning ? (
                <div className="p-4 rounded-xl bg-indigo-50/50 border-l-4 border-indigo-500 text-xs text-slate-700 leading-relaxed space-y-1">
                    <span className="font-bold text-indigo-900">{analysis.recommendation || 'Recommendation Reasoning'}</span>
                    <p className="m-0 text-slate-600">{analysis.recommendation_reasoning}</p>
                </div>
            ) : null}
        </Card>
    );
};

export const AIInsightSection = ({ analysis }) => {
    if (!analysis) return null;
    const feedback = analysis.candidate_feedback || {};
    const strengths = analysis.strengths?.length ? analysis.strengths : feedback.top_strengths;
    const gaps = analysis.weaknesses?.length ? analysis.weaknesses : feedback.biggest_gaps;
    const improvements = analysis.improvements?.length ? analysis.improvements : feedback.improvements;
    const confidence = feedback.ai_confidence;
    const evidence = feedback.evidence || {};

    return (
        <Card className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4 mb-6 flex-wrap gap-3">
                <div>
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-400">Resume Evidence &amp; Highlights</span>
                    <h2 className="text-xl font-bold text-slate-900 mt-1 mb-0">What Stands Out</h2>
                </div>
                {confidence ? (
                    <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                        <span className="w-1.5 h-1.5 rounded-full bg-indigo-600 animate-pulse" />
                        <span>AI Confidence: <strong className="font-bold">{Math.round(confidence * 100)}%</strong></span>
                    </div>
                ) : null}
            </div>

            {!analysis.ai_succeeded ? (
                <p className="text-xs text-slate-500 mb-6">
                    The AI review was unavailable for this application. The report below reflects standard ATS evaluation criteria.
                </p>
            ) : (
                <p className="text-xs text-slate-500 mb-6">
                    AI extracts evidence and context only. It does not produce a score or a hiring decision.
                </p>
            )}

            {evidence.skills ? (
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 p-4 bg-slate-50 rounded-xl border border-slate-200 mb-6 text-center">
                    <div>
                        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">Required Coverage</span>
                        <div className="text-xl font-bold text-slate-900 mt-1">{Math.round(evidence.skills.coverage || 0)}%</div>
                    </div>
                    <div>
                        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">Contextual Evidence</span>
                        <div className="text-xl font-bold text-slate-900 mt-1">{Math.round(evidence.skills.contextual_relevance || 0)}%</div>
                    </div>
                    <div>
                        <span className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">ATS Keyword Coverage</span>
                        <div className="text-xl font-bold text-slate-900 mt-1">{Math.round((evidence.ats?.keyword_coverage || 0) * 100)}%</div>
                    </div>
                </div>
            ) : null}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-5 mb-5">
                <ListBlock title="Strengths" items={strengths} tone="positive" />
                <ListBlock title="Gaps to close" items={gaps} tone="warning" />
            </div>

            <div className="mb-5">
                <ListBlock title="Recommended improvements" items={improvements} tone="improvements" />
            </div>

            {analysis.recommendation_reasoning ? (
                <div className="p-4 rounded-xl bg-indigo-50/50 border-l-4 border-indigo-500 text-xs text-slate-700 leading-relaxed space-y-1">
                    <span className="font-bold text-indigo-900">{analysis.recommendation || 'Recommendation'}</span>
                    <p className="m-0 text-slate-600">{analysis.recommendation_reasoning}</p>
                </div>
            ) : null}
        </Card>
    );
};

export const FinalReportSection = ({ report }) => {
    let parsed = report;
    if (typeof report === 'string') {
        try {
            parsed = JSON.parse(report);
        } catch {
            parsed = null;
        }
    }
    if (!parsed || typeof parsed !== 'object' || !Object.keys(parsed).length) return null;
    const gaps = parsed.skills_gap_analysis || {};
    const categories = Object.entries(parsed.category_analysis || {});

    return (
        <Card className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm space-y-6">
            <div className="border-b border-slate-100 pb-4">
                <span className="text-xs font-bold uppercase tracking-wider text-slate-400">Full report</span>
                <h2 className="text-xl font-bold text-slate-900 mt-1 mb-0">Executive Summary</h2>
            </div>

            {parsed.executive_summary ? (
                <div className="p-4 rounded-xl bg-slate-50 border border-slate-200 text-sm text-slate-700 leading-relaxed">
                    <p className="m-0">{parsed.executive_summary}</p>
                </div>
            ) : null}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                <ListBlock title="High-priority gaps" items={gaps.high_priority_missing} tone="warning" />
                <ListBlock title="Key competency gaps" items={gaps.medium_priority_missing} />
            </div>

            {categories.length ? (
                <div>
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-400 mb-4">Category Deep Dive</h3>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                        {categories.map(([key, data]) => (
                            <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4" key={key}>
                                <div className="flex items-center justify-between border-b border-slate-100 pb-3">
                                    <strong className="text-sm font-bold text-slate-900 capitalize">{key.replace(/_/g, ' ')}</strong>
                                    <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border ${
                                        data?.status === 'Strength'
                                            ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                            : 'bg-amber-50 text-amber-700 border-amber-200'
                                    }`}>
                                        {data?.status || 'Review'}
                                    </span>
                                </div>
                                <ListBlock title="Strengths" items={data?.strengths} tone="positive" />
                                <ListBlock title="Weaknesses" items={data?.weaknesses} tone="warning" />
                                <ListBlock title="Recommendations" items={data?.recommendations} />
                            </div>
                        ))}
                    </div>
                </div>
            ) : null}
        </Card>
    );
};

const actionLabel = (action) =>
    String(action || 'event')
        .replace(/_/g, ' ')
        .replace(/\b\w/g, (letter) => letter.toUpperCase());

export const ProgressTimeline = ({ rounds, events }) => (
    <Card className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm space-y-6">
        <div className="border-b border-slate-100 pb-4">
            <span className="text-xs font-bold uppercase tracking-wider text-slate-400">Hiring journey</span>
            <h2 className="text-xl font-bold text-slate-900 mt-1 mb-0">Progress Timeline</h2>
        </div>

        <div className="space-y-6">
            {(rounds || []).map((round) => {
                const isPassed = round.round_status === 'Passed';
                const isFailed = round.round_status === 'Failed';
                return (
                    <div className="relative pl-6 border-l-2 border-slate-200 last:border-l-0 pb-6 last:pb-0" key={round.id || round.round_number}>
                        <div className={`absolute -left-[9px] top-0.5 w-4 h-4 rounded-full border-2 border-white shadow-sm ${
                            isPassed ? 'bg-emerald-500' : isFailed ? 'bg-rose-500' : 'bg-amber-400'
                        }`} />
                        <div className="space-y-1">
                            <div className="flex items-center justify-between flex-wrap gap-2">
                                <strong className="text-sm font-semibold text-slate-900">
                                    Round {round.round_number}: {round.round_type}
                                </strong>
                                <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border ${
                                    isPassed
                                        ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                        : isFailed
                                        ? 'bg-rose-50 text-rose-700 border-rose-200'
                                        : 'bg-amber-50 text-amber-700 border-amber-200'
                                }`}>
                                    {round.round_status}
                                </span>
                            </div>
                            <div className="text-xs text-slate-500">
                                {round.score !== null && round.score !== undefined
                                    ? `Score ${formatScore(round.score)} / ${formatScore(round.pass_mark)} \u00B7 `
                                    : ''}
                                {round.completed_at
                                    ? `Completed ${formatDateTime(round.completed_at)}`
                                    : round.score !== null && round.score !== undefined
                                    ? 'Evaluated'
                                    : 'Not started'}
                            </div>
                            {round.details?.note ? <p className="text-xs text-slate-600 mt-1">{round.details.note}</p> : null}
                        </div>
                    </div>
                );
            })}
            {!rounds?.length ? <p className="text-xs text-slate-400">No round information is available yet.</p> : null}
        </div>

        <div className="border-t border-slate-100 pt-6">
            <h3 className="text-xs font-bold uppercase tracking-wider text-slate-400 mb-3">Activity History</h3>
            <div className="space-y-2">
                {(events || []).map((event) => (
                    <div className="flex items-center justify-between p-3 rounded-lg bg-slate-50 border border-slate-200 text-xs" key={event.id}>
                        <span className="font-semibold text-slate-800">{actionLabel(event.action)}</span>
                        <span className="text-slate-500">
                            {event.to_status ? `${event.from_status || '\u2014'} \u2192 ${event.to_status} \u00B7 ` : ''}
                            {formatDateTime(event.created_at)}
                        </span>
                    </div>
                ))}
                {!events?.length ? <p className="text-xs text-slate-400">No activity yet.</p> : null}
            </div>
        </div>
    </Card>
);
