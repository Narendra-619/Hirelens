import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { myApplications, fetchJobs, fetchRound2QuizStatus, submitApplication, withdrawApplication, deleteApplication } from '../api';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import Round3HRReportModal from '../components/Round3HRReportModal';
import ReportIssueModal from '../components/ReportIssueModal';
import { ConfirmModal } from '../components/Modal';
import {
    Alert,
    ApplicationCardSkeleton,
    Badge,
    Button,
    EmptyState,
    PipelineSummary,
    ScoreCircle,
    formatDate,
} from '../components/Shared';
import { useDocumentTitle } from '../lib/useDocumentTitle';
import { getRound2CardState } from '../lib/round2Status';
import { isRound3Evaluating } from '../lib/round3Interview';
import { validateResumeFile } from '../lib/resumeUpload';

const RefreshIcon = ({ spinning = false }) => (
    <svg
        className={`h-4 w-4 ${spinning ? 'animate-spin' : ''}`}
        fill="none"
        viewBox="0 0 24 24"
        stroke="currentColor"
        aria-hidden="true"
    >
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
    </svg>
);

export default function CandidateDashboard() {
    useDocumentTitle('Candidate Dashboard');
    const { profile } = useAuth();
    const navigate = useNavigate();
    const toast = useToast();
    const [applications, setApplications] = useState([]);
    const [jobs, setJobs] = useState([]);
    const [jobsError, setJobsError] = useState('');
    const [loadingJobs, setLoadingJobs] = useState(true);
    const [dragActive, setDragActive] = useState(false);
    const [loading, setLoading] = useState(true);
    const [refreshing, setRefreshing] = useState(false);
    const [error, setError] = useState('');
    const [showApply, setShowApply] = useState(false);
    const [roleId, setRoleId] = useState('');
    const [file, setFile] = useState(null);
    const [submitting, setSubmitting] = useState(false);
    const [applyError, setApplyError] = useState('');
    const [selectedHRReportAppId, setSelectedHRReportAppId] = useState(null);
    const [reportIssueAppId, setReportIssueAppId] = useState(null);

    const [withdrawAppId, setWithdrawAppId] = useState(null);
    const [deleteAppId, setDeleteAppId] = useState(null);
    const [actionBusy, setActionBusy] = useState(false);

    const prevStatusesRef = useRef({});

    const inFlightRef = useRef(false);
    const loadRef = useRef(() => {});

    const load = async (silent = false) => {
        if (inFlightRef.current) return;
        inFlightRef.current = true;
        if (!silent) setLoading(true);
        setError('');
        try {
            const appsResult = await myApplications();
            const newApps = appsResult.items || [];

            // Detect real-time recruiter status updates and notify candidate
            if (Object.keys(prevStatusesRef.current).length > 0) {
                newApps.forEach((app) => {
                    const prevStatus = prevStatusesRef.current[app.id];
                    if (prevStatus && prevStatus !== app.decision_status) {
                        if (app.decision_status === 'Shortlisted') {
                            toast.success(
                                `🎉 Congratulations! You have been shortlisted for ${app.role_title}. Round 2 (Technical Quiz) is unlocked!`,
                                'Shortlisted for Round 2'
                            );
                        } else if (app.decision_status === 'Rejected') {
                            toast.warning(
                                `Update for ${app.role_title}: Your application was not selected. Check your report card for skills gaps and feedback.`,
                                'Application Not Selected'
                            );
                        } else if (app.decision_status === 'On Hold') {
                            toast.info(
                                `Update for ${app.role_title}: Your application is on hold under recruiter review.`,
                                'Application On Hold'
                            );
                        }
                    }
                });
            }

            // Update status cache
            const nextMap = {};
            newApps.forEach((app) => {
                nextMap[app.id] = app.decision_status;
            });
            prevStatusesRef.current = nextMap;

            setApplications(newApps);
        } catch (err) {
            if (!silent) setError(err.message);
        } finally {
            inFlightRef.current = false;
            if (!silent) setLoading(false);
        }
    };
    loadRef.current = load;

    const handleRefresh = async () => {
        setRefreshing(true);
        try {
            await load(true);
        } finally {
            setRefreshing(false);
        }
    };

    useEffect(() => {
        loadRef.current();
    }, []);

    const loadJobs = async (cancelledRef) => {
        setLoadingJobs(true);
        setJobsError('');
        try {
            const result = await fetchJobs();
            if (cancelledRef?.current) return;
            const items = result.items || [];
            setJobs(items);
            setRoleId((current) =>
                items.some((job) => job.id === current)
                    ? current
                    : items[0]?.id || ''
            );
        } catch (err) {
            if (cancelledRef?.current) return;
            setJobsError(err.message || 'Could not load open roles.');
        } finally {
            if (!cancelledRef?.current) {
                setLoadingJobs(false);
            }
        }
    };

    // Job roles change rarely, so fetch them once instead of on every poll.
    useEffect(() => {
        const cancelledRef = { current: false };
        loadJobs(cancelledRef);
        return () => {
            cancelledRef.current = true;
        };
    }, []);

    const hasEvaluatingRound3 = useMemo(
        () =>
            applications.some((app) => {
                const round = (app.rounds || []).find(
                    (candidateRound) => candidateRound.round_number === 3
                );
                return isRound3Evaluating(round);
            }),
        [applications]
    );

    const pendingRound2Ids = useMemo(
        () =>
            applications
                .filter((app) => {
                    if (app.decision_status !== 'Shortlisted') return false;
                    const r2 = (app.rounds || []).find((r) => r.round_number === 2);
                    const r2Details = r2?.details || {};
                    const r2Status = r2?.round_status || r2Details?.round_status;
                    const r2Score = r2?.score ?? r2Details?.score ?? null;
                    const isCompleted = Boolean(
                        (r2Status && ['Passed', 'Failed', 'Under Review'].includes(r2Status)) ||
                        r2?.completed_at ||
                        r2Details?.completed_at ||
                        (r2Score !== null && r2Score !== undefined) ||
                        app.current_stage === 'Interview' ||
                        app.current_stage === 'Offer'
                    );
                    const cardState = getRound2CardState(r2, { isCompleted });
                    return !isCompleted && (cardState.isGenerating || cardState.isGenerationFailed);
                })
                .map((app) => ({
                    id: app.id,
                    failed:
                        (app.rounds || []).find((r) => r.round_number === 2)?.details
                            ?.generation_status === 'generation_failed',
                })),
        [applications]
    );
    const hasPendingRound2 = pendingRound2Ids.length > 0;
    const retriedRound2AtRef = useRef({});

    // Re-trigger server background generation after its 60s cooldown when a
    // previous attempt failed, so the candidate never needs a manual retry.
    useEffect(() => {
        const failedApps = pendingRound2Ids.filter((item) => item.failed);
        if (failedApps.length === 0) return;
        const now = Date.now();
        failedApps.forEach(({ id }) => {
            const lastChecked = retriedRound2AtRef.current[id] || 0;
            if (now - lastChecked < 65000) return;
            retriedRound2AtRef.current[id] = now;
            fetchRound2QuizStatus(id)
                .then((res) => {
                    if (res?.is_ready || res?.generation_status === 'queued' || res?.generation_status === 'generating') {
                        loadRef.current(true);
                    }
                })
                .catch(() => {});
        });
    }, [pendingRound2Ids]);

    // Poll faster while Round 2 questions are generating or the background worker
    // is scoring a submitted HR interview so updates appear automatically.
    useEffect(() => {
        let lastSync = 0;
        const syncNow = () => {
            if (document.visibilityState !== 'visible') return;
            const now = Date.now();
            if (now - lastSync < 2000) return;
            lastSync = now;
            loadRef.current(true);
        };

        const interval = setInterval(syncNow, hasEvaluatingRound3 || hasPendingRound2 ? 5000 : 25000);
        window.addEventListener('focus', syncNow);
        document.addEventListener('visibilitychange', syncNow);

        return () => {
            clearInterval(interval);
            window.removeEventListener('focus', syncNow);
            document.removeEventListener('visibilitychange', syncNow);
        };
    }, [hasEvaluatingRound3, hasPendingRound2]);

    const stats = useMemo(() => {
        if (!applications.length) {
            return {
                total: 0,
                strong_match: 0,
                shortlist_recommended: 0,
                needs_review: 0,
                low_match: 0,
                average_score: null,
            };
        }
        const scores = applications
            .map((app) => app.overall_score)
            .filter((score) => typeof score === 'number');
        const average = scores.length
            ? scores.reduce((sum, current) => sum + current, 0) / scores.length
            : null;
        return {
            total: applications.length,
            strong_match: applications.filter((app) => app.ats_band === 'Strong Match').length,
            shortlist_recommended: applications.filter(
                (app) => app.ats_band === 'Shortlist Recommended'
            ).length,
            needs_review: applications.filter((app) => app.ats_band === 'Needs Review').length,
            low_match: applications.filter((app) => app.ats_band === 'Low Match').length,
            average_score: average === null ? null : average.toFixed(1),
        };
    }, [applications]);

    const handleFileSelection = (selected) => {
        setApplyError('');
        if (!selected) {
            setFile(null);
            return;
        }
        const validation = validateResumeFile(selected);
        if (!validation.ok) {
            setFile(null);
            setApplyError(validation.error);
            return;
        }
        setFile(selected);
    };

    const handleSubmit = async (event) => {
        event.preventDefault();
        setApplyError('');
        if (!roleId || !file) {
            setApplyError('Choose a role and attach a resume first.');
            return;
        }
        const validation = validateResumeFile(file);
        if (!validation.ok) {
            setApplyError(validation.error);
            return;
        }
        setSubmitting(true);
        try {
            const result = await submitApplication(roleId, file);
            toast.success('Resume analyzed and screening report generated!', 'Application Submitted');
            setShowApply(false);
            setFile(null);
            navigate(`/applications/${result.id}`);
        } catch (err) {
            setApplyError(err.message);
            toast.error(err.message, 'Submission Failed');
        } finally {
            setSubmitting(false);
        }
    };

    const handleConfirmWithdraw = async () => {
        if (!withdrawAppId) return;
        setActionBusy(true);
        try {
            await withdrawApplication(withdrawAppId);
            toast.success('Application withdrawn successfully', 'Withdrawn');
            setWithdrawAppId(null);
            await load(true);
        } catch (err) {
            toast.error(err.message, 'Withdrawal Failed');
        } finally {
            setActionBusy(false);
        }
    };

    const handleConfirmDelete = async () => {
        if (!deleteAppId) return;
        setActionBusy(true);
        try {
            await deleteApplication(deleteAppId);
            toast.success('Application permanently deleted', 'Deleted');
            setDeleteAppId(null);
            await load(true);
        } catch (err) {
            toast.error(err.message, 'Delete Failed');
        } finally {
            setActionBusy(false);
        }
    };

    return (
        <div className="page mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
            <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
                <div>
                    <span className="eyebrow">Candidate workspace</span>
                    <h1 className="m-0 text-2xl font-semibold tracking-tight text-slate-900 sm:text-[1.75rem]">
                        Hi {profile?.full_name?.split(' ')[0] || 'there'}.
                    </h1>
                    <p className="m-0 mt-1.5 max-w-2xl text-sm text-slate-500">
                        Check your report cards, see what is missing from each resume, and follow
                        your place in the hiring process.
                    </p>
                </div>
                <Button
                    variant="primary"
                    onClick={() => setShowApply((value) => !value)}
                    className="self-start sm:self-auto"
                >
                    {showApply ? 'Close form' : 'New application'}
                </Button>
            </header>

            {error ? <Alert>{error}</Alert> : null}

            <PipelineSummary stats={loading ? null : stats} loading={loading} />

            {showApply ? (
                <section className="rounded-[10px] border border-slate-200 bg-white p-5">
                    <div className="mb-5 border-b border-slate-200 pb-3">
                        <span className="label">New application</span>
                        <h2 className="m-0 mt-0.5 text-base font-semibold text-slate-900">
                            Attach a resume and run the screen
                        </h2>
                    </div>
                    {applyError ? <div className="mb-4"><Alert>{applyError}</Alert></div> : null}
                    {jobsError ? (
                        <div className="mb-4">
                            <Alert tone="warning">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span>Could not load open roles: {jobsError}</span>
                                    <Button
                                        type="button"
                                        size="sm"
                                        onClick={() => loadJobs()}
                                        disabled={loadingJobs}
                                    >
                                        {loadingJobs ? 'Retrying...' : 'Retry roles'}
                                    </Button>
                                </div>
                            </Alert>
                        </div>
                    ) : null}
                    <form onSubmit={handleSubmit} className="grid gap-4 md:grid-cols-5 md:items-start">
                        <div className="md:col-span-2">
                            <label htmlFor="role" className="label mb-1.5">
                                Target role
                            </label>
                            <select
                                id="role"
                                value={roleId}
                                onChange={(event) => setRoleId(event.target.value)}
                                required
                                disabled={loadingJobs && jobs.length === 0}
                                className="w-full cursor-pointer rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 transition-colors focus:border-slate-400 focus:outline-none focus:ring-2 focus:ring-slate-900/10"
                            >
                                <option value="" disabled>
                                    {loadingJobs ? 'Loading roles...' : jobs.length === 0 ? 'No open roles available' : 'Select a role...'}
                                </option>
                                {jobs.map((job) => (
                                    <option key={job.id} value={job.id}>{job.title}</option>
                                ))}
                            </select>
                            <p className="mt-2 text-xs leading-relaxed text-slate-500">
                                We compare this resume against the role&rsquo;s requirements and return an ATS score, strengths, and gaps.
                            </p>
                        </div>
                        <div className="md:col-span-3">
                            <span className="label mb-1.5">Resume</span>
                            <label
                                htmlFor="resume"
                                onDragOver={(event) => {
                                    event.preventDefault();
                                    event.stopPropagation();
                                    if (!dragActive) setDragActive(true);
                                }}
                                onDragEnter={(event) => {
                                    event.preventDefault();
                                    event.stopPropagation();
                                    setDragActive(true);
                                }}
                                onDragLeave={(event) => {
                                    event.preventDefault();
                                    event.stopPropagation();
                                    setDragActive(false);
                                }}
                                onDrop={(event) => {
                                    event.preventDefault();
                                    event.stopPropagation();
                                    setDragActive(false);
                                    const dropped = event.dataTransfer?.files?.[0] || null;
                                    if (dropped) {
                                        handleFileSelection(dropped);
                                    }
                                }}
                                className={`group block cursor-pointer rounded-lg border border-dashed p-6 text-center transition-colors ${
                                    dragActive
                                        ? 'border-slate-500 bg-slate-100'
                                        : 'border-slate-300 bg-slate-50/60 hover:border-slate-400 hover:bg-slate-50'
                                }`}
                            >
                                <svg className="mx-auto mb-2 h-7 w-7 text-slate-500 transition-colors group-hover:text-slate-700" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
                                </svg>
                                <span className="block text-sm font-medium text-slate-800">
                                    {file ? file.name : 'Choose a PDF, DOCX, or TXT file'}
                                </span>
                                <small className="mt-1 block text-xs text-slate-500">
                                    Maximum 10 MB &bull; Drag &amp; drop or click to browse
                                </small>
                            </label>
                            <input
                                id="resume"
                                className="sr-only"
                                type="file"
                                accept=".pdf,.docx,.txt"
                                onChange={(event) => handleFileSelection(event.target.files?.[0] || null)}
                            />
                        </div>
                        <div className="md:col-span-5">
                            <Button type="submit" variant="primary" disabled={submitting} className="w-full">
                                {submitting ? (
                                    <>
                                        <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/20 border-t-white" />
                                        <span>Screening resume...</span>
                                    </>
                                ) : (
                                    'Submit application'
                                )}
                            </Button>
                            {submitting ? (
                                <p className="m-0 mt-2 text-center text-xs leading-relaxed text-slate-500">
                                    Parsing resume, verifying skills, and running ATS evidence analysis. This typically takes 10–20 seconds.
                                </p>
                            ) : null}
                        </div>
                    </form>
                </section>
            ) : null}

            <section>
                <div className="mb-4 flex flex-col gap-3 border-b border-slate-200 pb-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex items-baseline gap-2.5">
                        <h2 className="m-0 text-lg font-semibold tracking-tight text-slate-900">
                            Your applications
                        </h2>
                        <span className="text-xs tabular-nums text-slate-500">
                            {loading ? 'Loading...' : `${applications.length} total`}
                        </span>
                    </div>
                    <Button
                        variant="outline"
                        onClick={handleRefresh}
                        disabled={loading || refreshing}
                        className="self-start sm:self-auto"
                        title="Refresh application status"
                    >
                        <RefreshIcon spinning={refreshing} />
                        <span>{refreshing ? 'Refreshing' : 'Refresh'}</span>
                    </Button>
                </div>

                {loading ? (
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
                        {Array.from({ length: 3 }).map((_, index) => (
                            <ApplicationCardSkeleton key={index} />
                        ))}
                    </div>
                ) : applications.length ? (
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
                        {applications.map((app) => {
                            const status = app.decision_status;
                            const isShortlisted = status === 'Shortlisted';
                            const isRejected = status === 'Rejected';
                            const isSubmitted = status === 'Submitted';
                            const isInterview = app.current_stage === 'Interview';
                            const r2 = (app.rounds || []).find((r) => r.round_number === 2);
                            const r2Details = r2?.details || {};
                            const r2Status = r2?.round_status || r2Details?.round_status;
                            let r2Score = r2?.score ?? r2Details?.score ?? null;
                            if (r2Score === null && r2Details?.total_points) {
                                try {
                                    r2Score = Math.round((Number(r2Details.earned_points || 0) / Number(r2Details.total_points)) * 1000) / 10;
                                } catch {
                                    r2Score = null;
                                }
                            }
                            const isR2Completed = Boolean(
                                (r2Status && ['Passed', 'Failed', 'Under Review'].includes(r2Status)) ||
                                r2?.completed_at ||
                                r2Details?.completed_at ||
                                (r2Score !== null && r2Score !== undefined) ||
                                isInterview
                            );
                            const r3 = (app.rounds || []).find((r) => r.round_number === 3);
                            const r3Details = r3?.details || {};
                            const r3Status = r3?.round_status || r3Details?.round_status;
                            const r3Score = r3?.score ?? r3Details?.score ?? null;
                            const isR3Evaluating = isRound3Evaluating(r3);
                            const isR3Completed = Boolean(
                                !isR3Evaluating &&
                                (r3?.completed_at ||
                                    r3Details?.completed_at ||
                                    (r3Score !== null && r3Score !== undefined) ||
                                    (r3Status && ['Passed', 'Failed', 'Completed', 'Under Review'].includes(r3Status)))
                            );
                            const r4 = (app.rounds || []).find((r) => r.round_number === 4);
                            const r4Details = r4?.details || {};
                            const {
                                isExpired,
                                isRunnerUnavailable,
                                isGenerationFailed,
                                isReady: isR2Ready,
                                isGenerating,
                            } = getRound2CardState(r2, { isCompleted: isR2Completed });
                            const canWithdraw =
                                !['Withdrawn', 'Rejected'].includes(status) &&
                                app.current_stage !== 'Offer';
                            const canDelete =
                                status === 'Submitted' &&
                                app.current_stage === 'ATS' &&
                                Number(app.current_round_number ?? 1) <= 1;

                            return (
                                <div key={app.id} className="flex flex-col justify-between rounded-[10px] border border-slate-200 bg-white p-4 transition-colors hover:border-slate-300 sm:p-5">
                                    <div>
                                        <div className="mb-4 flex items-start justify-between gap-3">
                                            <div className="min-w-0">
                                                <span className="mb-1 block break-words text-[11px] font-medium text-slate-500">
                                                    {app.role_title}
                                                </span>
                                                <h3 className="m-0 break-words text-base font-semibold text-slate-900">
                                                    {app.ats_band || app.decision_status}
                                                </h3>
                                                <div className="mt-2 flex flex-wrap items-center gap-2">
                                                    <Badge status={app.decision_status} />
                                                    <span className="text-xs font-medium text-slate-500">Stage: {app.current_stage}</span>
                                                </div>
                                            </div>
                                            <div className="shrink-0">
                                                <ScoreCircle value={app.overall_score} size="small" />
                                            </div>
                                        </div>

                                        {/* Real-time Status Callouts */}
                                        {app.current_stage === 'Offer' ? (
                                            <div className="my-4 space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-4 text-xs text-emerald-900">
                                                <div className="text-sm font-semibold text-emerald-800">
                                                    You are invited to the final interview
                                                </div>
                                                <p className="m-0 leading-relaxed text-emerald-700">
                                                    Based on your performance across all three rounds, the hiring team has selected you for this role.
                                                </p>
                                                {r4Details.interview_date && (
                                                    <div className="space-y-0.5 rounded-md border border-emerald-200 bg-white p-2.5 text-xs text-slate-700">
                                                        <div><strong>Date &amp; time:</strong> {r4Details.interview_date} &bull; {r4Details.interview_time || 'Morning'}</div>
                                                        <div><strong>Location:</strong> {r4Details.interview_location || 'Office Headquarters'}</div>
                                                        {r4Details.poc_name && <div><strong>Contact:</strong> {r4Details.poc_name}</div>}
                                                    </div>
                                                )}
                                                <div className="flex flex-col gap-2 pt-1 text-center sm:flex-row sm:flex-wrap sm:text-left">
                                                    <button
                                                        type="button"
                                                        className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-slate-800 active:scale-[0.98]"
                                                        onClick={() => setSelectedHRReportAppId(app.id)}
                                                    >
                                                        View final HR report &rarr;
                                                    </button>
                                                    <Link className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 active:scale-[0.98]" to={`/applications/${app.id}/quiz`}>
                                                        Technical scorecard &rarr;
                                                    </Link>
                                                </div>
                                            </div>
                                        ) : isShortlisted && isR3Evaluating ? (
                                            <div
                                                role="status"
                                                className="my-4 space-y-2 rounded-lg border border-amber-200 bg-amber-50/60 p-4 text-xs text-amber-900"
                                            >
                                                <div className="flex items-center gap-2 text-sm font-semibold text-amber-800">
                                                    <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-amber-500" />
                                                    HR interview is being processed
                                                </div>
                                                <p className="m-0 leading-relaxed text-amber-700">
                                                    Your interview answers were received and are being evaluated by AI in the background. Your score will appear here automatically once processing completes — no need to refresh.
                                                </p>
                                            </div>
                                        ) : isShortlisted && isR3Completed ? (
                                            <div className="my-4 space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-4 text-xs text-emerald-900">
                                                <div className="text-sm font-semibold text-emerald-800">
                                                    Round 3 HR interview completed
                                                    {r3Score !== null && r3Score !== undefined
                                                        ? ` (${r3Score}%)`
                                                        : ''}
                                                </div>
                                                <p className="m-0 leading-relaxed text-emerald-700">
                                                    Your interview has been recorded and evaluated by AI. The hiring team is reviewing your communication scores and proctoring telemetry.
                                                </p>
                                                <div className="flex flex-col gap-2 pt-1 text-center sm:flex-row sm:flex-wrap sm:text-left">
                                                    <button
                                                        type="button"
                                                        className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-slate-800 active:scale-[0.98]"
                                                        onClick={() => setSelectedHRReportAppId(app.id)}
                                                    >
                                                        View HR scorecard &rarr;
                                                    </button>
                                                    <Link className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 active:scale-[0.98]" to={`/applications/${app.id}/quiz`}>
                                                        Technical scorecard &rarr;
                                                    </Link>
                                                </div>
                                            </div>
                                        ) : isShortlisted && isR2Completed ? (
                                            <div className="my-4 space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-4 text-xs text-emerald-900">
                                                <div className="text-sm font-semibold text-emerald-800">
                                                    {isInterview || r2Status === 'Passed'
                                                        ? `Round 2 passed (${r2Score !== null ? `${r2Score}%` : '80%+'})`
                                                        : `Assessment completed (${r2Score !== null ? `${r2Score}%` : 'Submitted'})`}
                                                </div>
                                                <p className="m-0 leading-relaxed text-emerald-700">
                                                    {isInterview || r2Status === 'Passed'
                                                        ? 'You passed Round 2 and have qualified for the Round 3 interview stage.'
                                                        : 'Your assessment was submitted. The recruiter is reviewing your score and code submissions.'}
                                                </p>
                                                <div className="flex flex-col gap-2 pt-1 text-center sm:flex-row sm:flex-wrap sm:text-left">
                                                    {(isInterview || r2Status === 'Passed') && (
                                                        <Link className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-slate-800 active:scale-[0.98]" to={`/applications/${app.id}/interview`}>
                                                            Start AI HR interview &rarr;
                                                        </Link>
                                                    )}
                                                    <Link className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 active:scale-[0.98]" to={`/applications/${app.id}/quiz`}>
                                                        Assessment scorecard &rarr;
                                                    </Link>
                                                </div>
                                            </div>
                                        ) : isShortlisted && !isR2Completed ? (
                                            <div className="my-4 space-y-2 rounded-lg border border-indigo-200 bg-indigo-50/60 p-4 text-xs text-indigo-900">
                                                <div className="text-sm font-semibold text-indigo-800">
                                                    Selected for Round 2
                                                </div>
                                                <p className="m-0 leading-relaxed text-indigo-700">
                                                    Your resume was shortlisted. Complete the Round 2 technical quiz to proceed.
                                                </p>
                                                <div className="pt-1">
                                                    {isExpired ? (
                                                        <span className="font-medium text-rose-700">
                                                            Invitation expired (24h window closed)
                                                        </span>
                                                    ) : isRunnerUnavailable ? (
                                                        <span className="font-medium text-amber-700">
                                                            Assessment temporarily unavailable. The coding runner is offline; please check back shortly.
                                                        </span>
                                                    ) : isR2Ready ? (
                                                        <Link
                                                            className="inline-block rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-slate-800 active:scale-[0.98]"
                                                            to={`/applications/${app.id}/quiz`}
                                                        >
                                                            Start Round 2 assessment (60m) &rarr;
                                                        </Link>
                                                    ) : isGenerationFailed ? (
                                                        <span className="inline-flex items-center gap-2 font-medium text-amber-700">
                                                            <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-amber-500" />
                                                            Preparing your Round 2 questions in the background… The start button will appear once all questions are ready.
                                                        </span>
                                                    ) : isGenerating ? (
                                                        <span className="inline-flex items-center gap-2 font-medium text-slate-600">
                                                            <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-indigo-500" />
                                                            Generating Round 2 questions… The start button will appear once all questions are ready.
                                                        </span>
                                                    ) : null}
                                                </div>
                                            </div>
                                        ) : isRejected ? (
                                            <div className="my-4 space-y-2 rounded-lg border border-rose-200 bg-rose-50/60 p-4 text-xs text-rose-900">
                                                <div className="text-sm font-semibold text-rose-800">
                                                    {r2Status === 'Failed'
                                                        ? `Not selected — Round 2 not passed${r2Score !== null && r2Score !== undefined ? ` (${r2Score}%)` : ''}`
                                                        : 'Application evaluation concluded'}
                                                </div>
                                                <p className="m-0 leading-relaxed text-rose-700">
                                                    {r2Status === 'Failed'
                                                        ? 'You did not meet the passing threshold in Round 2 (Technical Quiz). Open your technical scorecard or screening report to review your results and feedback.'
                                                        : 'Your application was reviewed and not selected. Open your screening report to review skill gaps and feedback.'}
                                                </p>
                                                {r2Status === 'Failed' ? (
                                                    <div className="pt-1">
                                                        <Link
                                                            className="inline-block rounded-md border border-rose-200 bg-white px-3 py-1.5 text-xs font-medium text-rose-800 transition-colors hover:bg-rose-50"
                                                            to={`/applications/${app.id}/quiz`}
                                                        >
                                                            View technical scorecard &rarr;
                                                        </Link>
                                                    </div>
                                                ) : null}
                                            </div>
                                        ) : isSubmitted ? (
                                            <div className="my-4 space-y-1 rounded-lg border border-slate-200 bg-slate-50 p-4 text-xs text-slate-700">
                                                <div className="text-sm font-semibold text-slate-800">
                                                    Under ATS review
                                                </div>
                                                <p className="m-0 leading-relaxed text-slate-500">
                                                    Deterministic ATS scoring is complete. A recruiter will inspect the evidence before deciding next steps.
                                                </p>
                                            </div>
                                        ) : null}
                                    </div>

                                    {/* Application Foot Actions */}
                                    <div className="mt-2 border-t border-slate-200 pt-4 text-xs">
                                        <span className="mb-2.5 block text-slate-500">Applied {formatDate(app.created_at)}</span>
                                        <div className="flex flex-wrap items-center gap-1.5">
                                            <Link
                                                className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50"
                                                to={`/applications/${app.id}`}
                                            >
                                                Details
                                            </Link>
                                            <button
                                                type="button"
                                                className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50"
                                                onClick={() => setReportIssueAppId(app.id)}
                                            >
                                                Report issue
                                            </button>
                                            {canWithdraw && (
                                                <button
                                                    type="button"
                                                    className="rounded-md bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-600 transition-colors hover:bg-slate-200 hover:text-slate-900"
                                                    onClick={() => setWithdrawAppId(app.id)}
                                                    disabled={actionBusy}
                                                >
                                                    Withdraw
                                                </button>
                                            )}
                                            {canDelete && (
                                                <button
                                                    type="button"
                                                    className="rounded-md px-2.5 py-1 text-xs font-medium text-rose-600 transition-colors hover:bg-rose-50 hover:text-rose-800"
                                                    onClick={() => setDeleteAppId(app.id)}
                                                    disabled={actionBusy}
                                                >
                                                    Delete
                                                </button>
                                            )}
                                        </div>
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                ) : (
                    <EmptyState
                        title="No applications yet"
                        action={(
                            <Button variant="primary" onClick={() => setShowApply(true)}>
                                Submit your first application
                            </Button>
                        )}
                    >
                        Attach a resume above to get a full ATS screening breakdown and identify skills gaps.
                    </EmptyState>
                )}
            </section>

            {/* Confirm Dialog for Withdrawal */}
            <ConfirmModal
                isOpen={Boolean(withdrawAppId)}
                onClose={() => setWithdrawAppId(null)}
                onConfirm={handleConfirmWithdraw}
                title="Withdraw application?"
                subtitle="Candidate decision"
                confirmText={actionBusy ? "Withdrawing..." : "Withdraw application"}
                cancelText="Keep application active"
                tone="warning"
                busy={actionBusy}
            >
                <div className="space-y-3 text-sm text-slate-600">
                    <div className="p-3 rounded-lg bg-amber-50 border border-amber-200 text-amber-800 text-xs">
                        <strong>Withdrawing halts all active review.</strong> Your profile will be removed from consideration for this opening.
                    </div>
                    <p className="m-0 text-xs text-slate-500">
                        You may submit a new application for this role or explore other positions anytime.
                    </p>
                </div>
            </ConfirmModal>

            {/* Confirm Dialog for Permanent Deletion */}
            <ConfirmModal
                isOpen={Boolean(deleteAppId)}
                onClose={() => setDeleteAppId(null)}
                onConfirm={handleConfirmDelete}
                title="Permanently delete application?"
                subtitle="Irreversible data purge"
                confirmText={actionBusy ? "Deleting record..." : "Delete permanently"}
                cancelText="Cancel, keep application"
                tone="danger"
                busy={actionBusy}
            >
                <div className="space-y-3 text-sm text-slate-600">
                    <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-800 text-xs">
                        <strong>Warning: This action is permanent and cannot be undone.</strong> Your uploaded resume file, deterministic ATS scores, AI evaluation report, and technical assessment history will be completely removed.
                    </div>
                    <p className="m-0 text-xs text-slate-500">
                        Deleting an application starts a 90-day cooldown before you can re-apply to this role.
                    </p>
                </div>
            </ConfirmModal>

            {/* Round 3 AI HR Interview Report Modal */}
            <Round3HRReportModal
                applicationId={selectedHRReportAppId}
                isOpen={Boolean(selectedHRReportAppId)}
                onClose={() => setSelectedHRReportAppId(null)}
            />

            <ReportIssueModal
                isOpen={Boolean(reportIssueAppId)}
                onClose={() => setReportIssueAppId(null)}
                application={applications.find((app) => app.id === reportIssueAppId)}
            />
        </div>
    );
}
