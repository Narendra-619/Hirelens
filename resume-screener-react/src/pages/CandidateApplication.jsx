import React, { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
    applicationDetail,
    applicationResumeUrl,
    deleteApplication,
    fetchRound2QuizStatus,
    withdrawApplication,
} from '../api';
import {
    AIInsightSection,
    FinalReportSection,
    ProgressTimeline,
    ResumeFeedbackSection,
    ScoreBreakdown,
    SkillsCard,
} from '../components/AnalysisComponents';
import {
    Alert,
    Badge,
    Button,
    CandidateDetailSkeleton,
    EmptyState,
    ScoreCircle,
    Tabs,
    formatDate,
} from '../components/Shared';
import { ConfirmModal } from '../components/Modal';
import { useToast } from '../context/ToastContext';
import { useDocumentTitle } from '../lib/useDocumentTitle';
import { getRound2CardState } from '../lib/round2Status';

const StatusBanner = ({ application, analysis, recruiterReason, round2, onOpenQuiz, onQuizReady }) => {
    const {
        isExpired: isRound2Expired,
        isRunnerUnavailable,
        isGenerationFailed,
        isReady: isRound2Ready,
        isGenerating,
    } = getRound2CardState(round2);
    const runnerError = round2?.details?.generation_error;

    useEffect(() => {
        if ((!isGenerating && !isGenerationFailed) || !application?.id) return;
        const intervalMs = isGenerating ? 2500 : 15000;
        const interval = setInterval(async () => {
            try {
                const res = await fetchRound2QuizStatus(application.id);
                if (res?.is_ready) {
                    clearInterval(interval);
                    if (onQuizReady) onQuizReady();
                } else if (
                    res?.generation_status === 'runner_unavailable' ||
                    (isGenerating && res?.generation_status === 'generation_failed') ||
                    (isGenerationFailed &&
                        (res?.generation_status === 'queued' || res?.generation_status === 'generating'))
                ) {
                    clearInterval(interval);
                    if (onQuizReady) onQuizReady();
                }
            } catch {
                // ignore transient poll error
            }
        }, intervalMs);
        return () => clearInterval(interval);
    }, [isGenerating, isGenerationFailed, application?.id, onQuizReady]);

    if (!application) return null;

    const r2Failed = round2?.round_status === 'Failed';
    const r2ScoreValue = round2?.score !== null && round2?.score !== undefined
        ? Math.round(Number(round2.score))
        : null;
    const r2ReviewThreshold = round2?.details?.review_threshold !== null && round2?.details?.review_threshold !== undefined
        ? Math.round(Number(round2.details.review_threshold))
        : null;
    const r2PassMark = round2?.pass_mark !== null && round2?.pass_mark !== undefined
        ? Math.round(Number(round2.pass_mark))
        : (round2?.details?.pass_mark !== null && round2?.details?.pass_mark !== undefined
            ? Math.round(Number(round2.details.pass_mark))
            : null);

    const copy = {
        Submitted: {
            tone: 'info',
            title: 'Your resume is in ATS review',
            body: 'Your resume has been reviewed and scored. A recruiter will look over your report card before deciding the next step.',
        },
        Shortlisted: {
            tone: 'success',
            title: 'You have moved to Round 2',
            body: 'A recruiter shortlisted your application! You are invited to complete Round 2 (Technical Quiz) to qualify for the Interview round.',
        },
        'On Hold': {
            tone: 'warning',
            title: 'Your application is under review',
            body: 'The resume is close to the role requirements. A recruiter will review the report card before deciding the next step.',
        },
        Rejected: r2Failed
            ? {
                tone: 'error',
                title: r2ScoreValue !== null
                    ? `Not selected — Round 2 (Technical Quiz) not passed (${r2ScoreValue}%)`
                    : 'Not selected — Round 2 (Technical Quiz) not passed',
                body: r2ScoreValue !== null && r2ReviewThreshold !== null
                    ? `You scored ${r2ScoreValue}% on Round 2 (Technical Quiz), which is below the ${r2ReviewThreshold}% minimum threshold for recruiter review${r2PassMark !== null ? ` (${r2PassMark}%+ with no flags auto-advances)` : ''}. Review your technical scorecard below to see which topics and coding problems need work.`
                    : r2ScoreValue !== null && r2PassMark !== null
                        ? `You scored ${r2ScoreValue}% on Round 2 (Technical Quiz), which is below the ${r2PassMark}% passing threshold. Review your technical scorecard below to see which topics and coding problems need work.`
                        : 'You did not meet the minimum threshold in Round 2 (Technical Quiz). Review your technical scorecard below to see which topics and coding problems need work.',
            }
            : {
                tone: 'error',
                title: 'Not selected for this role',
                body: 'Use the report card below to review specific feedback, close the highlighted gaps, and strengthen your resume before applying again.',
            },
        Withdrawn: {
            tone: 'info',
            title: 'Application withdrawn',
            body: 'You can submit a new application for this role whenever you are ready.',
        },
    }[application.decision_status];

    // The current stage is a stronger signal than decision_status once the
    // candidate reaches the interview or offer stage.
    const stageCopy = application.current_stage === 'Offer'
        ? {
            tone: 'success',
            title: 'You have received a formal job offer',
            body: 'Congratulations! The recruiter has selected you for this role. Please review the offer details and next steps with your recruiter.',
        }
        : application.current_stage === 'Interview'
            ? {
                tone: 'success',
                title: 'You have reached the final interview',
                body: 'You passed the technical assessment. Complete the Round 3 AI HR Interview to finish the hiring process.',
            }
            : null;

    if (!copy && !stageCopy) return null;
    const banner = stageCopy || copy;

    const feedback = analysis?.candidate_feedback || {};
    const strengths = (analysis?.strengths?.length ? analysis.strengths : feedback.top_strengths) || [];
    const weaknesses = (analysis?.weaknesses?.length ? analysis.weaknesses : feedback.biggest_gaps) || [];
    const status = application.decision_status;

    return (
        <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6">
            <div>
                <span className="inline-block px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-slate-100 text-slate-700 mb-2 border border-slate-200">
                    {status}
                </span>
                <h2 className="text-xl font-bold text-slate-900 mb-1">{banner.title}</h2>
                <p className="text-sm text-slate-600 leading-relaxed m-0">{banner.body}</p>

                {recruiterReason && (
                    <div className="mt-3 p-3 rounded-lg bg-slate-50 border border-slate-200 text-xs text-slate-700">
                        <span className="font-bold text-slate-900">Reviewer Feedback: </span>
                        <span>{recruiterReason}</span>
                    </div>
                )}

                {status === 'Shortlisted' && (
                    <div className="mt-4 flex gap-2.5 items-center flex-wrap">
                        {application.current_stage === 'Offer' ? (
                            <>
                                <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                    Formal Job Offer Extended
                                </span>
                                <span className="text-xs text-slate-500">
                                    Your recruiter will contact you with the offer letter and onboarding details.
                                </span>
                            </>
                        ) : application.current_stage === 'Interview' ? (
                            <>
                                <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                    Round 2 Passed &bull; Round 3 Interview Qualified
                                </span>
                                <Link className="px-3.5 py-1.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 rounded-lg transition shadow-2xs" to={`/applications/${application.id}/interview`}>
                                    Start AI HR Interview &rarr;
                                </Link>
                                <Link className="px-3.5 py-1.5 text-xs font-medium text-slate-700 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition" to={`/applications/${application.id}/quiz`}>
                                    Review Assessment Answers &rarr;
                                </Link>
                            </>
                        ) : round2?.round_status === 'Under Review' ? (
                            <>
                                <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-amber-50 text-amber-700 border border-amber-200">
                                    Round 2 Score: {(round2.score ?? round2.details?.score) != null ? `${round2.score ?? round2.details?.score}%` : 'Under Review'} &bull; Under Recruiter Review
                                </span>
                                <Link className="px-3.5 py-1.5 text-xs font-medium text-slate-700 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition" to={`/applications/${application.id}/quiz`}>
                                    Review Assessment Answers &rarr;
                                </Link>
                            </>
                        ) : round2?.round_status === 'Failed' ? (
                            <>
                                <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200">
                                    Round 2 Score: {(round2.score ?? round2.details?.score) != null ? `${round2.score ?? round2.details?.score}%` : 'Below Cutoff'} (Cutoff 80%)
                                </span>
                                <Link className="px-3.5 py-1.5 text-xs font-medium text-slate-700 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition" to={`/applications/${application.id}/quiz`}>
                                    Review Assessment Answers &rarr;
                                </Link>
                            </>
                        ) : isRunnerUnavailable ? (
                            <div className="flex flex-col gap-1 items-start">
                                <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-amber-50 text-amber-700 border border-amber-200">
                                    Assessment temporarily unavailable
                                </span>
                                <span className="text-xs text-slate-500 max-w-md">
                                    {runnerError || 'The coding runner is offline. Your application is safe; please check back shortly.'}
                                </span>
                            </div>
                        ) : isRound2Expired ? (
                            <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200">
                                Assessment Window Expired (24h exceeded)
                            </span>
                        ) : isRound2Ready ? (
                            <div className="flex flex-col gap-1 items-start">
                                <Link className="px-4 py-2 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 rounded-lg transition shadow-2xs" to={`/applications/${application.id}/quiz`}>
                                    Start Round 2 Assessment (20 Questions &bull; 60m) &rarr;
                                </Link>
                                {round2?.details?.expires_at && (
                                    <small className="text-xs text-slate-400">
                                        Must be attempted within 24 hours (Deadline: {formatDate(round2.details.expires_at)})
                                    </small>
                                )}
                            </div>
                        ) : (
                            <div className="flex flex-col gap-1 items-start">
                                <span className="inline-flex items-center gap-2 px-2.5 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                                    <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-indigo-500" />
                                    {isGenerationFailed
                                        ? 'Preparing assessment questions (retrying in the background)…'
                                        : 'Generating assessment questions…'}
                                </span>
                                <span className="text-xs text-slate-500 max-w-md">
                                    The Start Round 2 button will appear automatically once all questions are generated and verified.
                                </span>
                            </div>
                        )}
                    </div>
                )}

                {status === 'Shortlisted' && strengths.length > 0 && (
                    <div className="mt-4 pt-3 border-t border-slate-100 space-y-1.5">
                        <span className="text-xs font-bold text-slate-700 uppercase tracking-wider block mb-1">
                            Key Strengths Supporting This Decision
                        </span>
                        {strengths.slice(0, 3).map((item, idx) => (
                            <div key={idx} className="flex items-center gap-2 text-xs text-slate-600">
                                <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                                <span>{item}</span>
                            </div>
                        ))}
                    </div>
                )}

                {status === 'Rejected' && weaknesses.length > 0 && (
                    <div className="mt-4 pt-3 border-t border-slate-100 space-y-1.5">
                        <span className="text-xs font-bold text-slate-700 uppercase tracking-wider block mb-1">
                            Primary Gaps Identified for This Role
                        </span>
                        {weaknesses.slice(0, 3).map((item, idx) => (
                            <div key={idx} className="flex items-center gap-2 text-xs text-slate-600">
                                <span className="w-1.5 h-1.5 rounded-full bg-rose-500" />
                                <span>{item}</span>
                            </div>
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
};

export default function CandidateApplication() {
    useDocumentTitle('Application Report Card');
    const { id } = useParams();
    const navigate = useNavigate();
    const toast = useToast();
    const [detail, setDetail] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [actionError, setActionError] = useState('');
    const [activeTab, setActiveTab] = useState('report');
    const [busy, setBusy] = useState(false);

    // Modal states
    const [showWithdrawModal, setShowWithdrawModal] = useState(false);
    const [showDeleteModal, setShowDeleteModal] = useState(false);

    const load = async (silent = false) => {
        if (!silent) setLoading(true);
        setError('');
        try {
            setDetail(await applicationDetail(id));
        } catch (err) {
            if (!silent) setError(err.message);
        } finally {
            if (!silent) setLoading(false);
        }
    };

    useEffect(() => {
        load();

        // Polling so changes from recruiter are visible right away
        const interval = setInterval(() => {
            if (document.visibilityState === 'visible') {
                load(true);
            }
        }, 8000);

        return () => clearInterval(interval);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [id]);

    const analysis = useMemo(() => {
        if (!detail) return null;
        return detail.analysis || null;
    }, [detail]);

    const extractionFailed = useMemo(
        () => detail?.events?.some((event) => event.action === 'extraction_failed'),
        [detail]
    );

    const openResume = async () => {
        setActionError('');
        // Pre-open synchronously on user gesture so mobile/Safari browsers do not block the post-await tab.
        // Avoid 'noopener,noreferrer' in windowFeatures because it forces window.open() to return null.
        const popup = window.open('', '_blank');
        if (popup) {
            popup.opener = null;
        }
        try {
            const result = await applicationResumeUrl(id);
            if (popup && !popup.closed) {
                popup.location.href = result.url;
            } else {
                const anchor = document.createElement('a');
                anchor.href = result.url;
                anchor.target = '_blank';
                anchor.rel = 'noopener noreferrer';
                document.body.appendChild(anchor);
                anchor.click();
                anchor.remove();
            }
        } catch (err) {
            if (popup && !popup.closed) {
                popup.close();
            }
            setActionError(err.message);
            toast.error(err.message, 'Failed to open resume');
        }
    };

    const handleConfirmWithdraw = async () => {
        setBusy(true);
        setActionError('');
        try {
            await withdrawApplication(id);
            toast.success('Application withdrawn successfully', 'Withdrawn');
            setShowWithdrawModal(false);
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Withdrawal Failed');
        } finally {
            setBusy(false);
        }
    };

    const handleConfirmDelete = async () => {
        setBusy(true);
        setActionError('');
        try {
            await deleteApplication(id);
            toast.success('Application permanently deleted', 'Deleted');
            setShowDeleteModal(false);
            navigate('/dashboard');
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Deletion Failed');
            setBusy(false);
        }
    };

    if (loading) {
        return (
            <div className="page">
                <CandidateDetailSkeleton isCandidate />
            </div>
        );
    }

    if (error || !detail?.application) {
        return (
            <div className="page">
                <Alert>{error || 'Application not found.'}</Alert>
                <Button variant="outline" onClick={() => navigate('/dashboard')}>
                    &larr; Back to dashboard
                </Button>
            </div>
        );
    }

    const { application, job } = detail;
    const canWithdraw =
        !['Withdrawn', 'Rejected'].includes(application.decision_status) &&
        application.current_stage !== 'Offer';
    const tabs = [
        { id: 'report', label: 'Report card' },
        { id: 'progress', label: 'Timeline' },
    ];

    return (
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
            <Link to="/dashboard" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900 transition mb-4">
                &larr; My applications
            </Link>

            <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6 flex flex-col md:flex-row md:items-center justify-between gap-6">
                <div>
                    <span className="inline-block px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-slate-100 text-slate-700 mb-2 border border-slate-200">
                        {job?.title || application.role_title}
                    </span>
                    <h1 className="text-2xl sm:text-3xl font-extrabold text-slate-900 tracking-tight">
                        Screening report card
                    </h1>
                    <div className="flex items-center gap-2.5 text-xs text-slate-500 mt-2 flex-wrap font-medium">
                        <Badge status={application.decision_status} />
                        {application.ats_band ? <span>{application.ats_band}</span> : null}
                        <span>&bull;</span>
                        <span>Stage: {application.current_stage}</span>
                        <span>&bull;</span>
                        <span>Applied {formatDate(application.created_at)}</span>
                    </div>
                </div>
                <div className="flex flex-wrap items-center justify-between sm:justify-end gap-4 sm:gap-6">
                    <ScoreCircle value={application.overall_score} />
                    <div className="flex flex-wrap sm:flex-col gap-2">
                        <button
                            type="button"
                            onClick={openResume}
                            className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Download Resume
                        </button>
                        {canWithdraw ? (
                            <button
                                type="button"
                                onClick={() => setShowWithdrawModal(true)}
                                disabled={busy}
                                className="px-3.5 py-1.5 text-xs font-medium text-slate-600 hover:text-slate-900 bg-slate-100 hover:bg-slate-200 rounded-lg transition cursor-pointer"
                            >
                                Withdraw
                            </button>
                        ) : null}
                        <button
                            type="button"
                            onClick={() => setShowDeleteModal(true)}
                            disabled={busy}
                            className="px-3.5 py-1.5 text-xs font-semibold text-rose-600 hover:text-rose-800 hover:bg-rose-50 border border-rose-200 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Delete
                        </button>
                    </div>
                </div>
            </section>

            {actionError ? <Alert>{actionError}</Alert> : null}
            {(() => {
                const recruiterReason = detail?.events
                    ?.slice()
                    ?.reverse()
                    ?.find((e) => e.action === 'status_changed' && e.metadata?.reason)?.metadata?.reason;
                const round2 = (detail?.rounds || []).find((r) => r.round_number === 2);
                return (
                    <StatusBanner
                        application={application}
                        analysis={analysis}
                        recruiterReason={recruiterReason}
                        round2={round2}
                        onQuizReady={() => load(true)}
                    />
                );
            })()}

            {extractionFailed ? (
                <Alert tone="warning">
                    No readable text was found in this file. Withdraw and apply
                    again with a standard text-based PDF or DOCX file.
                </Alert>
            ) : null}

            {analysis?.candidate_feedback?.language_warning ? (
                <Alert tone="warning">
                    {analysis.candidate_feedback.language_warning}
                </Alert>
            ) : null}

            {analysis && analysis.ai_succeeded === false ? (
                <Alert tone="warning">
                    AI narrative extraction was temporarily unavailable for this resume, so this report uses deterministic ATS scoring only.
                </Alert>
            ) : null}

            {!analysis ? (
                <div className="space-y-6">
                    <EmptyState title="Report is not ready">
                        {extractionFailed
                            ? 'This application has no ATS report because no readable text was found.'
                            : 'The screening report is still being prepared.'}
                    </EmptyState>
                    <ProgressTimeline rounds={detail.rounds} events={detail.events} />
                </div>
            ) : (
                <div className="space-y-6">
                    <Tabs tabs={tabs} active={activeTab} onChange={setActiveTab} />
                    {activeTab === 'report' ? (
                        <div className="space-y-6">
                            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                                <ScoreBreakdown analysis={analysis} />
                                <SkillsCard analysis={analysis} />
                            </div>
                            <ResumeFeedbackSection analysis={analysis} />
                            {analysis.final_report && Object.keys(analysis.final_report).length > 0 && (
                                <FinalReportSection report={analysis.final_report} />
                            )}
                        </div>
                    ) : null}
                    {activeTab === 'progress' ? (
                        <div>
                            <ProgressTimeline rounds={detail.rounds} events={detail.events} />
                        </div>
                    ) : null}
                </div>
            )}

            {/* Animated Confirm Dialog for Withdrawal */}
            <ConfirmModal
                isOpen={showWithdrawModal}
                onClose={() => setShowWithdrawModal(false)}
                onConfirm={handleConfirmWithdraw}
                title="Withdraw Application?"
                subtitle="Candidate Decision"
                confirmText={busy ? "Withdrawing..." : "Withdraw Application"}
                cancelText="Keep Application Active"
                tone="warning"
                busy={busy}
            >
                <div className="flex flex-col gap-3.5">
                    <div className="p-3.5 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs leading-relaxed">
                        <strong>Withdrawing halts all active review.</strong> Your profile will be removed from consideration for this opening.
                    </div>
                    <p className="m-0 text-xs text-slate-500 leading-relaxed">
                        You may submit a new application for this role or explore other positions anytime.
                    </p>
                </div>
            </ConfirmModal>

            {/* Animated Confirm Dialog for Permanent Deletion */}
            <ConfirmModal
                isOpen={showDeleteModal}
                onClose={() => setShowDeleteModal(false)}
                onConfirm={handleConfirmDelete}
                title="Permanently Delete Application?"
                subtitle="Irreversible Data Purge"
                confirmText={busy ? "Deleting Record..." : "Delete Permanently"}
                cancelText="Cancel, Keep Application"
                tone="danger"
                busy={busy}
            >
                <div className="flex flex-col gap-3.5">
                    <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-900 text-xs leading-relaxed">
                        <strong>Warning: This action is permanent and cannot be undone.</strong> Your uploaded resume file, deterministic ATS scores, AI evaluation report, and technical assessment history will be completely removed.
                    </div>
                    <p className="m-0 text-xs text-slate-500 leading-relaxed">
                        Deleting an application starts a 90-day cooldown before you can re-apply to this role.
                    </p>
                </div>
            </ConfirmModal>
        </div>
    );
}
