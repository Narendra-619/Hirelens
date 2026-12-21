import React, { useEffect } from 'react';
import { Link } from 'react-router-dom';
import { Badge, formatScore, formatDate } from './Shared';

export function CandidateStageModal({ application, onClose }) {
    useEffect(() => {
        const handleKeyDown = (e) => {
            if (e.key === 'Escape') onClose();
        };
        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [onClose]);

    if (!application) return null;

    const {
        candidate,
        role_title,
        created_at,
        decision_status,
        current_stage,
        overall_score,
        ats_band,
        composite_score,
        composite_provisional,
        composite_missing_rounds,
        round_2,
        round_3,
        proctoring,
        id,
    } = application;

    // Stage pipeline steps
    const stages = ['ATS', 'Technical Quiz', 'Interview', 'Offer'];
    const currentStageIndex = stages.indexOf(current_stage);

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs transition-opacity"
            onClick={onClose}
        >
            <div
                className="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-2xl w-full max-h-[92vh] overflow-y-auto flex flex-col"
                onClick={(e) => e.stopPropagation()}
            >
                {/* Modal Header */}
                <div className="px-6 py-5 border-b border-slate-100 flex items-start justify-between bg-slate-50/70 rounded-t-2xl">
                    <div>
                        <div className="flex items-center gap-2 mb-1">
                            <span className="text-xs font-bold uppercase tracking-wider text-slate-500">
                                Candidate Performance & Stage Breakdown
                            </span>
                            <Badge status={decision_status} />
                        </div>
                        <h2 className="text-xl font-bold text-slate-900 m-0">
                            {candidate?.full_name || 'Unnamed candidate'}
                        </h2>
                        <div className="flex items-center gap-3 text-xs text-slate-500 mt-1">
                            <span>{role_title}</span>
                            <span>•</span>
                            <span>Applied {formatDate(created_at)}</span>
                            {candidate?.email && (
                                <>
                                    <span>•</span>
                                    <a
                                        href={`mailto:${candidate.email}`}
                                        className="text-indigo-600 hover:text-indigo-700 underline"
                                    >
                                        {candidate.email}
                                    </a>
                                </>
                            )}
                        </div>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        className="p-1.5 text-slate-400 hover:text-slate-700 rounded-lg hover:bg-slate-200/60 transition cursor-pointer"
                        title="Close modal (Esc)"
                    >
                        <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M6 18L18 6M6 6l12 12" />
                        </svg>
                    </button>
                </div>

                {/* Modal Body */}
                <div className="p-6 space-y-6">
                    {/* Pipeline Progress Stepper */}
                    <div className="bg-slate-50 rounded-xl p-4 border border-slate-200/80">
                        <div className="text-xs font-semibold text-slate-600 uppercase tracking-wider mb-3">
                            Pipeline Progress
                        </div>
                        <div className="grid grid-cols-4 gap-2">
                            {[
                                { title: 'Round 1', sub: 'ATS Screening', stageKey: 'ATS' },
                                { title: 'Round 2', sub: 'Tech Assessment', stageKey: 'Technical Quiz' },
                                { title: 'Round 3', sub: 'HR Interview', stageKey: 'Interview' },
                                { title: 'Stage 4', sub: 'Job Offer', stageKey: 'Offer' },
                            ].map((step, idx) => {
                                const isPassed = currentStageIndex > idx || (current_stage === 'Offer' && idx <= 3);
                                const isCurrent = currentStageIndex === idx;

                                return (
                                    <div
                                        key={step.title}
                                        className={`p-2.5 rounded-lg border text-center transition ${
                                            isCurrent
                                                ? 'bg-indigo-50 border-indigo-300 ring-2 ring-indigo-500/20'
                                                : isPassed
                                                ? 'bg-emerald-50/70 border-emerald-200'
                                                : 'bg-white border-slate-200 opacity-60'
                                        }`}
                                    >
                                        <div className="flex items-center justify-center gap-1 mb-1">
                                            {isPassed ? (
                                                <span className="w-4 h-4 rounded-full bg-emerald-600 text-white text-[10px] font-bold flex items-center justify-center">
                                                    ✓
                                                </span>
                                            ) : isCurrent ? (
                                                <span className="w-4 h-4 rounded-full bg-indigo-600 text-white text-[10px] font-bold flex items-center justify-center">
                                                    ●
                                                </span>
                                            ) : (
                                                <span className="w-4 h-4 rounded-full bg-slate-200 text-slate-600 text-[10px] font-bold flex items-center justify-center">
                                                    {idx + 1}
                                                </span>
                                            )}
                                            <span
                                                className={`text-xs font-bold ${
                                                    isCurrent
                                                        ? 'text-indigo-900'
                                                        : isPassed
                                                        ? 'text-emerald-900'
                                                        : 'text-slate-600'
                                                }`}
                                            >
                                                {step.title}
                                            </span>
                                        </div>
                                        <div
                                            className={`text-[11px] font-medium leading-tight ${
                                                isCurrent
                                                    ? 'text-indigo-700'
                                                    : isPassed
                                                    ? 'text-emerald-700'
                                                    : 'text-slate-500'
                                            }`}
                                        >
                                            {step.sub}
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    </div>

                    {/* Detailed Round-by-Round Breakdown */}
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                        {/* Round 1: ATS Screening */}
                        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
                            <div className="flex items-center justify-between mb-2">
                                <span className="text-xs font-bold text-slate-500 uppercase tracking-wider">
                                    Round 1 • ATS
                                </span>
                                <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
                                    Completed
                                </span>
                            </div>
                            <div className="text-2xl font-black text-slate-900 mb-1">
                                {formatScore(overall_score)}
                                <span className="text-xs font-normal text-slate-400"> / 100</span>
                            </div>
                            <div className="text-xs font-semibold text-slate-700 mb-2">
                                {ats_band || 'ATS Evaluated'}
                            </div>
                            <p className="text-xs text-slate-500 leading-relaxed m-0">
                                Deterministic ATS evaluation based on required role skills and evidence.
                            </p>
                        </div>

                        {/* Round 2: Technical Assessment & Code Lab */}
                        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
                            <div className="flex items-center justify-between mb-2">
                                <span className="text-xs font-bold text-slate-500 uppercase tracking-wider">
                                    Round 2 • Tech
                                </span>
                                {round_2?.round_status ? (
                                    <span
                                        className={`text-xs font-semibold px-2 py-0.5 rounded-full border ${
                                            round_2.round_status === 'Passed'
                                                ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                                : round_2.round_status === 'Under Review'
                                                ? 'bg-amber-50 text-amber-700 border-amber-200'
                                                : round_2.round_status === 'Failed'
                                                ? 'bg-rose-50 text-rose-700 border-rose-200'
                                                : 'bg-slate-100 text-slate-600 border-slate-200'
                                        }`}
                                    >
                                        {round_2.round_status}
                                    </span>
                                ) : (
                                    <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-500">
                                        Pending
                                    </span>
                                )}
                            </div>
                            <div className="text-2xl font-black text-slate-900 mb-1">
                                {round_2?.score !== null && round_2?.score !== undefined ? (
                                    <>
                                        {Math.round(round_2.score)}
                                        <span className="text-xs font-normal text-slate-400">%</span>
                                    </>
                                ) : (
                                    <span className="text-sm font-medium text-slate-400">Not graded</span>
                                )}
                            </div>
                            <div className="text-xs font-medium text-slate-700 mb-2">
                                {round_2?.all_coding_passed ? (
                                    <span className="text-emerald-700 font-semibold flex items-center gap-1">
                                        <span>✓</span> Code 100% Passed
                                    </span>
                                ) : round_2?.score !== null && round_2?.score !== undefined ? (
                                    'Quiz & coding assessed'
                                ) : (
                                    'Awaiting candidate completion'
                                )}
                            </div>
                            <p className="text-xs text-slate-500 leading-relaxed m-0">
                                Proctored technical assessment including automated code execution.
                            </p>
                        </div>

                        {/* Round 3: HR Video Interview */}
                        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
                            <div className="flex items-center justify-between mb-2">
                                <span className="text-xs font-bold text-slate-500 uppercase tracking-wider">
                                    Round 3 • HR
                                </span>
                                {round_3?.round_status ? (
                                    <span
                                        className={`text-xs font-semibold px-2 py-0.5 rounded-full border ${
                                            round_3.round_status === 'Passed'
                                                ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                                : round_3.round_status === 'Under Review'
                                                ? 'bg-amber-50 text-amber-700 border-amber-200'
                                                : round_3.round_status === 'Failed'
                                                ? 'bg-rose-50 text-rose-700 border-rose-200'
                                                : 'bg-slate-100 text-slate-600 border-slate-200'
                                        }`}
                                    >
                                        {round_3.round_status}
                                    </span>
                                ) : (
                                    <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-500">
                                        Pending
                                    </span>
                                )}
                            </div>
                            <div className="text-2xl font-black text-slate-900 mb-1">
                                {round_3?.score !== null && round_3?.score !== undefined ? (
                                    <>
                                        {Math.round(round_3.score)}
                                        <span className="text-xs font-normal text-slate-400">%</span>
                                    </>
                                ) : (
                                    <span className="text-sm font-medium text-slate-400">Not graded</span>
                                )}
                            </div>
                            <div className="text-xs font-medium text-slate-700 mb-2">
                                {round_3?.ai_recommendation ? (
                                    <span
                                        className={`font-semibold ${
                                            round_3.ai_recommendation === 'Advance'
                                                ? 'text-emerald-700'
                                                : round_3.ai_recommendation === 'Hold'
                                                ? 'text-amber-700'
                                                : 'text-rose-700'
                                        }`}
                                    >
                                        AI Rec: {round_3.ai_recommendation}
                                    </span>
                                ) : (
                                    'Interview scorecard pending'
                                )}
                            </div>
                            <p className="text-xs text-slate-500 leading-relaxed m-0">
                                Structured spoken HR video interview evaluated on leadership and communication.
                            </p>
                        </div>
                    </div>

                    {/* Composite Score & Proctoring Bar */}
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        {/* Composite score card */}
                        <div className="bg-slate-50 rounded-xl p-4 border border-slate-200/80">
                            <div className="flex items-center justify-between mb-1.5">
                                <span className="text-xs font-bold text-slate-600 uppercase tracking-wider">
                                    Overall Composite Score
                                </span>
                                <span
                                    className={`text-xs font-semibold px-2 py-0.5 rounded-full border ${
                                        composite_provisional
                                            ? 'bg-amber-50 text-amber-700 border-amber-200'
                                            : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                    }`}
                                >
                                    {composite_provisional ? 'Provisional' : 'R1 (20%) + R2 (45%) + R3 (35%)'}
                                </span>
                            </div>
                            <div className="text-2xl font-black text-slate-900">
                                {composite_score !== null && composite_score !== undefined
                                    ? formatScore(composite_score)
                                    : '\u2014'}
                                <span className="text-xs font-normal text-slate-500"> / 100</span>
                            </div>
                            <p className="text-xs text-slate-500 mt-1 mb-0">
                                Multi-round weighted hiring score synthesising ATS matching, coding mastery, and spoken communication.
                                {composite_provisional
                                    ? ` Computed from completed rounds only${
                                          Array.isArray(composite_missing_rounds) && composite_missing_rounds.length
                                              ? `; Round ${composite_missing_rounds.join(', ')} pending`
                                              : ''
                                      }.`
                                    : ''}
                            </p>
                        </div>

                        {/* Proctoring & Integrity card */}
                        <div className="bg-slate-50 rounded-xl p-4 border border-slate-200/80">
                            <div className="flex items-center justify-between mb-1.5">
                                <span className="text-xs font-bold text-slate-600 uppercase tracking-wider">
                                    Proctoring & Integrity
                                </span>
                                {proctoring ? (
                                    <span
                                        className={`text-xs font-semibold px-2 py-0.5 rounded-full border ${
                                            proctoring.severity === 'SAFE' || proctoring.severity === 'LOW'
                                                ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                                : proctoring.severity === 'MEDIUM'
                                                ? 'bg-amber-50 text-amber-700 border-amber-200'
                                                : 'bg-rose-50 text-rose-700 border-rose-200'
                                        }`}
                                    >
                                        {proctoring.severity} ({proctoring.risk_score}/100)
                                    </span>
                                ) : (
                                    <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
                                        SAFE (0/100)
                                    </span>
                                )}
                            </div>
                            <div className="text-sm font-semibold text-slate-800">
                                {proctoring?.severity === 'CRITICAL' || proctoring?.severity === 'HIGH' ? (
                                    <span className="text-rose-700">Integrity anomalies flagged for review</span>
                                ) : (
                                    <span className="text-emerald-700">✓ Clean assessment session</span>
                                )}
                            </div>
                            <p className="text-xs text-slate-500 mt-1 mb-0">
                                Computer vision and browser proctoring telemetry recorded during assessments.
                            </p>
                        </div>
                    </div>
                </div>

                {/* Modal Footer */}
                <div className="px-6 py-4 border-t border-slate-100 flex items-center justify-between bg-slate-50/70 rounded-b-2xl">
                    <button
                        type="button"
                        onClick={onClose}
                        className="px-4 py-2 text-sm font-medium text-slate-600 hover:text-slate-900 bg-white hover:bg-slate-100 border border-slate-200 rounded-lg transition cursor-pointer"
                    >
                        Close
                    </button>
                    <Link
                        to={`/recruiter/applications/${id}`}
                        className="px-5 py-2 text-sm font-semibold text-white bg-slate-900 hover:bg-slate-800 rounded-lg transition inline-flex items-center gap-1.5 shadow-sm"
                    >
                        <span>Open Full Application Review</span>
                        <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M14 5l7 7m0 0l-7 7m7-7H3" />
                        </svg>
                    </Link>
                </div>
            </div>
        </div>
    );
}

