import React, { useEffect, useState } from 'react';
import { fetchHRReport, manualScoreHRAnswer, rescoreHRAnswer } from '../api';
import AudioTrackPlayer from './AudioTrackPlayer';
import {
    canManualScoreAnswer,
    canRescoreAnswer,
    formatRound3OverallScore,
    isManualScoredAnswer,
} from '../lib/round3Interview';

function isReportEvaluating(report) {
    if (!report) return false;
    if (report.evaluating === true) return true;
    const status = String(report.evaluation_status || '').trim().toLowerCase();
    return status === 'processing' || status === 'received';
}

export default function Round3HRReportModal({
    applicationId,
    isOpen,
    onClose,
    onViewSnapshots,
    onScoreUpdated,
    // Re-scoring calls a recruiter-only endpoint, so candidates must never see
    // the action even though they can open their own report.
    canRescore = false,
}) {
    const [report, setReport] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [previewImage, setPreviewImage] = useState(null);
    const [rescoringId, setRescoringId] = useState(null);
    const [rescoreError, setRescoreError] = useState('');
    const [manualScores, setManualScores] = useState({});
    const [manualReasons, setManualReasons] = useState({});
    const [savingManualId, setSavingManualId] = useState(null);
    const [editingManualId, setEditingManualId] = useState(null);

    const handleRescore = async (questionId) => {
        const attemptId = report?.attempt_id;
        if (!attemptId || rescoringId || savingManualId) return;

        setRescoringId(questionId);
        setRescoreError('');
        try {
            await rescoreHRAnswer(attemptId, questionId);
            const refreshed = await fetchHRReport(applicationId);
            setReport(refreshed);
            if (typeof onScoreUpdated === 'function') {
                await onScoreUpdated(true);
            }
        } catch (err) {
            setRescoreError(err.message || 'Could not re-score this answer.');
        } finally {
            setRescoringId(null);
        }
    };

    const handleManualScore = async (questionId) => {
        const attemptId = report?.attempt_id;
        if (!attemptId || savingManualId || rescoringId) return;

        const rawVal = String(manualScores[questionId] ?? '').trim();
        const parsed = rawVal === '' ? NaN : Number(rawVal);
        if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100) {
            setRescoreError('Enter a manual score between 0 and 100.');
            return;
        }

        setSavingManualId(questionId);
        setRescoreError('');
        try {
            const cleanReason = String(manualReasons[questionId] || '').trim();
            const saved = await manualScoreHRAnswer(attemptId, questionId, {
                score: parsed,
                reason: cleanReason,
            });
            // Apply the saved score immediately so a slow/failing follow-up
            // report refresh never makes a successful save look stuck.
            setReport((prev) => {
                if (!prev) return prev;
                const nextAnswers = Array.isArray(prev.answers)
                    ? prev.answers.map((ans) =>
                          ans?.question_id === questionId
                              ? {
                                    ...ans,
                                    evaluation_status: saved?.evaluation_status || 'manual_scored',
                                    manual_score: saved?.score ?? parsed,
                                    manual_score_reason: saved?.manual_score_reason ?? cleanReason,
                                    reason_code: '',
                                    needs_human_review: false,
                                    scores: {
                                        ...(ans.scores || {}),
                                        overall: saved?.score ?? parsed,
                                    },
                                }
                              : ans
                      )
                    : prev.answers;
                return {
                    ...prev,
                    overall_score: saved?.overall_score ?? prev.overall_score,
                    ai_recommendation: saved?.ai_recommendation ?? prev.ai_recommendation,
                    review_required: saved?.review_required ?? prev.review_required,
                    answers: nextAnswers,
                };
            });
            setEditingManualId(null);
            try {
                const refreshed = await fetchHRReport(applicationId);
                setReport(refreshed);
            } catch {
                // Keep the already-applied saved state if the refresh times out.
            }
            if (typeof onScoreUpdated === 'function') {
                try {
                    await onScoreUpdated(true);
                } catch {
                    // Best-effort parent reload.
                }
            }
        } catch (err) {
            setRescoreError(err.message || 'Could not save manual score.');
        } finally {
            setSavingManualId(null);
        }
    };

    useEffect(() => {
        if (!isOpen || !applicationId) return;

        let mounted = true;
        setLoading(true);
        setError('');

        fetchHRReport(applicationId)
            .then((data) => {
                if (mounted) {
                    setReport(data);
                    setLoading(false);
                }
            })
            .catch((err) => {
                if (mounted) {
                    setError(err.message || 'Could not load Round 3 HR Interview report.');
                    setLoading(false);
                }
            });

        return () => {
            mounted = false;
        };
    }, [isOpen, applicationId]);

    const evaluating = isReportEvaluating(report);

    useEffect(() => {
        if (!isOpen || !applicationId || !evaluating) return undefined;
        const pollId = setInterval(() => {
            fetchHRReport(applicationId)
                .then((data) => setReport(data))
                .catch(() => {});
        }, 5000);
        return () => clearInterval(pollId);
    }, [isOpen, applicationId, evaluating]);

    if (!isOpen) return null;

    const answers = report?.answers || [];
    const hasProctoringData = Boolean(report?.proctoring);
    const proctoring = report?.proctoring || {};
    const overallScoreLabel = formatRound3OverallScore(report?.overall_score);
    const passMark = Number(report?.pass_mark ?? 65);
    const finalDecision =
        report?.final_decision ||
        (report?.round_status === 'Passed' || report?.round_status === 'Failed'
            ? report.round_status
            : null);
    const passed = finalDecision === 'Passed';
    const allSnapshots = Array.isArray(proctoring.snapshots) ? proctoring.snapshots : [];
    const flaggedSnapshots = allSnapshots.filter((snap) => snap.is_violation);
    const routineCount = allSnapshots.length - flaggedSnapshots.length;
    const eventFlaggedSnapshots = (Array.isArray(proctoring.events) ? proctoring.events : []).filter(
        (ev) =>
            ev.snapshot_url &&
            (ev.kind === 'violation' ||
                (!ev.kind && !String(ev.event_type || '').toLowerCase().includes('interval')))
    );
    const displaySnapshots = allSnapshots.length > 0 ? flaggedSnapshots : eventFlaggedSnapshots;
    const isCleanSession =
        (proctoring.risk_score || 0) === 0 &&
        String(proctoring.severity || 'SAFE').toUpperCase() === 'SAFE';
    const evidenceIncomplete = Boolean(
        proctoring.evidence_incomplete || report?.proctoring_evidence_incomplete
    );
    const evidenceGap = proctoring.evidence_gap || report?.proctoring_evidence_gap;

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs animate-fadeIn"
            onClick={onClose}
        >
            <div
                className="w-full max-w-4xl max-h-[90vh] flex flex-col bg-white rounded-2xl border border-slate-200 shadow-2xl overflow-hidden animate-slideUp"
                onClick={(e) => e.stopPropagation()}
            >
                {/* Modal Header */}
                <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between shrink-0 bg-white">
                    <div>
                        <span className="text-2xs font-bold uppercase tracking-wider text-slate-400 block mb-0.5">Round 3 Evaluation</span>
                        <h3 className="text-base font-bold text-slate-900">
                            HR Interview Evaluation &amp; Speech Report
                        </h3>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        className="w-8 h-8 rounded-full flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition cursor-pointer text-sm"
                        aria-label="Close HR report modal"
                    >
                        ✕
                    </button>
                </div>

                <div className="p-6 overflow-y-auto space-y-6">
                    {loading && (
                        <div className="space-y-4">
                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                                <div className="h-20 bg-slate-100 rounded-xl animate-pulse" />
                                <div className="h-20 bg-slate-100 rounded-xl animate-pulse" />
                                <div className="h-20 bg-slate-100 rounded-xl animate-pulse" />
                            </div>
                            <div className="h-32 bg-slate-100 rounded-xl animate-pulse" />
                            <div className="h-48 bg-slate-100 rounded-xl animate-pulse" />
                        </div>
                    )}

                    {error && (
                        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-xs font-semibold text-rose-800">
                            {error}
                        </div>
                    )}

                    {!loading && !error && report && (evaluating ? (
                        <div
                            role="status"
                            className="p-6 rounded-xl bg-amber-50 border border-amber-200 text-amber-900"
                        >
                            <div className="flex items-center gap-2 text-sm font-semibold text-amber-800 mb-2">
                                <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-amber-500" />
                                HR interview is still being evaluated
                            </div>
                            <p className="m-0 text-xs leading-relaxed text-amber-800">
                                All answers were received. The AI evaluator is scoring them in the
                                background and the full report will appear here automatically as soon as
                                processing completes.
                            </p>
                        </div>
                    ) : (
                        <div>
                            {/* Executive Summary Card */}
                            <div className="bg-slate-50 rounded-xl border border-slate-200/80 p-5 mb-6 grid grid-cols-1 md:grid-cols-3 gap-5">
                                <div className="md:col-span-2">
                                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400 mb-1">
                                        Round 3 &amp; Role Summary
                                    </div>
                                    <h4 className="text-sm font-bold text-slate-900 mb-2">
                                        <span className="text-slate-500">AI HR Interview</span> &bull; <span className="text-indigo-600 font-semibold">{report.role_title}</span>
                                    </h4>
                                    <p className="text-xs text-slate-600 leading-relaxed m-0">
                                        {report.ai_summary}
                                    </p>
                                </div>

                                {/* Score & Recommendation Badges */}
                                <div className="flex flex-col justify-center gap-2">
                                    <div className="flex items-center justify-between p-3 bg-white border border-emerald-200 rounded-lg">
                                        <div>
                                            <span className="text-xs font-semibold text-slate-700 block">Overall HR Score</span>
                                            <span className="text-2xs text-slate-400">Pass mark {passMark}%</span>
                                        </div>
                                        <span className={`text-lg font-black ${passed ? 'text-emerald-600' : report?.overall_score == null ? 'text-slate-600' : 'text-amber-600'}`}>
                                            {overallScoreLabel}
                                        </span>
                                    </div>

                                    <div className="flex items-center justify-between p-2.5 bg-white border border-indigo-200 rounded-lg">
                                        <span className="text-xs font-semibold text-slate-700">AI Recommendation</span>
                                        <span className="text-xs font-bold text-indigo-700">
                                            {report.ai_recommendation || 'Hold'}
                                        </span>
                                    </div>

                                    <div className="flex items-center justify-between p-2.5 bg-white border border-slate-200 rounded-lg">
                                        <span className="text-xs font-semibold text-slate-700">Recruiter Decision</span>
                                        <span className={`text-xs font-bold ${passed ? 'text-emerald-700' : finalDecision === 'Failed' ? 'text-rose-700' : 'text-amber-700'}`}>
                                            {finalDecision || 'Under Review'}
                                        </span>
                                    </div>

                                    {hasProctoringData && (
                                        <div className="flex items-center justify-between p-2.5 bg-white border border-slate-200 rounded-lg">
                                            <span className="text-xs font-semibold text-slate-700">
                                                In-Browser Integrity
                                            </span>
                                            <span className="text-xs font-bold text-emerald-700">
                                                {proctoring.severity || 'SAFE'} (Risk: {proctoring.risk_score || 0}/100)
                                            </span>
                                        </div>
                                    )}
                                </div>
                            </div>

                            {/* Question-by-Question Spoken Responses & Evaluation (recruiters/admins only) */}
                            {answers.length > 0 && (
                                <h4 className="text-xs font-bold uppercase tracking-wider text-slate-500 mb-3">
                                    Question-by-Question Spoken Evaluation ({answers.length})
                                </h4>
                            )}

                            {rescoreError && (
                                <div
                                    role="alert"
                                    className="mb-3 p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-700 text-xs"
                                >
                                    {rescoreError}
                                </div>
                            )}

                            <div className="space-y-4">
                                {answers.map((ans, idx) => {
                                    const scores = ans.scores || {};
                                    const metrics = ans.delivery_metrics || {};
                                    const qScore = scores.overall !== undefined && scores.overall !== null ? `${Math.round(scores.overall)}%` : 'Pending';
                                    const relScore = scores.relevance !== undefined && scores.relevance !== null ? `${Math.round(scores.relevance)}%` : '—';
                                    const clarScore = scores.clarity !== undefined && scores.clarity !== null ? `${Math.round(scores.clarity)}%` : '—';

                                    return (
                                        <div
                                            key={ans.question_id || idx}
                                            className="p-4 rounded-xl border border-slate-200 bg-white shadow-2xs"
                                        >
                                            {/* Header */}
                                            <div className="flex justify-between items-start flex-wrap gap-2 mb-2">
                                                <div>
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                                                        {ans.question_category || 'Behavioral'}
                                                    </span>
                                                    <h5 className="text-xs font-bold text-slate-900 mt-1 leading-snug">
                                                        {ans.question_prompt}
                                                    </h5>
                                                </div>

                                                <div className="flex gap-1.5 flex-wrap">
                                                    {isManualScoredAnswer(ans) && (
                                                        <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold bg-amber-50 text-amber-800 border border-amber-200">
                                                            Manual Score
                                                        </span>
                                                    )}
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                                        Overall: {qScore}
                                                    </span>
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-medium bg-sky-50 text-sky-700 border border-sky-200">
                                                        Relevance: {relScore}
                                                    </span>
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-medium bg-slate-100 text-slate-600 border border-slate-200">
                                                        Clarity: {clarScore}
                                                    </span>
                                                </div>
                                            </div>

                                            {/* Audio Playback Track */}
                                            {ans.audio_url && (
                                                <div className="my-2.5">
                                                    <AudioTrackPlayer
                                                        src={ans.audio_url}
                                                        expectedDurationSec={ans.audio_duration_sec || metrics.duration_sec || 0}
                                                        title="Candidate Spoken Response"
                                                    />
                                                </div>
                                            )}

                                            {canRescore && isManualScoredAnswer(ans) && editingManualId !== ans.question_id && (
                                                <div className="my-2.5 flex items-center justify-between gap-3 flex-wrap p-2.5 rounded-lg bg-slate-50 border border-slate-200">
                                                    <span className="text-xs text-slate-700">
                                                        Manually scored by HR ({qScore}).
                                                        {ans.manual_score_reason ? ` Note: ${ans.manual_score_reason}` : ''}
                                                    </span>
                                                    <button
                                                        type="button"
                                                        onClick={() => {
                                                            setManualScores((prev) => ({
                                                                ...prev,
                                                                [ans.question_id]:
                                                                    scores.overall !== undefined && scores.overall !== null
                                                                        ? String(scores.overall)
                                                                        : '',
                                                            }));
                                                            setManualReasons((prev) => ({
                                                                ...prev,
                                                                [ans.question_id]: ans.manual_score_reason || '',
                                                            }));
                                                            setEditingManualId(ans.question_id);
                                                        }}
                                                        className="px-2.5 py-1 bg-white border border-slate-300 text-slate-700 rounded-md text-xs font-medium hover:bg-slate-100 transition-colors cursor-pointer"
                                                    >
                                                        Edit manual score
                                                    </button>
                                                </div>
                                            )}

                                            {canRescore &&
                                                (canRescoreAnswer(ans) ||
                                                    (canManualScoreAnswer(ans) &&
                                                        (!isManualScoredAnswer(ans) ||
                                                            editingManualId === ans.question_id))) && (
                                                <div className="my-2.5 p-2.5 rounded-lg bg-amber-50 border border-amber-200 space-y-2">
                                                    <div className="flex items-center justify-between gap-3 flex-wrap">
                                                        <span className="text-xs text-amber-800">
                                                            {isManualScoredAnswer(ans)
                                                                ? 'Update the manual HR score (0-100). The Round 3 average score will recalculate automatically.'
                                                                : ans.evaluation_status === 'manual_review'
                                                                ? 'This answer is waiting for a recruiter review. Re-score it now or enter a manual score (0-100).'
                                                                : 'This answer could not be scored automatically. Re-score it or enter a manual score (0-100).'}
                                                        </span>
                                                        {canRescoreAnswer(ans) && (
                                                            <button
                                                                type="button"
                                                                disabled={Boolean(rescoringId || savingManualId)}
                                                                onClick={() => handleRescore(ans.question_id)}
                                                                className="px-3 py-1.5 bg-amber-600 text-white rounded-lg text-xs font-semibold hover:bg-amber-700 transition-colors shadow-2xs cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
                                                            >
                                                                {rescoringId === ans.question_id ? 'Re-scoring…' : 'Re-score answer'}
                                                            </button>
                                                        )}
                                                    </div>

                                                    <div className="flex items-center gap-2 flex-wrap pt-1 border-t border-amber-200/70">
                                                        <label className="text-xs font-semibold text-amber-900" htmlFor={`manual-score-${ans.question_id}`}>
                                                            HR Score (0-100):
                                                        </label>
                                                        <input
                                                            id={`manual-score-${ans.question_id}`}
                                                            type="number"
                                                            min={0}
                                                            max={100}
                                                            step="0.5"
                                                            placeholder="0 - 100"
                                                            value={manualScores[ans.question_id] ?? ''}
                                                            onChange={(e) =>
                                                                setManualScores((prev) => ({
                                                                    ...prev,
                                                                    [ans.question_id]: e.target.value,
                                                                }))
                                                            }
                                                            className="w-24 px-2.5 py-1 text-xs bg-white border border-amber-300 rounded-md focus:outline-none focus:ring-2 focus:ring-amber-500"
                                                        />
                                                        <input
                                                            type="text"
                                                            maxLength={300}
                                                            placeholder="Optional recruiter note"
                                                            value={manualReasons[ans.question_id] ?? ''}
                                                            onChange={(e) =>
                                                                setManualReasons((prev) => ({
                                                                    ...prev,
                                                                    [ans.question_id]: e.target.value,
                                                                }))
                                                            }
                                                            className="flex-1 min-w-[160px] px-2.5 py-1 text-xs bg-white border border-amber-300 rounded-md focus:outline-none focus:ring-2 focus:ring-amber-500"
                                                        />
                                                        <button
                                                            type="button"
                                                            disabled={Boolean(rescoringId || savingManualId)}
                                                            onClick={() => handleManualScore(ans.question_id)}
                                                            className="px-3 py-1 bg-slate-900 text-white rounded-md text-xs font-semibold hover:bg-slate-800 transition-colors cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
                                                        >
                                                            {savingManualId === ans.question_id ? 'Saving…' : 'Save score'}
                                                        </button>
                                                        {editingManualId === ans.question_id && (
                                                            <button
                                                                type="button"
                                                                onClick={() => setEditingManualId(null)}
                                                                className="px-2.5 py-1 bg-white border border-slate-300 text-slate-700 rounded-md text-xs font-medium hover:bg-slate-100 transition-colors cursor-pointer"
                                                            >
                                                                Cancel
                                                            </button>
                                                        )}
                                                    </div>
                                                </div>
                                            )}

                                            {/* AI Speech-to-Text Transcription */}
{ans.evaluation_status === 'no_speech' || ans.audible === false ? (
    <div className="my-2.5 p-3 bg-slate-50 rounded-lg border-l-4 border-rose-500">
        <div className="text-2xs font-bold uppercase tracking-wider text-rose-600 mb-1">
            No Speech Detected
        </div>
        <p className="text-xs text-slate-700 italic leading-relaxed m-0">
            No intelligible speech was detected — the recording may be silent. Ask the candidate to re-record, or review this answer manually.
        </p>
    </div>
) : ans.transcript && ans.transcript.trim() ? (
    <div className="my-2.5 p-3 bg-slate-50 rounded-lg border-l-4 border-indigo-500">
        <div className="text-2xs font-bold uppercase tracking-wider text-indigo-600 mb-1">
            AI Speech-to-Text Transcription
        </div>
        <p className="text-xs text-slate-700 italic leading-relaxed m-0">
            &ldquo;{ans.transcript}&rdquo;
        </p>
    </div>
) : (
    <div className="my-2.5 p-3 bg-slate-50 rounded-lg border-l-4 border-indigo-500">
        <div className="text-2xs font-bold uppercase tracking-wider text-indigo-600 mb-1">
            AI Speech-to-Text Transcription
        </div>
        <p className="text-xs text-slate-500 italic leading-relaxed m-0">
            (no transcript available)
        </p>
    </div>
)}

{/* Delivery Metrics, STT Metadata & AI Reasoning */}
<div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-2xs text-slate-500 my-2.5 p-2 bg-slate-50/70 rounded-lg border border-slate-100">
    <div>Speaking Pace: <strong className="text-slate-800 font-semibold">{metrics.speaking_pace || '—'}</strong></div>
    <div>Word Count: <strong className="text-slate-800 font-semibold">{metrics.word_count ?? '—'}</strong></div>
    <div>Delivery Confidence: <strong className="text-emerald-700 font-semibold">{metrics.confidence_score != null ? `${metrics.confidence_score}%` : '—'}</strong></div>
    <div>Duration: <strong className="text-slate-800 font-semibold">{ans.audio_duration_sec ? `${ans.audio_duration_sec}s` : '—'}</strong></div>
    <div>STT Provider: <strong className="text-slate-800 font-semibold">{(ans.transcript_meta && ans.transcript_meta.provider) || '—'}</strong></div>
    <div>STT Confidence: <strong className="text-slate-800 font-semibold">{(ans.transcript_meta && ans.transcript_meta.confidence != null) ? `${Math.round(Number(ans.transcript_meta.confidence) * 100)}%` : '—'}</strong></div>
</div>

{/* Review Reasons */}
{Array.isArray(ans.review_reasons) && ans.review_reasons.length > 0 && (
    <div className="flex gap-1.5 flex-wrap my-1.5">
        {ans.review_reasons.map((r, ri) => (
            <span key={ri} className="inline-flex items-center px-1.5 py-0.5 rounded text-2xs font-medium bg-amber-50 text-amber-700 border border-amber-200">
                {r}
            </span>
        ))}
    </div>
)}
{/* AI Feedback */}
                                            {ans.ai_reasoning && (
                                                <p className="text-xs text-slate-600 leading-relaxed my-2">
                                                    <strong className="text-indigo-900 font-semibold">AI Evaluator Note: </strong>
                                                    {ans.ai_reasoning}
                                                </p>
                                            )}

                                            {/* Strengths & Improvements */}
                                            {(ans.strengths?.length > 0 || ans.improvements?.length > 0) && (
                                                <div className="flex gap-4 mt-2.5 flex-wrap">
                                                    {ans.strengths?.length > 0 && (
                                                        <div className="flex-1 min-w-[200px]">
                                                            <div className="text-2xs font-bold uppercase tracking-wider text-emerald-700 mb-1">
                                                                ✓ Key Strengths
                                                            </div>
                                                            <ul className="m-0 pl-4 text-xs text-slate-600 space-y-0.5">
                                                                {ans.strengths.map((str, sIdx) => (
                                                                    <li key={sIdx}>{str}</li>
                                                                ))}
                                                            </ul>
                                                        </div>
                                                    )}
                                                    {ans.improvements?.length > 0 && (
                                                        <div className="flex-1 min-w-[200px]">
                                                            <div className="text-2xs font-bold uppercase tracking-wider text-amber-700 mb-1">
                                                                ℹ Areas for Growth
                                                            </div>
                                                            <ul className="m-0 pl-4 text-xs text-slate-600 space-y-0.5">
                                                                {ans.improvements.map((imp, iIdx) => (
                                                                    <li key={iIdx}>{imp}</li>
                                                                ))}
                                                            </ul>
                                                        </div>
                                                    )}
                                                </div>
                                            )}
                                        </div>
                                    );
                                })}
                            </div>

                            {/* Flagged In-Browser Proctoring Snapshots & Integrity Timeline (recruiters/admins only) */}
                            {hasProctoringData && (
                            <div className="mt-8 border-t border-slate-100 pt-6">
                                <div className="flex items-center justify-between mb-4 flex-wrap gap-2">
                                    <h4 className="text-xs font-bold uppercase tracking-wider text-slate-500 m-0">
                                        Flagged Evidence Frames &amp; Proctoring Audit
                                    </h4>
                                    <span className="text-xs text-slate-500">
                                        Risk Score: <strong className={proctoring.risk_score > 40 ? 'text-rose-600 font-bold' : 'text-emerald-600 font-bold'}>{proctoring.risk_score || 0}/100</strong> &bull; Status: <strong className="text-indigo-600 font-bold">{proctoring.severity || 'SAFE'}</strong>
                                        {routineCount > 0 && <> &bull; Routine checks: <strong className="text-slate-700">{routineCount}</strong></>}
                                    </span>
                                </div>

                                {evidenceIncomplete && (
                                    <div
                                        role="status"
                                        className="mb-4 p-3.5 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs"
                                    >
                                        <div className="font-semibold">Proctoring Telemetry May Be Incomplete</div>
                                        <p className="m-0 mt-1 leading-relaxed text-amber-800">
                                            {evidenceGap?.reason
                                                ? `Some proctoring events or snapshots could not be saved during this session (${evidenceGap.reason}).`
                                                : 'Some proctoring events or snapshots could not be saved during this session. Review recorded audio and captured frames directly.'}
                                        </p>
                                    </div>
                                )}

                                {displaySnapshots.length === 0 ? (
                                    isCleanSession ? (
                                        <div className="p-4 bg-emerald-50 border border-emerald-200 rounded-xl text-emerald-900 text-xs">
                                            <div className="font-semibold">Clean Assessment Session</div>
                                            <p className="m-0 mt-1 leading-relaxed">
                                                No visual proctoring violations were recorded during this session.
                                                {routineCount > 0 ? ` ${routineCount} routine interval check(s) were captured.` : ''}
                                            </p>
                                            {onViewSnapshots && allSnapshots.length > 0 && (
                                                <button
                                                    type="button"
                                                    onClick={onViewSnapshots}
                                                    className="mt-2.5 px-3 py-1.5 text-2xs font-semibold text-emerald-800 bg-emerald-100 hover:bg-emerald-200 border border-emerald-300 rounded-lg transition cursor-pointer"
                                                >
                                                    View all {allSnapshots.length} snapshots &rarr;
                                                </button>
                                            )}
                                        </div>
                                    ) : (
                                        <div className="p-4 bg-amber-50 border border-amber-200 rounded-xl text-amber-900 text-xs">
                                            <div className="font-semibold">No Flagged Snapshot Images Available</div>
                                            <p className="m-0 mt-1 leading-relaxed">
                                                Proctoring recorded a {proctoring.severity || 'raised'} risk score of {proctoring.risk_score || 0}/100,
                                                but no violation snapshot images were found. Review the proctoring timeline for the event details.
                                            </p>
                                        </div>
                                    )
                                ) : (
                                    <>
                                        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
                                            {displaySnapshots.map((snap, sIdx) => {
                                                const imgUrl = snap.snapshot_url;
                                                const eventName = snap.event_type || snap.name || 'Flagged Frame';
                                                const isV = snap.is_violation !== false;
                                                const timeDisplay = snap.created_at || snap.started_at;

                                                return (
                                                    <div
                                                        key={snap.id || sIdx}
                                                        className={`bg-white rounded-lg border overflow-hidden cursor-pointer hover:shadow-md transition ${
                                                            isV ? 'border-rose-400 ring-1 ring-rose-200' : 'border-slate-200'
                                                        }`}
                                                        onClick={() => setPreviewImage(imgUrl)}
                                                    >
                                                        <div className="h-28 bg-slate-900 relative">
                                                            <img
                                                                src={imgUrl}
                                                                alt={eventName}
                                                                className="w-full h-full object-cover"
                                                                loading="lazy"
                                                            />
                                                            <span className={`absolute bottom-1.5 left-1.5 text-3xs font-bold px-1.5 py-0.5 rounded text-white ${
                                                                isV ? 'bg-rose-600' : 'bg-slate-800'
                                                            }`}>
                                                                {eventName}
                                                            </span>
                                                        </div>
                                                        <div className="p-2 text-2xs text-slate-500 flex justify-between items-center">
                                                            <span className="text-3xs font-mono truncate">
                                                                {timeDisplay ? new Date(timeDisplay).toLocaleTimeString() : 'Evidence Frame'}
                                                            </span>
                                                            <span className="text-indigo-600 font-semibold text-3xs">Inspect &rarr;</span>
                                                        </div>
                                                    </div>
                                                );
                                            })}
                                        </div>
                                        {(routineCount > 0 || onViewSnapshots) && (
                                            <div className="mt-3 flex items-center justify-between flex-wrap gap-2 text-2xs text-slate-500">
                                                <span>
                                                    {routineCount > 0
                                                        ? `${routineCount} routine interval check(s) are available in the full snapshot viewer.`
                                                        : 'Open the full viewer for every captured frame.'}
                                                </span>
                                                {onViewSnapshots && allSnapshots.length > 0 && (
                                                    <button
                                                        type="button"
                                                        onClick={onViewSnapshots}
                                                        className="px-3 py-1.5 text-2xs font-semibold text-indigo-700 bg-indigo-50 hover:bg-indigo-100 border border-indigo-200 rounded-lg transition cursor-pointer"
                                                    >
                                                        View all {allSnapshots.length} snapshots &rarr;
                                                    </button>
                                                )}
                                            </div>
                                        )}
                                    </>
                                )}
                            </div>
                            )}
                        </div>
                    ))}
                </div>

                {/* Footer */}
                <div className="px-6 py-4 border-t border-slate-100 text-right bg-slate-50/50 shrink-0">
                    <button
                        type="button"
                        onClick={onClose}
                        className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                    >
                        Close Scorecard
                    </button>
                </div>
            </div>

            {/* Modal for Full-Size Snapshot Inspection */}
            {previewImage && (
                <div
                    className="fixed inset-0 z-60 bg-slate-900/80 backdrop-blur-xs flex items-center justify-center p-4 animate-fadeIn"
                    onClick={() => setPreviewImage(null)}
                >
                    <div
                        className="max-w-2xl w-full bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-2xl animate-slideUp"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="px-4 py-3 border-b border-slate-100 flex justify-between items-center">
                            <span className="text-xs font-bold text-slate-900">
                                Flagged Evidence Snapshot
                            </span>
                            <button
                                type="button"
                                onClick={() => setPreviewImage(null)}
                                className="w-7 h-7 rounded-full flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 text-xs transition cursor-pointer"
                            >
                                ✕
                            </button>
                        </div>
                        <div className="p-4 bg-slate-950 flex justify-center">
                            <img
                                src={previewImage}
                                alt="Proctoring violation frame"
                                className="max-w-full max-h-[70vh] object-contain rounded-lg"
                            />
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

