import React, { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
    addRecruiterNote,
    adminPurgeApplication,
    advanceCandidateToRound3,
    clearProctoringCache,
    extendCandidateOffer,
    inviteToFinalInterview,
    reconductRound,
    recordRound3Decision,
    recruiterDetail,
    recruiterResumeUrl,
    rejectWithFeedback,
    updateApplicationStatus,
} from '../api';
import Round3HRReportModal from '../components/Round3HRReportModal';
import SnapshotsViewerModal from '../components/SnapshotsViewerModal';
import {
    ConstructiveRejectionModal,
    FinalInterviewModal,
} from '../components/InterviewFeedbackModals';
import {
    AIInsightSection,
    FinalReportSection,
    ProgressTimeline,
    ResumeFeedbackSection,
    ScoreBreakdown,
    SkillsCard,
} from '../components/AnalysisComponents';
import { ProctoringReportPanel } from '../components/ProctoringReportPanel';
import {
    Alert,
    Badge,
    Button,
    Card,
    EmptyState,
    ScoreCircle,
    CandidateDetailSkeleton,
    Tabs,
    formatDate,
    formatDateTime,
    formatScore,
} from '../components/Shared';
import { ConfirmModal, PromptModal } from '../components/Modal';
import { ScreeningGuide } from '../components/ScreeningGuide';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { useDocumentTitle } from '../lib/useDocumentTitle';
import { isRound3Evaluating } from '../lib/round3Interview';

export default function RecruiterApplication() {
    useDocumentTitle('Candidate Review');
    const { id } = useParams();
    const navigate = useNavigate();
    const { role } = useAuth();
    const toast = useToast();
    const [detail, setDetail] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [actionError, setActionError] = useState('');
    const [activeTab, setActiveTab] = useState('report');
    const [proctoringRound, setProctoringRound] = useState('round2');
    const [busy, setBusy] = useState(false);
    const [note, setNote] = useState('');

    // Animated Dialog states
    const [statusModal, setStatusModal] = useState({ isOpen: false, status: '' });
    const [showPurgeModal, setShowPurgeModal] = useState(false);
    const [showPromoteModal, setShowPromoteModal] = useState(false);
    const [showOfferModal, setShowOfferModal] = useState(false);
    const [showFeedbackRejectionModal, setShowFeedbackRejectionModal] = useState(false);
    const [showHRReportModal, setShowHRReportModal] = useState(false);
    const [showSnapshotsModal, setShowSnapshotsModal] = useState(false);
    const [showRound2Breakdown, setShowRound2Breakdown] = useState(false);
    const [round3DecisionModal, setRound3DecisionModal] = useState({ isOpen: false, decision: 'Passed' });
    const [showReconductModal, setShowReconductModal] = useState(false);
    const [reconductRoundNum, setReconductRoundNum] = useState(null);
    const [reconductReason, setReconductReason] = useState('');
    const [reconducting, setReconducting] = useState(false);

    const statusOptions = useMemo(() => {
        const analysis = detail?.analysis;
        if (statusModal.status === 'Rejected') {
            const missing = Array.isArray(analysis?.missing_skills) ? analysis.missing_skills : [];
            const missingSnippet = missing.length > 0 ? ` (${missing.slice(0, 3).join(', ')})` : '';
            return [
                `Missing core technical skills${missingSnippet}`,
                'Insufficient professional experience (year requirement not met)',
                'Interview slots are full / Position filled for this batch',
                'Technical project portfolio lacks sufficient depth or complexity',
                'Profile more suitable for a different or future opening',
            ];
        }
        if (statusModal.status === 'Shortlisted') {
            return [
                'Exemplary technical skills match and strong relevant experience',
                'Sound project portfolio demonstrating hands-on architectural depth',
                'High ATS score and verified domain competencies',
            ];
        }
        if (statusModal.status === 'On Hold') {
            return [
                'Strong background, pending comparison with remaining candidate pool',
                'Solid core skills, awaiting review from engineering lead',
                'Potential match, holding for additional interviewer bandwidth',
            ];
        }
        return [];
    }, [statusModal.status, detail?.analysis]);

    const load = async (silent = false) => {
        if (!silent) setLoading(true);
        setError('');
        try {
            setDetail(await recruiterDetail(id));
        } catch (err) {
            if (!silent) setError(err.message);
        } finally {
            if (!silent) setLoading(false);
        }
    };

    useEffect(() => {
        load();

        const syncNow = () => {
            if (document.visibilityState === 'visible') {
                load(true);
            }
        };

        const interval = setInterval(syncNow, 5000);
        window.addEventListener('focus', syncNow);
        document.addEventListener('visibilitychange', syncNow);

        return () => {
            clearInterval(interval);
            window.removeEventListener('focus', syncNow);
            document.removeEventListener('visibilitychange', syncNow);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [id]);

    const openResume = async () => {
        setActionError('');
        try {
            const result = await recruiterResumeUrl(id);
            window.open(result.url, '_blank', 'noopener,noreferrer');
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Failed to open resume');
        }
    };

    const handleOpenStatusModal = (status) => {
        setStatusModal({ isOpen: true, status });
    };

    const handleConfirmStatusChange = async (reason) => {
        const { status } = statusModal;
        setBusy(true);
        setActionError('');
        try {
            await updateApplicationStatus(id, status, reason || null);
            toast.success(`Candidate status moved to "${status}"`, 'Status Updated');
            setStatusModal({ isOpen: false, status: '' });
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Update Failed');
        } finally {
            setBusy(false);
        }
    };

    const submitNote = async (event) => {
        event.preventDefault();
        if (!note.trim()) return;
        setBusy(true);
        setActionError('');
        try {
            await addRecruiterNote(id, note.trim());
            toast.success('Internal note added for hiring team', 'Note Saved');
            setNote('');
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Failed to Add Note');
        } finally {
            setBusy(false);
        }
    };

    const handleConfirmPurge = async () => {
        setBusy(true);
        setActionError('');
        try {
            await adminPurgeApplication(id);
            toast.success('Candidate application permanently deleted', 'Deleted');
            setShowPurgeModal(false);
            navigate('/recruiter');
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Deletion Failed');
            setBusy(false);
        }
    };

    const handleConfirmPromoteToRound3 = async (reason) => {
        setBusy(true);
        setActionError('');
        try {
            await advanceCandidateToRound3(id, reason || null);
            toast.success('Candidate successfully advanced to Round 3 (Interview)!', 'Promoted to Interview');
            setShowPromoteModal(false);
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Promotion Failed');
        } finally {
            setBusy(false);
        }
    };

    const handleConfirmFinalInterview = async (payload) => {
        setBusy(true);
        setActionError('');
        try {
            await inviteToFinalInterview(id, payload);
            toast.success(
                `Final Interview invitation and offer email dispatched to ${detail?.candidate?.full_name || 'candidate'}!`,
                'Interview Scheduled & Offer Extended'
            );
            setShowOfferModal(false);
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Failed to Schedule Interview');
        } finally {
            setBusy(false);
        }
    };

    const handleRecordRound3Decision = async (reason) => {
        const { decision } = round3DecisionModal;
        setBusy(true);
        setActionError('');
        try {
            await recordRound3Decision(
                id,
                decision,
                reason || null,
                decision === 'Passed' && round3NeedsOfferOverride ? reason || null : null
            );
            toast.success(
                `Round 3 decision recorded as ${decision}.`,
                'Final Decision Saved'
            );
            setRound3DecisionModal({ isOpen: false, decision: 'Passed' });
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Could Not Record Decision');
        } finally {
            setBusy(false);
        }
    };

    const handleConfirmConstructiveRejection = async (payload) => {
        setBusy(true);
        setActionError('');
        try {
            await rejectWithFeedback(id, payload);
            toast.success(
                `Application marked as Rejected and constructive feedback report sent to ${detail?.candidate?.full_name || 'candidate'}.`,
                'Feedback Dispatched'
            );
            setShowFeedbackRejectionModal(false);
            await load();
        } catch (err) {
            setActionError(err.message);
            toast.error(err.message, 'Rejection Failed');
        } finally {
            setBusy(false);
        }
    };

    const handleOpenReconduct = (roundNum) => {
        setReconductRoundNum(roundNum);
        setReconductReason('');
        setShowReconductModal(true);
    };

    const handleConfirmReconductRound = async () => {
        if (!reconductRoundNum) return;
        const reason = reconductReason.trim();
        if (!reason) {
            toast.error(
                'Write a reason before reconducting a round. It is stored in the audit log.',
                'Reason Required'
            );
            return;
        }
        setReconducting(true);
        try {
            await reconductRound(id, {
                round_number: reconductRoundNum,
                reason,
            });
            toast.success(
                `Round ${reconductRoundNum} assessment was successfully reset. The candidate can now re-enter.`,
                'Round Reset & Reconducted'
            );
            setShowReconductModal(false);
            setReconductReason('');
            clearProctoringCache();
            await load();
        } catch (err) {
            toast.error(err.message, 'Failed to Reconduct Round');
        } finally {
            setReconducting(false);
        }
    };

    if (loading) {
        return (
            <div className="page">
                <CandidateDetailSkeleton />
            </div>
        );
    }

    if (error || !detail) {
        return (
            <div className="page">
                <Alert>{error || 'Application not found.'}</Alert>
                <Button variant="outline" onClick={() => navigate('/recruiter')}>
                    &larr; Back to candidates
                </Button>
            </div>
        );
    }

    const { application, job, candidate, analysis, rounds, events, notes } = detail;
    const extractionFailed = events?.some((event) => event.action === 'extraction_failed');

    const round1 = (rounds || []).find((r) => r.round_number === 1);
    const round2 = (rounds || []).find((r) => r.round_number === 2);
    const round3 = (rounds || []).find((r) => r.round_number === 3);

    const round2Details = round2?.details || {};
    const round2Completed = Boolean(
        round2?.completed_at ||
        (round2?.score !== null && round2?.score !== undefined) ||
        round2Details?.completed_at ||
        (round2Details?.score !== null && round2Details?.score !== undefined) ||
        ['Passed', 'Failed', 'Under Review'].includes(round2?.round_status)
    );
    const isRound2UnderReview = round2?.round_status === 'Under Review' || round2Details?.round_status === 'Under Review';
    const isRound2Passed = round2?.round_status === 'Passed' || round2Details?.round_status === 'Passed';
    const canPromoteToRound3 =
        Boolean(round2Completed && !isRound2Passed) &&
        application.current_stage !== 'Interview' &&
        application.current_stage !== 'Offer' &&
        application.decision_status !== 'Rejected' &&
        application.decision_status !== 'Withdrawn';

    const round3Details = round3?.details || {};
    const round3PassMark = Number(round3?.pass_mark ?? round3Details?.pass_mark ?? 65);
    const round3Proctoring = round3Details.proctoring || {};
    const round3AttemptId = detail?.hr_attempt?.id || (round3 ? application.id : null);
    const proctoringSeverity = detail?.hr_attempt?.proctoring_severity || round3Proctoring.severity;
    const round3Evaluating = isRound3Evaluating(round3);
    const round3Completed = Boolean(
        !round3Evaluating &&
        (round3?.completed_at ||
            round3Details.completed_at ||
            (round3?.score !== null && round3?.score !== undefined) ||
            (round3Details?.score !== null && round3Details?.score !== undefined) ||
            ['Passed', 'Failed', 'Completed', 'Under Review'].includes(round3?.round_status))
    );
    const r3Score = round3?.score ?? round3Details?.overall_score ?? round3Details?.score ?? null;
    const isRound3Passed =
        round3?.round_status === 'Passed' || round3Details.final_decision === 'Passed';
    const isRound3Failed =
        round3?.round_status === 'Failed' || round3Details.final_decision === 'Failed';
    const isRound3UnderReview = round3Completed && !isRound3Passed && !isRound3Failed;
    const round3RiskSeverity = String(
        detail?.hr_attempt?.proctoring_severity || round3Proctoring.severity || ''
    ).toUpperCase();
    const round3NeedsOfferOverride = Boolean(
        round3Completed &&
        (r3Score === null ||
            r3Score === undefined ||
            Number(r3Score) < round3PassMark ||
            ['HIGH', 'CRITICAL'].includes(round3RiskSeverity) ||
            isRound3Failed)
    );

    // The backend owns composite weighting and missing-round handling. The UI
    // only renders the fields it returns so no screen can drift from it.
    const compositeBreakdown = application.composite_breakdown || {};
    const r1Score =
        compositeBreakdown.round_1_ats?.score ??
        round1?.score ??
        application?.overall_score ??
        null;
    const r2Score =
        compositeBreakdown.round_2_tech?.score ??
        round2?.score ??
        null;
    const compositeScore = application.composite_score ?? null;
    const compositeProvisional = Boolean(application.composite_provisional);
    const compositeLabel = application.composite_label || (compositeProvisional ? 'Provisional' : 'Final');
    const compositeMissingRounds = application.composite_missing_rounds || [];
    const compositeWeightCoverage = application.composite_weight_coverage_pct;

    const canExtendOffer =
        round3Completed &&
        application.current_stage !== 'Offer' &&
        application.current_stage !== 'Closed' &&
        application.decision_status !== 'Rejected' &&
        application.decision_status !== 'Withdrawn';

    const hasProctoringFlags = Boolean(
        (round2Details?.proctoring?.phone_detected_count || 0) > 0 ||
        (round2Details?.proctoring?.multiple_persons_count || 0) > 0 ||
        round2Details?.proctoring?.integrity_flag ||
        (detail?.hr_attempt?.proctoring_risk_score || 0) >= 40 ||
        (round3Proctoring.risk_score || 0) >= 40 ||
        ['CRITICAL', 'HIGH'].includes(detail?.hr_attempt?.proctoring_severity) ||
        ['CRITICAL', 'HIGH'].includes(round3Proctoring.severity)
    );

    const tabs = [
        { id: 'report', label: 'Report card' },
        { id: 'progress', label: 'Progress' },
        { id: 'notes', label: `Notes${notes?.length ? ` (${notes.length})` : ''}` },
        { id: 'proctoring', label: `Proctoring${proctoringSeverity ? ` (${proctoringSeverity})` : ''}` },
    ];

    const app = application || {};

    return (
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
            <Link to="/recruiter" className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500 hover:text-slate-900 transition mb-4">
                &larr; Candidate pool
            </Link>

            <section className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6 flex flex-col md:flex-row md:items-center justify-between gap-6">
                <div>
                    <span className="inline-block px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-slate-100 text-slate-700 mb-2 border border-slate-200">
                        {job?.title || app.role_title}
                    </span>
                    <h1 className="text-2xl sm:text-3xl font-extrabold text-slate-900 tracking-tight">
                        {candidate?.full_name || 'Unnamed candidate'}
                    </h1>
                    <p className="text-xs text-slate-500 mt-1">
                        {candidate?.email ? (
                            <a href={`mailto:${candidate.email}`} className="text-indigo-600 hover:underline">
                                {candidate.email}
                            </a>
                        ) : (
                            'No email on file'
                        )}
                        {detail.screening?.phone ? (
                            <>
                                <span className="mx-2 text-slate-300">&bull;</span>
                                <a href={`tel:${detail.screening.phone}`} className="text-slate-600 hover:underline">
                                    {detail.screening.phone}
                                </a>
                            </>
                        ) : null}
                    </p>
                    <div className="flex items-center gap-2.5 text-xs text-slate-500 mt-2 flex-wrap font-medium">
                        <Badge status={app.decision_status} />
                        {app.ats_band ? <span>{app.ats_band}</span> : null}
                        <span>&bull;</span>
                        <span>Stage: {app.current_stage}</span>
                        <span>&bull;</span>
                        <span>Applied {formatDate(app.created_at)}</span>
                    </div>
                </div>
                <div className="flex items-center gap-6">
                    <ScoreCircle value={app.overall_score} />
                    <div className="flex flex-col gap-2">
                        <button
                            type="button"
                            onClick={() => load(false)}
                            disabled={busy}
                            title="Refresh candidate data"
                            className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Refresh
                        </button>
                        <button
                            type="button"
                            onClick={openResume}
                            className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Resume
                        </button>
                        {role === 'admin' ? (
                            <button
                                type="button"
                                onClick={() => setShowPurgeModal(true)}
                                disabled={busy}
                                className="px-3.5 py-1.5 text-xs font-semibold text-rose-600 hover:text-rose-800 hover:bg-rose-50 border border-rose-200 rounded-lg transition shadow-2xs cursor-pointer"
                            >
                                Delete permanently
                            </button>
                        ) : null}
                    </div>
                </div>
            </section>

            {actionError ? <div className="mb-4"><Alert>{actionError}</Alert></div> : null}
            {extractionFailed ? (
                <div className="mb-4">
                    <Alert tone="warning">
                        No readable text was extracted from this resume. Ask the candidate for a text-based PDF or DOCX.
                    </Alert>
                </div>
            ) : null}

            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 mb-6">
                <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 flex flex-col justify-between">
                    <div>
                        <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">Decision</span>
                        <h2 className="text-xl font-bold text-slate-900 m-0">{application.decision_status}</h2>
                        <div className="grid grid-cols-2 gap-3 my-4 p-3 bg-slate-50 rounded-xl border border-slate-100 text-xs">
                            <div><small className="text-slate-400 block">ATS Score</small><strong className="text-sm font-bold text-slate-900">{formatScore(application.overall_score)}</strong></div>
                            <div>
                                <small className="text-slate-400 block">
                                    Composite {compositeProvisional ? '(Provisional)' : ''}
                                </small>
                                <strong className={`text-sm font-bold ${(compositeScore !== null && compositeScore !== undefined) ? 'text-indigo-600' : 'text-slate-900'}`}>{(compositeScore !== null && compositeScore !== undefined) ? `${compositeScore}%` : '\u2014'}</strong>
                                {compositeProvisional && compositeMissingRounds.length > 0 && (
                                    <span className="block text-2xs text-amber-700 mt-0.5">
                                        Round {compositeMissingRounds.join(', ')} pending
                                    </span>
                                )}
                            </div>
                            <div><small className="text-slate-400 block">Stage</small><strong className="text-sm font-bold text-slate-900">{application.current_stage}</strong></div>
                            <div><small className="text-slate-400 block">Review Band</small><strong className="text-sm font-bold text-slate-900">{application.ats_band || '\u2014'}</strong></div>
                        </div>
                    </div>
                    <div className="space-y-2">
                        {application.current_stage === 'Offer' ? (
                            <span className="inline-flex items-center px-3.5 py-1.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                Final Interview &amp; Offer Scheduled
                            </span>
                        ) : canExtendOffer ? (
                            <button
                                type="button"
                                onClick={() => setShowOfferModal(true)}
                                disabled={busy}
                                className="w-full px-4 py-2 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                                title="Schedule Final In-Person Interview and extend formal Job Offer"
                            >
                                Schedule Final Interview &amp; Offer
                            </button>
                        ) : null}
                        {canPromoteToRound3 && (
                            <button
                                type="button"
                                onClick={() => setShowPromoteModal(true)}
                                disabled={busy}
                                className="w-full px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                title="Advance candidate from Round 2 to Round 3 Interview"
                            >
                                Advance to Round 3
                            </button>
                        )}
                        <button
                            type="button"
                            onClick={() => handleOpenStatusModal('Shortlisted')}
                            disabled={busy || application.decision_status === 'Shortlisted' || application.decision_status === 'Withdrawn'}
                            className="w-full px-4 py-2 text-xs font-semibold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Shortlist
                        </button>
                        <button
                            type="button"
                            onClick={() => handleOpenStatusModal('On Hold')}
                            disabled={busy || application.decision_status === 'On Hold' || application.decision_status === 'Withdrawn'}
                            className="w-full px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Hold
                        </button>
                        <button
                            type="button"
                            onClick={() => {
                                if (round3Completed || round2Completed || application.current_stage !== 'ATS') {
                                    setShowFeedbackRejectionModal(true);
                                } else {
                                    handleOpenStatusModal('Rejected');
                                }
                            }}
                            disabled={busy || application.decision_status === 'Rejected' || application.decision_status === 'Withdrawn'}
                            className="w-full px-4 py-2 text-xs font-semibold text-rose-700 bg-rose-50 hover:bg-rose-100 border border-rose-200 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                            title={round3Completed ? 'Reject candidate and send constructive feedback report' : 'Reject application'}
                        >
                            Reject
                        </button>
                    </div>
                </div>

                <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 lg:col-span-2">
                    <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">Resume</span>
                    <h2 className="text-xl font-bold text-slate-900 mb-4">File details</h2>
                    <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
                        <div className="p-3 bg-slate-50 rounded-lg border border-slate-100">
                            <dt className="text-slate-500 font-medium mb-1">File</dt>
                            <dd className="font-semibold text-slate-900 truncate">{detail.resume?.original_filename || '\u2014'}</dd>
                        </div>
                        <div className="p-3 bg-slate-50 rounded-lg border border-slate-100">
                            <dt className="text-slate-500 font-medium mb-1">Uploaded</dt>
                            <dd className="font-semibold text-slate-900">{formatDate(detail.resume?.uploaded_at)}</dd>
                        </div>
                        <div className="p-3 bg-slate-50 rounded-lg border border-slate-100">
                            <dt className="text-slate-500 font-medium mb-1">Size</dt>
                            <dd className="font-semibold text-slate-900">{detail.resume?.size_bytes ? `${Math.round(detail.resume.size_bytes / 1024)} KB` : '\u2014'}</dd>
                        </div>
                        <div className="p-3 bg-slate-50 rounded-lg border border-slate-100">
                            <dt className="text-slate-500 font-medium mb-1">AI model</dt>
                            <dd className="font-semibold text-slate-900">{analysis?.ai_model || 'Rules only'}</dd>
                        </div>
                    </dl>
                </div>
            </div>

            <ScreeningGuide
                screening={detail.screening}
                score={application.overall_score}
                compact
            />

            {/* Latest round first: composite index, then Round 3, then Round 2. */}
            <div className="flex flex-col">
            {round2 && !round2Completed && (
                <div className="order-3 bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6">
                    <div className="flex justify-between items-start flex-wrap gap-4">
                        <div>
                            <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">
                                Round 2 Technical Assessment
                            </span>
                            <h2 className="text-lg font-bold text-slate-900">Technical Quiz &amp; Coding Assessment</h2>
                            <div className="flex gap-2 items-center mt-2 flex-wrap">
                                <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold bg-amber-50 text-amber-700 border border-amber-200">
                                    Assessment Pending Candidate Submission
                                </span>
                                <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-600 border border-slate-200">
                                    20 Questions (18 Domain + 2 Applied DSA)
                                </span>
                            </div>
                        </div>
                        <div className="text-right">
                            <strong className="text-2xl font-bold text-slate-400">Pending</strong>
                            <span className="block text-xs text-slate-500 mt-0.5">
                                {round2Details.expires_at ? `Window active until ${formatDate(round2Details.expires_at)}` : 'Awaiting candidate start'}
                            </span>
                        </div>
                    </div>
                    <p className="text-xs text-slate-500 mt-3 leading-relaxed">
                        The candidate has been shortlisted and invited to Round 2. Once they complete the timed technical quiz and code execution sandbox, automated scoring and proctoring telemetry will populate here.
                    </p>
                </div>
            )}

            {round2Completed && (
                <div className="order-3 bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6">
                    <div className="flex justify-between items-start flex-wrap gap-4">
                        <div>
                            <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">
                                Round 2 Technical Assessment
                            </span>
                            <h2 className="text-lg font-bold text-slate-900">Technical Quiz &amp; Code Submissions</h2>
                            <div className="flex gap-2 items-center mt-2 flex-wrap">
                                <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold ${
                                    isRound2Passed
                                        ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                        : isRound2UnderReview
                                          ? 'bg-amber-50 text-amber-700 border border-amber-200'
                                          : 'bg-rose-50 text-rose-700 border border-rose-200'
                                }`}>
                                    {isRound2Passed
                                        ? (round2Details.promoted_by_recruiter ? 'Passed (Recruiter Review)' : 'Passed (80%+)')
                                        : isRound2UnderReview
                                          ? 'Under Review (Discretionary)'
                                          : 'Below Cutoff (<60%)'}
                                </span>
                                {(round2Details.criteria_tags || []).map((tag, i) => (
                                    <span key={i} className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-50 text-emerald-700 border border-emerald-200">
                                        {tag}
                                    </span>
                                ))}
                                {round2Details.promoted_by_recruiter && (
                                    <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                        ✓ Advanced to Round 3 by Recruiter
                                    </span>
                                )}
                            </div>
                        </div>
                        <div className="flex items-center gap-4">
                            <div className="text-right">
                                <strong className={`text-2xl font-black ${
                                    isRound2Passed
                                        ? 'text-emerald-600'
                                        : isRound2UnderReview
                                          ? 'text-amber-600'
                                          : 'text-rose-600'
                                }`}>
                                    {formatScore(round2.score)}%
                                </strong>
                                <span className="block text-xs text-slate-500 mt-0.5">
                                    Passing Mark: 80%
                                </span>
                            </div>
                            <button
                                type="button"
                                onClick={() => handleOpenReconduct(2)}
                                disabled={busy}
                                className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                title="Reset Round 2 assessment and allow candidate to retake"
                            >
                                Reconduct Round 2
                            </button>
                            {canPromoteToRound3 && (
                                <button
                                    type="button"
                                    onClick={() => setShowPromoteModal(true)}
                                    disabled={busy}
                                    className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                >
                                    Advance to Round 3
                                </button>
                            )}
                        </div>
                    </div>

                    {round2Details?.issue_pending && (
                        <div className="mt-3.5 p-3.5 rounded-lg bg-amber-50 border border-amber-300 text-xs text-amber-900 flex justify-between items-center flex-wrap gap-2">
                            <div>
                                <strong className="font-bold text-amber-950">⚠️ Candidate Reported Technical Issue: </strong>
                                <span>{round2Details.latest_issue_report?.description || 'Candidate reported an interruption during technical assessment.'}</span>
                                <small className="block text-amber-700 mt-0.5">Reported: {formatDateTime(round2Details.latest_issue_report?.reported_at)}</small>
                            </div>
                            <button
                                type="button"
                                onClick={() => handleOpenReconduct(2)}
                                className="px-3 py-1.5 bg-amber-700 hover:bg-amber-800 text-white rounded font-semibold text-xs shadow-sm cursor-pointer"
                            >
                                Approve &amp; Reconduct Round 2
                            </button>
                        </div>
                    )}

                    {round2Details.recruiter_override_reason && (
                        <div className="mt-3.5 p-3 rounded-lg bg-indigo-50/60 border-l-4 border-indigo-500 text-xs text-slate-800">
                            <strong className="font-semibold text-indigo-950">Recruiter Justification: </strong>
                            <span className="text-slate-700">{round2Details.recruiter_override_reason}</span>
                            {round2Details.promoted_by && (
                                <small className="block mt-1 text-slate-500">
                                    By {round2Details.promoted_by} &bull; {formatDateTime(round2Details.promoted_at)}
                                </small>
                            )}
                        </div>
                    )}

                    <div className="mt-4 p-3 rounded-lg bg-slate-50 border border-slate-100 flex gap-6 flex-wrap text-xs text-slate-600 font-medium">
                        <span>
                            Points Earned: <strong className="text-slate-900">{round2Details.earned_points || 0} / {round2Details.total_points || 0} pts</strong>
                        </span>
                        {round2Details.coding_stats && (
                            <span>
                                Coding Challenge: <strong className="text-slate-900">{round2Details.coding_stats.all_passed ? '100% Tests Passed' : `${round2Details.coding_stats.earned_points} / ${round2Details.coding_stats.total_points} pts`}</strong>
                            </span>
                        )}
                        <span>
                            Completed: <strong className="text-slate-900">{formatDateTime(round2.completed_at)}</strong>
                        </span>
                    </div>

                    {/* Proctoring & Assessment Integrity Report */}
                    {round2Details.proctoring && (
                        <div className={`mt-3 p-3.5 rounded-lg border flex items-center justify-between flex-wrap gap-3 ${
                            round2Details.proctoring.integrity_badge === 'bad'
                                ? 'bg-rose-50/70 border-rose-200 text-rose-900'
                                : round2Details.proctoring.integrity_badge === 'warn'
                                  ? 'bg-amber-50/70 border-amber-200 text-amber-900'
                                  : 'bg-emerald-50/70 border-emerald-200 text-emerald-900'
                        }`}>
                            <div>
                                <div className="font-semibold text-xs text-slate-900">
                                    Proctoring Integrity: {round2Details.proctoring.integrity_status || 'Verified Clean'}
                                </div>
                                <div className="text-xs text-slate-500 mt-0.5">
                                    Tab Switches: <strong className="text-slate-700">{round2Details.proctoring.tab_switches || 0}</strong> &bull;
                                    External Pastes: <strong className="text-slate-700">{round2Details.proctoring.paste_events || 0}</strong> &bull;
                                    Fullscreen Exits: <strong className="text-slate-700">{round2Details.proctoring.fullscreen_exits || 0}</strong>
                                    {round2Details.proctoring.webcam_proctored && (
                                        <>
                                            &bull; Mobile Phones: <strong className={round2Details.proctoring.phone_detected_count > 0 ? 'text-rose-600 font-bold' : 'text-slate-700'}>{round2Details.proctoring.phone_detected_count || 0}</strong> &bull;
                                            Secondary Persons: <strong className={round2Details.proctoring.multiple_persons_count > 0 ? 'text-rose-600 font-bold' : 'text-slate-700'}>{round2Details.proctoring.multiple_persons_count || 0}</strong>
                                        </>
                                    )}
                                </div>
                            </div>

                            <div className="flex items-center gap-2.5">
                                <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ${
                                    round2Details.proctoring.integrity_flag
                                        ? 'bg-rose-100 text-rose-700 border border-rose-300'
                                        : 'bg-emerald-100 text-emerald-700 border border-emerald-300'
                                }`}>
                                    {round2Details.proctoring.integrity_flag ? 'Flagged for Recruiter Review' : 'Integrity Clear'}
                                </span>
                                <button
                                    type="button"
                                    onClick={() => {
                                        setProctoringRound('round2');
                                        setShowSnapshotsModal(true);
                                        setActiveTab('proctoring');
                                    }}
                                    className="text-xs font-semibold text-indigo-600 hover:text-indigo-800 underline transition cursor-pointer"
                                >
                                    View Snapshots &rarr;
                                </button>
                            </div>
                        </div>
                    )}

                    <div className="mt-4">
                        <button
                            type="button"
                            onClick={() => setShowRound2Breakdown((v) => !v)}
                            className="px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            {showRound2Breakdown
                                ? 'Hide Code & Assessment Answers'
                                : `Inspect Code Submissions & Answers (${(round2Details.breakdown || []).length})`}
                        </button>
                    </div>
                    {showRound2Breakdown && (
                        <div className="mt-4 space-y-3">
                            {(round2Details.breakdown || []).map((q, idx) => (
                                <div
                                    key={q.id || idx}
                                    className={`p-4 rounded-xl border ${
                                        q.is_correct
                                            ? 'bg-slate-50/70 border-slate-200'
                                            : 'bg-rose-50/30 border-rose-200'
                                    }`}
                                >
                                    <div className="flex justify-between items-center mb-2 flex-wrap gap-2">
                                        <div className="flex items-center gap-2">
                                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                                                Q{idx + 1} &bull; {q.type === 'coding' ? 'Applied Coding' : 'MCQ'}
                                            </span>
                                            <strong className="text-xs font-bold text-slate-900">{q.title || q.topic || `Question ${idx + 1}`}</strong>
                                        </div>
                                        <div className="flex items-center gap-2">
                                            <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-semibold ${
                                                q.is_correct ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : 'bg-amber-50 text-amber-700 border border-amber-200'
                                            }`}>
                                                {q.points_earned} / {q.points_possible} pts
                                            </span>
                                            {q.type === 'coding' && (
                                                <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-slate-100 text-slate-600 border border-slate-200">
                                                    {q.hidden_total ? (
                                                        <>Sample: {q.public_passed || 0}/{q.public_total || 0} &bull; Secret: {q.hidden_passed || 0}/{q.hidden_total || 0}</>
                                                    ) : (
                                                        <>Tests: {q.tests_passed} / {q.total_tests}</>
                                                    )}
                                                </span>
                                            )}
                                        </div>
                                    </div>

                                    {q.type === 'coding' ? (
                                        <div>
                                            <div className="text-xs text-slate-500 mb-1.5 font-medium">
                                                Candidate solution submitted in <strong className="text-slate-800">{q.language || 'javascript'}</strong>:
                                            </div>
                                            <pre className="bg-slate-900 text-sky-400 p-3.5 rounded-lg overflow-x-auto text-xs font-mono border border-slate-800 m-0">
                                                <code>{q.code_submitted || '// No code submitted'}</code>
                                            </pre>

                                            {q.hidden_results_summary?.length > 0 && (
                                                <div className="mt-2.5 p-2.5 rounded-lg bg-slate-100/80 border border-slate-200">
                                                    <div className="text-xs font-semibold text-slate-700 mb-1.5">
                                                        Secret Edge Tests Verification (Anti-Hardcoding Audit):
                                                    </div>
                                                    <div className="flex gap-1.5 flex-wrap">
                                                        {q.hidden_results_summary.map((hr, hrIdx) => (
                                                            <span
                                                                key={hr.id || hrIdx}
                                                                className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${
                                                                    hr.passed ? 'bg-emerald-100 text-emerald-800 border border-emerald-200' : 'bg-rose-100 text-rose-800 border border-rose-200'
                                                                }`}
                                                                title={hr.error || (hr.passed ? 'Passed edge case' : 'Failed')}
                                                            >
                                                                {hr.passed ? '✓' : '✗'} {hr.description}
                                                            </span>
                                                        ))}
                                                    </div>
                                                </div>
                                            )}
                                        </div>
                                    ) : (
                                        <div className="text-xs">
                                            <div className={`mb-1 font-semibold ${q.is_correct ? 'text-emerald-700' : 'text-rose-700'}`}>
                                                {q.is_correct ? '✓ Selected Correct Option' : '✗ Selected Incorrect Option'}
                                            </div>
                                            {q.explanation && (
                                                <div className="text-slate-600 text-xs">
                                                    <strong className="text-slate-700">Explanation:</strong> {q.explanation}
                                                </div>
                                            )}
                                        </div>
                                    )}
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            )}

            {/* Round 3: AI HR Interview & Integrity Card */}
            {(round3 || application.current_stage === 'Interview' || application.current_stage === 'Offer') && (
                <div className="order-2 bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6">
                    <div className="flex justify-between items-start flex-wrap gap-4">
                        <div>
                            <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">
                                Round 3 HR Interview &amp; Integrity
                            </span>
                            <h2 className="text-lg font-bold text-slate-900">Spoken Audio &amp; Proctoring Assessment</h2>
                            <div className="flex gap-2 items-center mt-2 flex-wrap">
                                <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold ${
                                    round3Evaluating
                                        ? 'bg-amber-50 text-amber-700 border border-amber-200'
                                        : isRound3Passed
                                        ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                        : isRound3Failed
                                          ? 'bg-rose-50 text-rose-700 border border-rose-200'
                                          : isRound3UnderReview
                                            ? 'bg-amber-50 text-amber-700 border border-amber-200'
                                            : 'bg-slate-100 text-slate-600 border border-slate-200'
                                }`}>
                                    {round3Evaluating
                                        ? 'Still Evaluating (AI Background)'
                                        : isRound3Passed
                                        ? 'Passed (Recruiter Decision)'
                                        : isRound3Failed
                                          ? 'Failed (Recruiter Decision)'
                                          : isRound3UnderReview
                                            ? 'Under Recruiter Review'
                                            : 'Pending Candidate Attendance'}
                                </span>
                                {round3Evaluating ? (
                                    <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-semibold bg-amber-50 text-amber-700 border border-amber-200">
                                        <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-amber-500" />
                                        Evaluation in progress
                                    </span>
                                ) : (
                                    round3Details.ai_recommendation && (
                                        <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ${
                                            round3Details.ai_recommendation === 'Advance'
                                                ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                                : round3Details.ai_recommendation === 'Hold'
                                                  ? 'bg-amber-50 text-amber-700 border border-amber-200'
                                                  : 'bg-rose-50 text-rose-700 border border-rose-200'
                                        }`}>
                                            Recommendation: {round3Details.ai_recommendation}
                                        </span>
                                    )
                                )}
                                {round3Details.proctoring && (
                                    <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ${
                                        round3Details.proctoring.severity === 'SAFE' || round3Details.proctoring.severity === 'LOW'
                                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                            : round3Details.proctoring.severity === 'MEDIUM'
                                              ? 'bg-amber-50 text-amber-700 border border-amber-200'
                                              : 'bg-rose-50 text-rose-700 border border-rose-200'
                                    }`}>
                                        {round3Details.proctoring.severity} Risk ({round3Details.proctoring.risk_score}/100)
                                    </span>
                                )}
                            </div>
                        </div>
                        <div className="flex items-center gap-4">
                            <div className="text-right">
                                <strong className={`text-2xl font-black ${
                                    isRound3Passed
                                        ? 'text-emerald-600'
                                        : isRound3Failed
                                          ? 'text-rose-600'
                                          : isRound3UnderReview
                                            ? 'text-amber-600'
                                            : 'text-slate-400'
                                }`}>
                                    {round3?.score !== null && round3?.score !== undefined
                                        ? `${round3.score}%`
                                        : round3Evaluating
                                          ? 'Evaluating…'
                                          : 'Pending'}
                                </strong>
                                <span className="block text-xs text-slate-500 mt-0.5">
                                    Passing Mark: {round3PassMark}%
                                </span>
                                {round3Details.finalized_by && (
                                    <span className="block text-2xs text-slate-400 mt-0.5">
                                        Decided by {round3Details.finalized_by}
                                    </span>
                                )}
                            </div>
                            <div className="flex items-center gap-2">
                                <button
                                    type="button"
                                    onClick={() => {
                                        setProctoringRound('round3');
                                        setShowSnapshotsModal(true);
                                        setActiveTab('proctoring');
                                    }}
                                    className="px-3 py-1.5 text-xs font-semibold text-indigo-700 bg-indigo-50 hover:bg-indigo-100 border border-indigo-200 rounded-lg transition shadow-2xs cursor-pointer"
                                >
                                    View Snapshots &rarr;
                                </button>
                                {round3Evaluating && (
                                    <button
                                        type="button"
                                        disabled
                                        title="The AI evaluator is still scoring this interview. The full report unlocks once processing completes."
                                        className="px-3.5 py-1.5 text-xs font-semibold text-slate-400 bg-slate-50 border border-slate-200 rounded-lg cursor-not-allowed"
                                    >
                                        Report pending evaluation
                                    </button>
                                )}
                                {round3Completed && (
                                    <button
                                        type="button"
                                        onClick={() => setShowHRReportModal(true)}
                                        className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                    >
                                        View Audio &amp; Full HR Report
                                    </button>
                                )}
                                {round3Completed && (
                                    <>
                                        <button
                                            type="button"
                                            onClick={() => setRound3DecisionModal({ isOpen: true, decision: 'Passed' })}
                                            disabled={busy}
                                            className="px-3 py-1.5 text-xs font-semibold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 border border-emerald-200 rounded-lg transition shadow-2xs cursor-pointer"
                                            title="Record a recruiter Passed decision for Round 3"
                                        >
                                            Record Pass
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => setRound3DecisionModal({ isOpen: true, decision: 'Failed' })}
                                            disabled={busy}
                                            className="px-3 py-1.5 text-xs font-semibold text-rose-700 bg-rose-50 hover:bg-rose-100 border border-rose-200 rounded-lg transition shadow-2xs cursor-pointer"
                                            title="Record a recruiter Failed decision for Round 3"
                                        >
                                            Record Fail
                                        </button>
                                    </>
                                )}
                                <button
                                    type="button"
                                    onClick={() => handleOpenReconduct(3)}
                                    disabled={busy}
                                    className="px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                    title="Reset Round 3 interview session and allow candidate to retake"
                                >
                                    Reconduct Round 3
                                </button>
                            </div>
                        </div>
                    </div>

                    {round3Evaluating && (
                        <div
                            role="status"
                            className="mt-3.5 p-3.5 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-900"
                        >
                            <strong className="font-bold text-amber-950">
                                HR interview is still being evaluated.
                            </strong>{' '}
                            All candidate answers were received. The background AI evaluator is scoring
                            them now; the score, report, and decision actions will unlock automatically
                            once processing completes.
                        </div>
                    )}

                    {round3Details?.issue_pending && (
                        <div className="mt-3.5 p-3.5 rounded-lg bg-amber-50 border border-amber-300 text-xs text-amber-900 flex justify-between items-center flex-wrap gap-2">
                            <div>
                                <strong className="font-bold text-amber-950">⚠️ Candidate Reported Technical Issue: </strong>
                                <span>{round3Details.latest_issue_report?.description || 'Candidate reported an interruption during HR interview.'}</span>
                                <small className="block text-amber-700 mt-0.5">Reported: {formatDateTime(round3Details.latest_issue_report?.reported_at)}</small>
                            </div>
                            <button
                                type="button"
                                onClick={() => handleOpenReconduct(3)}
                                className="px-3 py-1.5 bg-amber-700 hover:bg-amber-800 text-white rounded font-semibold text-xs shadow-sm cursor-pointer"
                            >
                                Approve &amp; Reconduct Round 3
                            </button>
                        </div>
                    )}
                </div>
            )}

            {/* Multi-Round Composite Hiring Scorecard */}
            {(round2Completed || round3Completed || application.current_stage === 'Offer') && (
                <div className="order-1 bg-white rounded-xl border border-slate-200 shadow-sm p-6 mb-6">
                    <div className="flex justify-between items-start flex-wrap gap-4">
                        <div>
                            <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">
                                Multi-Round Evaluation
                            </span>
                            <h2 className="text-xl font-bold text-slate-900 tracking-tight">
                                Composite Hiring Scorecard
                            </h2>
                            <p className="text-xs text-slate-500 mt-1 max-w-xl">
                                Weighted candidate performance index across ATS Screening (20%), Technical Assessment (45%), and AI HR Interview (35%).
                                {compositeProvisional && ' Provisional until every round is present; missing rounds are excluded, not scored as zero.'}
                            </p>
                        </div>
                        <div className="text-right">
                            <div className="text-3xl sm:text-4xl font-black text-slate-900 tracking-tight">
                                {(compositeScore !== null && compositeScore !== undefined) ? `${compositeScore}%` : '—'}
                            </div>
                            <span className="text-xs text-slate-500 block mt-0.5">
                                Composite Hiring Index
                            </span>
                            <span
                                className={`inline-flex items-center mt-1.5 px-2 py-0.5 rounded-full text-2xs font-semibold border ${
                                    compositeProvisional
                                        ? 'bg-amber-50 text-amber-700 border-amber-200'
                                        : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                }`}
                                title={
                                    compositeProvisional && compositeMissingRounds.length > 0
                                        ? `Missing Round ${compositeMissingRounds.join(', ')}; computed from completed rounds only.`
                                        : 'All three rounds are present.'
                                }
                            >
                                {compositeLabel}
                                {compositeProvisional && compositeWeightCoverage !== undefined
                                    ? ` · ${compositeWeightCoverage}% weight coverage`
                                    : ''}
                            </span>
                        </div>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mt-5">
                        <div className="bg-slate-50 rounded-xl border border-slate-200/80 p-4">
                            <div className="flex justify-between items-center">
                                <span className="text-xs text-slate-600 font-medium">Round 1: ATS Screening (20%)</span>
                                {r1Score !== null && r1Score !== undefined ? (
                                    <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">Screened</span>
                                ) : null}
                            </div>
                            <div className={`text-xl font-black mt-2 ${(r1Score !== null && r1Score !== undefined) ? 'text-emerald-600' : 'text-slate-400'}`}>
                                {r1Score !== null && r1Score !== undefined ? `${r1Score}%` : '—'}
                            </div>
                            <small className="text-xs text-slate-500 mt-1 block">Resume &amp; Credential Match</small>
                        </div>

                        <div className="bg-slate-50 rounded-xl border border-slate-200/80 p-4">
                            <div className="flex justify-between items-center">
                                <span className="text-xs text-slate-600 font-medium">Round 2: Technical &amp; Coding (45%)</span>
                                {r2Score !== null && r2Score !== undefined ? (
                                    <span className={`inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold ${r2Score >= 80 ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : 'bg-amber-50 text-amber-700 border border-amber-200'}`}>
                                        {r2Score >= 80 ? 'Passed' : 'Under Review'}
                                    </span>
                                ) : (
                                    <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-medium bg-slate-200 text-slate-600">Pending</span>
                                )}
                            </div>
                            <div className={`text-xl font-black mt-2 ${(r2Score !== null && r2Score !== undefined && r2Score >= 80) ? 'text-emerald-600' : (r2Score !== null && r2Score !== undefined) ? 'text-amber-600' : 'text-slate-400'}`}>
                                {r2Score !== null && r2Score !== undefined ? `${r2Score}%` : 'Pending'}
                            </div>
                            <small className="text-xs text-slate-500 mt-1 block">MCQ + Executed Code</small>
                        </div>

                        <div className="bg-slate-50 rounded-xl border border-slate-200/80 p-4">
                            <div className="flex justify-between items-center">
                                <span className="text-xs text-slate-600 font-medium">Round 3: AI HR Interview (35%)</span>
                                <span className={`inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold border ${
                                    isRound3Passed
                                        ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                        : isRound3Failed
                                          ? 'bg-rose-50 text-rose-700 border-rose-200'
                                          : round3Evaluating
                                            ? 'bg-amber-50 text-amber-700 border-amber-200'
                                            : round3Completed
                                              ? 'bg-amber-50 text-amber-700 border-amber-200'
                                              : 'bg-slate-200 text-slate-600 border-slate-200'
                                }`}>
                                    {isRound3Passed
                                        ? 'Passed'
                                        : isRound3Failed
                                          ? 'Failed'
                                          : round3Evaluating
                                            ? 'Evaluating'
                                            : round3Completed
                                              ? 'Under Review'
                                              : 'Pending'}
                                </span>
                            </div>
                            <div className={`text-xl font-black mt-2 ${
                                isRound3Passed
                                    ? 'text-emerald-600'
                                    : isRound3Failed
                                      ? 'text-rose-600'
                                      : round3Completed
                                        ? 'text-amber-600'
                                        : 'text-slate-400'
                            }`}>
                                {r3Score !== null && r3Score !== undefined
                                    ? `${r3Score}%`
                                    : round3Evaluating
                                      ? 'Evaluating…'
                                      : 'Pending'}
                            </div>
                            <small className="text-xs text-slate-500 mt-1 block">Spoken Response &amp; Fit</small>
                        </div>
                    </div>

                    {hasProctoringFlags ? (
                        <div className="mt-5 p-4 rounded-xl bg-amber-50 border border-amber-300 text-amber-950 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
                            <div>
                                <div className="flex items-center gap-2">
                                    <span className="text-base">⚠️</span>
                                    <strong className="text-xs font-bold uppercase tracking-wider text-amber-900">
                                        Integrity Flags Detected &bull; Recruiter Discretion Required
                                    </strong>
                                </div>
                                <p className="text-xs text-amber-800 mt-1 leading-relaxed">
                                    Candidate achieved a passing composite score ({compositeScore}%), but proctoring infractions were flagged (phone, secondary screen, or multiple faces).
                                    Automated qualification is held. Please review evidence snapshots before extending an offer.
                                </p>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                                <button
                                    type="button"
                                    onClick={() => {
                                        setProctoringRound('round2');
                                        setShowSnapshotsModal(true);
                                    }}
                                    className="px-3 py-1.5 text-xs font-semibold text-amber-900 bg-amber-100 hover:bg-amber-200 border border-amber-300 rounded-lg transition"
                                >
                                    R2 Snapshots
                                </button>
                                <button
                                    type="button"
                                    onClick={() => {
                                        setProctoringRound('round3');
                                        setShowSnapshotsModal(true);
                                    }}
                                    className="px-3 py-1.5 text-xs font-semibold text-amber-900 bg-amber-100 hover:bg-amber-200 border border-amber-300 rounded-lg transition"
                                >
                                    R3 Snapshots
                                </button>
                                {canExtendOffer && (
                                    <button
                                        type="button"
                                        onClick={() => setShowOfferModal(true)}
                                        disabled={busy}
                                        className="px-4 py-1.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 rounded-lg transition shadow-sm"
                                    >
                                        Discretionary Offer
                                    </button>
                                )}
                            </div>
                        </div>
                    ) : canExtendOffer ? (
                        <div className="mt-5 flex justify-between items-center flex-wrap gap-3">
                            <div className="text-xs text-emerald-700 font-medium flex items-center gap-2">
                                <span>✓</span>
                                <span>Clean proctoring audit. Candidate cleared all screening thresholds.</span>
                            </div>
                            <button
                                type="button"
                                onClick={() => setShowOfferModal(true)}
                                disabled={busy}
                                className="px-5 py-2.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 disabled:opacity-50 rounded-full transition shadow-sm cursor-pointer"
                                title="Select candidate for hire and extend job offer"
                            >
                                Select for Hire &amp; Extend Formal Offer &rarr;
                            </button>
                        </div>
                    ) : null}
                </div>
            )}
            </div>

            {!analysis ? (
                <EmptyState title="No report card">
                    <p>
                        {extractionFailed
                            ? 'This application has no analysis because the resume could not be read.'
                            : 'Analysis has not completed for this application.'}
                    </p>
                    <div className="mt-4">
                        <Button variant="outline" onClick={() => load(false)}>
                            Check for updates
                        </Button>
                    </div>
                </EmptyState>
            ) : (
                <>
                    <div className="mt-6">
                        <Tabs tabs={tabs} active={activeTab} onChange={setActiveTab} />
                    </div>
                    {activeTab === 'report' ? (
                        <div className="mt-6 space-y-6">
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
                        <div className="mt-6">
                            <ProgressTimeline rounds={rounds} events={events} />
                        </div>
                    ) : null}
                    {activeTab === 'notes' ? (
                        <div className="mt-6">
                            <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6">
                                <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">Internal</span>
                                <h2 className="text-xl font-bold text-slate-900 mb-4">Recruiter notes</h2>
                                <form onSubmit={submitNote} className="space-y-3">
                                    <textarea
                                        rows="3"
                                        placeholder="Add a note for the hiring team..."
                                        value={note}
                                        onChange={(event) => setNote(event.target.value)}
                                        className="w-full px-3.5 py-2.5 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 resize-none"
                                    />
                                    <button
                                        type="submit"
                                        disabled={busy || !note.trim()}
                                        className="px-4 py-2 text-xs font-semibold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                                    >
                                        Add note
                                    </button>
                                </form>
                                <div className="mt-6 space-y-3 divide-y divide-slate-100">
                                    {(notes || []).map((item) => (
                                        <div className="pt-3 first:pt-0" key={item.id}>
                                            <p className="text-xs text-slate-800 leading-relaxed">{item.note}</p>
                                            <small className="text-2xs text-slate-400 mt-1 block">{item.recruiter_name} &bull; {formatDateTime(item.created_at)}</small>
                                        </div>
                                    ))}
                                    {!notes?.length ? <p className="text-xs text-slate-400 mt-3">No notes yet.</p> : null}
                                </div>
                            </div>
                        </div>
                    ) : null}
                    {activeTab === 'proctoring' ? (
                        <div className="mt-6 space-y-4">
                            {/* Segmented Round Switcher */}
                            <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 pb-3">
                                <button
                                    type="button"
                                    onClick={() => setProctoringRound('round2')}
                                    className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
                                        proctoringRound === 'round2'
                                            ? 'bg-slate-900 text-white shadow-xs'
                                            : 'bg-white text-slate-600 hover:bg-slate-100 border border-slate-200'
                                    }`}
                                >
                                    Round 2: Technical Assessment Proctoring
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setProctoringRound('round3')}
                                    className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
                                        proctoringRound === 'round3'
                                            ? 'bg-slate-900 text-white shadow-xs'
                                            : 'bg-white text-slate-600 hover:bg-slate-100 border border-slate-200'
                                    }`}
                                >
                                    Round 3: Spoken HR Interview Proctoring
                                </button>
                            </div>

                            {proctoringRound === 'round2' ? (
                                <ProctoringReportPanel
                                    attemptId={`tech_${application.id}`}
                                    precheckData={{}}
                                />
                            ) : (
                                <ProctoringReportPanel
                                    attemptId={round3AttemptId}
                                    precheckData={detail.hr_attempt?.precheck_data || round3Details.precheck_data}
                                />
                            )}
                        </div>
                    ) : null}
                </>
            )}

            {!analysis ? <ProgressTimeline rounds={rounds} events={events} /> : null}

            {/* Animated Status Modal replacing window.prompt */}
            <PromptModal
                isOpen={statusModal.isOpen}
                onClose={() => setStatusModal({ isOpen: false, status: '' })}
                onSubmit={handleConfirmStatusChange}
                title={`Move to ${statusModal.status}`}
                description={`Change candidate decision status to "${statusModal.status}". You can optionally enter a reason or review note for the audit timeline.`}
                label="Reasoning / Note (Optional)"
                placeholder={`e.g. Strong alignment on core skills and verified work experience...`}
                confirmText={`Confirm ${statusModal.status}`}
                tone={statusModal.status === 'Rejected' ? 'danger' : statusModal.status === 'On Hold' ? 'warning' : 'primary'}
                options={statusOptions}
                busy={busy}
            />

            {/* Advance to Round 3 Promotion Modal */}
            <PromptModal
                isOpen={showPromoteModal}
                onClose={() => setShowPromoteModal(false)}
                onSubmit={handleConfirmPromoteToRound3}
                title="Advance Candidate to Round 3 (Interview)"
                description={`Advance ${candidate?.full_name || 'this candidate'} to Round 3 (Technical Interview)? Their Round 2 score was ${round2?.score}%. You can select or enter a recruiter justification note for the hiring record.`}
                label="Override Justification / Note (Optional)"
                placeholder="e.g. Approved based on 100% coding test completion and sound engineering architecture."
                confirmText="Confirm Advance to Round 3"
                tone="primary"
                options={[
                    'Approved based on 100% coding test completion',
                    'Strong domain experience and high ATS resume alignment',
                    'Candidate in borderline review band (60-79%), confirmed for interview',
                    'Sound hands-on project portfolio offsets theoretical MCQ score',
                ]}
                busy={busy}
            />

            {/* Animated Confirm Modal replacing window.confirm */}
            <ConfirmModal
                isOpen={showPurgeModal}
                onClose={() => setShowPurgeModal(false)}
                onConfirm={handleConfirmPurge}
                title="Permanently Delete Application?"
                subtitle="Recruiter Action"
                confirmText={busy ? "Deleting..." : "Delete Permanently"}
                cancelText="Cancel, Keep Application"
                tone="danger"
                busy={busy}
            >
                <div className="space-y-3">
                    <div className="p-3.5 rounded-lg bg-rose-50 border border-rose-200 flex items-start gap-3">
                        <div className="text-xs text-rose-800 leading-relaxed">
                            <strong className="font-semibold text-rose-950">Irreversible Candidate Removal:</strong> All records for <strong className="font-semibold text-rose-950">{candidate?.full_name || 'this candidate'}</strong>, including resume files, ATS evaluations, Round 2 submissions, and audit events will be permanently purged.
                        </div>
                    </div>
                </div>
            </ConfirmModal>

            {/* Final Interview & Offer Modal */}
            <FinalInterviewModal
                isOpen={showOfferModal}
                onClose={() => setShowOfferModal(false)}
                onSubmit={handleConfirmFinalInterview}
                candidate={candidate}
                roleTitle={job?.title || app.role_title}
                compositeScore={compositeScore}
                requiresOverride={round3NeedsOfferOverride}
                busy={busy}
            />

            <PromptModal
                isOpen={round3DecisionModal.isOpen}
                onClose={() => setRound3DecisionModal({ isOpen: false, decision: 'Passed' })}
                onSubmit={handleRecordRound3Decision}
                title={`Record Round 3 ${round3DecisionModal.decision}`}
                description={
                    round3DecisionModal.decision === 'Passed'
                        ? 'This is the recruiter final decision. If the score is failing/missing or proctoring risk is HIGH/CRITICAL, include the written override reason.'
                        : 'This records a recruiter Failed decision for Round 3. The candidate can still be considered for other roles.'
                }
                label={round3DecisionModal.decision === 'Passed' ? 'Decision / override reason' : 'Reason'}
                placeholder={
                    round3DecisionModal.decision === 'Passed'
                        ? 'Explain why the candidate passes despite the automated result, if applicable...'
                        : 'Explain the failed decision...'
                }
                confirmText={`Record ${round3DecisionModal.decision}`}
                tone={round3DecisionModal.decision === 'Failed' ? 'danger' : 'primary'}
                busy={busy}
            />

            {/* Constructive Rejection with Performance Feedback Modal */}
            <ConstructiveRejectionModal
                isOpen={showFeedbackRejectionModal}
                onClose={() => setShowFeedbackRejectionModal(false)}
                onSubmit={handleConfirmConstructiveRejection}
                applicationId={application.id}
                candidate={candidate}
                roleTitle={job?.title || app.role_title}
                compositeScore={compositeScore}
                busy={busy}
            />

            {/* Full Round 3 HR Interview Report Modal */}
            {showHRReportModal && (
                <Round3HRReportModal
                    applicationId={application.id}
                    isOpen={showHRReportModal}
                    onClose={() => setShowHRReportModal(false)}
                    canRescore
                    onScoreUpdated={() => load(true)}
                    onViewSnapshots={() => {
                        setShowHRReportModal(false);
                        setProctoringRound('round3');
                        setShowSnapshotsModal(true);
                    }}
                />
            )}

            {/* Standalone Proctoring Evidence Snapshots Modal */}
            {showSnapshotsModal && (
                <SnapshotsViewerModal
                    isOpen={showSnapshotsModal}
                    onClose={() => setShowSnapshotsModal(false)}
                    attemptId={
                        proctoringRound === 'round2'
                            ? `tech_${application.id}`
                            : round3AttemptId
                    }
                    title={
                        proctoringRound === 'round2'
                            ? 'Round 2 Technical Assessment Snapshots'
                            : 'Round 3 Spoken HR Interview Snapshots'
                    }
                    candidateName={candidate?.full_name}
                />
            )}

            {/* Reconduct Round Confirmation Modal */}
            {showReconductModal && (
                <div className="fixed inset-0 z-50 bg-black/50 backdrop-blur-xs flex items-center justify-center p-4">
                    <div className="bg-white rounded-2xl border border-slate-200 shadow-xl max-w-md w-full p-6 animate-scale-up">
                        <div className="flex justify-between items-center mb-3">
                            <h3 className="text-base font-bold text-slate-900">
                                Reconduct Round {reconductRoundNum} Assessment
                            </h3>
                            <button
                                type="button"
                                onClick={() => setShowReconductModal(false)}
                                className="text-slate-400 hover:text-slate-700 text-lg leading-none cursor-pointer"
                            >
                                &times;
                            </button>
                        </div>
                        <p className="text-xs text-slate-600 leading-relaxed mb-4">
                            This will reset the candidate&apos;s Round {reconductRoundNum} session lock, clear interruption flags, and grant a fresh window so the candidate can retake the assessment.
                        </p>
                        <div className="mb-4">
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Reconduct Justification Note (required, audit log):
                            </label>
                            <textarea
                                value={reconductReason}
                                onChange={(e) => setReconductReason(e.target.value)}
                                placeholder="E.g. Candidate experienced power/browser outage or reported glitch."
                                className="w-full text-xs p-2.5 border border-slate-300 rounded-lg focus:ring-1 focus:ring-slate-900 outline-none resize-none h-20"
                            />
                            {reconductRoundNum === 3 && (
                                <p className="text-2xs text-amber-700 mt-1.5 mb-0">
                                    Round 3 can be reconducted once by default. Every prior attempt,
                                    score, and proctoring log is retained, and the new questions must
                                    differ from those already asked.
                                </p>
                            )}
                        </div>
                        <div className="flex justify-end gap-2">
                            <button
                                type="button"
                                onClick={() => setShowReconductModal(false)}
                                className="px-3.5 py-1.5 text-xs font-medium text-slate-700 bg-white border border-slate-300 rounded-lg hover:bg-slate-50 transition cursor-pointer"
                            >
                                Cancel
                            </button>
                            <button
                                type="button"
                                onClick={handleConfirmReconductRound}
                                disabled={reconducting || !reconductReason.trim()}
                                className="px-4 py-1.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 disabled:opacity-50 rounded-lg transition cursor-pointer"
                            >
                                {reconducting ? 'Resetting Round...' : `Confirm Reconduct Round ${reconductRoundNum}`}
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}
