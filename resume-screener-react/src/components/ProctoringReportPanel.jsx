import React, { useState, useEffect } from 'react';
import { fetchAttemptProctoring } from '../api';
import AudioTrackPlayer from './AudioTrackPlayer';
import { formatRound3AnswerScores, formatRound3OverallScore } from '../lib/round3Interview';

const SEVERITY_CLASSES = {
    SAFE: { bg: 'bg-emerald-50', text: 'text-emerald-700', border: 'border-emerald-200' },
    LOW: { bg: 'bg-sky-50', text: 'text-sky-700', border: 'border-sky-200' },
    MEDIUM: { bg: 'bg-amber-50', text: 'text-amber-700', border: 'border-amber-200' },
    HIGH: { bg: 'bg-orange-50', text: 'text-orange-700', border: 'border-orange-200' },
    CRITICAL: { bg: 'bg-rose-50', text: 'text-rose-700', border: 'border-rose-200' },
};

export function ProctoringReportPanel({ attemptId, precheckData: propPrecheck = null }) {
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [report, setReport] = useState(null);
    const [previewImage, setPreviewImage] = useState(null);

    useEffect(() => {
        if (!attemptId) {
            setLoading(false);
            return;
        }

        let isMounted = true;
        setLoading(true);
        setError('');

        fetchAttemptProctoring(attemptId)
            .then((data) => {
                if (isMounted) {
                    setReport(data);
                    setLoading(false);
                }
            })
            .catch((err) => {
                if (isMounted) {
                    setError(err.message || 'Could not load proctoring audit log.');
                    setLoading(false);
                }
            });

        return () => {
            isMounted = false;
        };
    }, [attemptId]);

    if (!attemptId) {
        return (
            <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 text-center text-slate-500 text-xs">
                <p>Round 3 HR interview has not been started yet. Proctoring logs will appear once an attempt begins.</p>
            </div>
        );
    }

    if (loading) {
        return (
            <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-8 text-center text-slate-500 text-xs">
                <div className="w-6 h-6 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin mx-auto mb-3" />
                <p>Loading AI proctoring telemetry &amp; recomputing server risk score...</p>
            </div>
        );
    }

    if (error) {
        return (
            <div className="bg-white rounded-xl border-l-4 border-l-rose-500 border border-slate-200 shadow-sm p-6 text-xs">
                <div className="text-rose-700 font-bold mb-1">
                    Failed to load proctoring data
                </div>
                <p className="text-slate-500 m-0">{error}</p>
            </div>
        );
    }

    const riskScore = report?.proctoring_risk_score ?? 0;
    const severity = (report?.proctoring_severity || 'SAFE').toUpperCase();
    const sev = SEVERITY_CLASSES[severity] || SEVERITY_CLASSES.SAFE;
    const passMark = Number(report?.pass_mark ?? 65);
    const reviewThreshold = Number(report?.review_threshold ?? 55);
    const precheck = report?.precheck_data || propPrecheck || {};
    const events = report?.events || [];
    const answers = report?.answers || [];
    const breakdown = report?.breakdown || {};
    const snapshots = report?.snapshots || [];

    const formatOffset = (seconds) => {
        const s = Math.round(seconds || 0);
        const mins = Math.floor(s / 60);
        const secs = s % 60;
        return `+${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
    };

    return (
        <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-6">
            {/* Header with Risk Score Gauge */}
            <div className="flex justify-between items-start flex-wrap gap-4 pb-4 border-b border-slate-100">
                <div>
                    <div className="flex items-center gap-2.5">
                        <h3 className="text-base font-bold text-slate-900 m-0">AI Proctoring &amp; Integrity Audit</h3>
                        <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border ${sev.bg} ${sev.text} ${sev.border}`}>
                            {severity} ({riskScore}/100)
                        </span>
                    </div>
                    <p className="text-xs text-slate-500 mt-1 m-0">
                        In-browser detection pipeline with server-side tamper-proof risk scoring.
                    </p>
                </div>

                {/* Score gauge mini-card */}
                <div className={`p-3 bg-slate-50 rounded-xl border ${sev.border} text-right min-w-[150px]`}>
                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                        Integrity Risk Score
                    </div>
                    <div className={`text-2xl font-black ${sev.text} leading-tight`}>
                        {riskScore} <span className="text-xs font-medium text-slate-400">/ 100</span>
                    </div>
                    <div className="text-2xs text-slate-500 mt-0.5">
                        {report?.total_flags || 0} flagged events
                    </div>
                </div>
            </div>

            {/* Mandatory Informational Disclaimer */}
            <div className="p-3 rounded-lg bg-indigo-50/60 border-l-4 border-indigo-500 text-xs text-indigo-950 leading-relaxed">
                <strong className="font-semibold">Informational Notice:</strong> Flags are automated and may be wrong; low light, glasses, and camera angle affect results.
                Proctoring signals are purely informational for the recruiter — review before acting.
            </div>

            {/* Diagnostics & Pre-check Quality Metrics */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="p-3.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                        CAMERA / LIGHTING
                    </div>
                    <div className="text-xs font-bold text-slate-900 mt-1">
                        {precheck.camera_ok !== false ? 'Verified (Adequate)' : 'Check Flagged'}
                    </div>
                    {precheck.lighting_lux && (
                        <div className="text-2xs text-slate-500 mt-0.5">Luminance: {precheck.lighting_lux}</div>
                    )}
                </div>

                <div className="p-3.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                        MICROPHONE INPUT
                    </div>
                    <div className="text-xs font-bold text-slate-900 mt-1">
                        {precheck.mic_quality || 'Clean Audio'}
                    </div>
                    {precheck.mic_volume_pct && (
                        <div className="text-2xs text-slate-500 mt-0.5">Level: {precheck.mic_volume_pct}%</div>
                    )}
                </div>

                <div className="p-3.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                        NOISE FLOOR / SNR
                    </div>
                    <div className="text-xs font-bold text-slate-900 mt-1">
                        {precheck.noise_level || 'Low Ambient Noise'}
                    </div>
                    {precheck.upload_speed_kbps && (
                        <div className="text-2xs text-slate-500 mt-0.5">Network: {precheck.upload_speed_kbps} kbps</div>
                    )}
                </div>
            </div>

            {/* Violation Counts Breakdown Badges */}
            {Object.keys(breakdown).length > 0 && (
                <div>
                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400 mb-2">
                        Violation Type Breakdown
                    </div>
                    <div className="flex flex-wrap gap-2">
                        {Object.entries(breakdown).map(([vType, item]) => (
                            <div
                                key={vType}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-xs font-medium"
                            >
                                <span className="font-semibold text-slate-800">{vType}:</span>
                                <span className={item.total_count > 0 ? 'text-amber-600 font-semibold' : 'text-slate-500'}>
                                    {item.total_count} episode(s)
                                </span>
                                <span className="text-2xs text-slate-400">({item.points} pts)</span>
                            </div>
                        ))}
                    </div>
                </div>
            )}

            {/* Candidate Spoken Answers & AI Evaluation */}
            {answers.length > 0 && (
                <div>
                    <div className="flex justify-between items-center mb-3 flex-wrap gap-2">
                        <div className="text-xs font-bold uppercase tracking-wider text-slate-700">
                            Candidate Interview Answers &amp; AI Evaluation ({answers.length})
                        </div>
                        {report?.overall_score != null && (
                            <span className={`text-xs font-bold ${
                                report.overall_score >= passMark ? 'text-emerald-600' : report.overall_score >= reviewThreshold ? 'text-amber-600' : 'text-rose-600'
                            }`}>
                                Overall Score: {formatRound3OverallScore(report.overall_score)} ({report.ai_recommendation || 'Evaluated'})
                            </span>
                        )}
                    </div>

                    <div className="space-y-4">
                        {answers.map((ans, idx) => {
                            const metrics = ans.delivery_metrics || {};
                            const { overall, relevance, clarity, behavioral, overallLabel } = formatRound3AnswerScores(ans.scores);

                            return (
                                <div
                                    key={ans.id || idx}
                                    className="p-4 rounded-xl border border-slate-200 bg-white shadow-2xs"
                                >
                                    {/* Question Header & Scores Pill */}
                                    <div className="flex justify-between items-start flex-wrap gap-2 mb-2">
                                        <div>
                                            <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
                                                {ans.question_category || 'Question'} {idx + 1}
                                            </span>
                                            <h4 className="text-xs font-bold text-slate-900 mt-1 leading-snug">
                                                {ans.question_prompt}
                                            </h4>
                                        </div>

                                        <div className="text-right">
                                            <span className={`inline-flex items-center px-2.5 py-1 rounded-lg text-xs font-bold border ${
                                                overall === null
                                                    ? 'bg-slate-50 text-slate-600 border-slate-200'
                                                    : overall >= passMark
                                                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                                    : overall >= reviewThreshold
                                                      ? 'bg-amber-50 text-amber-700 border-amber-200'
                                                      : 'bg-rose-50 text-rose-700 border-rose-200'
                                            }`}>
                                                {overallLabel}
                                            </span>
                                        </div>
                                    </div>

                                    {/* Audio Playback Player */}
                                    {ans.audio_url && (
                                        <div className="my-2.5">
                                            <AudioTrackPlayer
                                                src={ans.audio_url}
                                                expectedDurationSec={ans.audio_duration_sec || metrics.duration_sec || 0}
                                                title={`Spoken Audio Track`}
                                            />
                                        </div>
                                    )}

                                    {/* AI Speech-to-Text Transcript */}
                                    {ans.transcript && (
                                        <div className="my-2.5 p-3 bg-slate-50 rounded-lg border-l-4 border-indigo-500">
                                            <div className="text-2xs font-bold uppercase tracking-wider text-indigo-600 mb-1">
                                                AI Speech-to-Text Transcription
                                            </div>
                                            <p className="text-xs text-slate-700 italic leading-relaxed m-0">
                                                &ldquo;{ans.transcript}&rdquo;
                                            </p>
                                        </div>
                                    )}

                                    {/* Evaluation Metrics Breakdown */}
                                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 my-2.5">
                                        <div className="p-2.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                                            <div className="text-2xs text-slate-500">Relevance &amp; Depth</div>
                                            <div className={`text-sm font-bold mt-0.5 ${relevance === null ? 'text-slate-500' : relevance >= passMark ? 'text-emerald-600' : 'text-amber-600'}`}>{relevance !== null ? `${relevance}%` : '—'}</div>
                                        </div>
                                        <div className="p-2.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                                            <div className="text-2xs text-slate-500">Clarity &amp; Structure</div>
                                            <div className={`text-sm font-bold mt-0.5 ${clarity === null ? 'text-slate-500' : clarity >= passMark ? 'text-emerald-600' : 'text-amber-600'}`}>{clarity !== null ? `${clarity}%` : '—'}</div>
                                        </div>
                                        <div className="p-2.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                                            <div className="text-2xs text-slate-500">Behavioral / Fit</div>
                                            <div className={`text-sm font-bold mt-0.5 ${behavioral === null ? 'text-slate-500' : behavioral >= passMark ? 'text-emerald-600' : 'text-amber-600'}`}>{behavioral !== null ? `${behavioral}%` : '—'}</div>
                                        </div>
                                        <div className="p-2.5 bg-slate-50 rounded-lg border border-slate-100 text-xs">
                                            <div className="text-2xs text-slate-500">Delivery Pace</div>
                                            <div className="text-xs font-semibold text-slate-800 mt-0.5">{metrics.speaking_pace || 'Normal'}</div>
                                        </div>
                                    </div>

                                    {/* AI Reasoning */}
                                    {ans.ai_reasoning && (
                                        <div className="text-xs text-slate-600 leading-relaxed my-2">
                                            <strong className="text-slate-900 font-semibold">AI Evaluator Note: </strong>
                                            {ans.ai_reasoning}
                                        </div>
                                    )}

                                    {/* Strengths & Improvements tags */}
                                    <div className="flex flex-wrap gap-4 text-xs mt-2">
                                        {Array.isArray(ans.strengths) && ans.strengths.length > 0 && (
                                            <div>
                                                <span className="text-emerald-700 font-semibold">Key Strengths: </span>
                                                <span className="text-slate-600">{ans.strengths.join(' • ')}</span>
                                            </div>
                                        )}
                                        {Array.isArray(ans.improvements) && ans.improvements.length > 0 && (
                                            <div>
                                                <span className="text-amber-700 font-semibold">Areas for Review: </span>
                                                <span className="text-slate-600">{ans.improvements.join(' • ')}</span>
                                            </div>
                                        )}
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                </div>
            )}

            {/* Camera Evidence Snapshots Gallery */}
            <div>
                <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
                    <div className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                        Camera Evidence Snapshots ({snapshots.length} frames)
                    </div>
                    {snapshots.filter((s) => s.is_violation).length > 0 && (
                        <span className="text-2xs font-bold text-rose-600 bg-rose-50 border border-rose-200 px-2 py-0.5 rounded-full">
                            ⚠ {snapshots.filter((s) => s.is_violation).length} Flagged Anomaly Frame(s)
                        </span>
                    )}
                </div>

                {snapshots.length > 0 ? (
                    <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
                        {snapshots.map((snap, sIdx) => {
                            const isV = snap.is_violation;
                            return (
                                <div
                                    key={snap.id || sIdx}
                                    onClick={() => setPreviewImage(snap.snapshot_url)}
                                    className={`bg-white rounded-lg border overflow-hidden cursor-pointer hover:shadow-md transition ${
                                        isV ? 'border-rose-400 ring-2 ring-rose-300/60' : 'border-slate-200 hover:border-indigo-300'
                                    }`}
                                >
                                    <div className="h-28 bg-slate-900 relative">
                                        <img
                                            src={snap.snapshot_url}
                                            alt={snap.event_type || 'Webcam Frame'}
                                            className="w-full h-full object-cover"
                                            loading="lazy"
                                        />
                                        <div className="absolute top-1.5 left-1.5">
                                            <span
                                                className={`px-1.5 py-0.5 rounded text-3xs font-black uppercase ${
                                                    isV ? 'bg-rose-600 text-white' : 'bg-slate-800/80 text-white'
                                                }`}
                                            >
                                                {snap.event_type || (isV ? 'Flagged' : 'Routine')}
                                            </span>
                                        </div>
                                    </div>
                                    <div className="p-2 text-2xs flex justify-between items-center bg-white">
                                        <span className="text-slate-500 font-mono text-3xs truncate">
                                            {snap.created_at ? new Date(snap.created_at).toLocaleTimeString() : `Frame #${sIdx + 1}`}
                                        </span>
                                        <span className="text-indigo-600 font-semibold text-3xs">
                                            Inspect &rarr;
                                        </span>
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                ) : (
                    <div className="p-4 bg-slate-50 border border-slate-200 rounded-xl text-xs text-slate-500 text-center">
                        No webcam snapshots recorded for this session.
                    </div>
                )}
            </div>

            {/* Chronological Event Timeline */}
            <div>
                <div className="text-2xs font-bold uppercase tracking-wider text-slate-400 mb-2">
                    Chronological Proctoring Timeline ({events.length} records)
                </div>

                {events.length === 0 ? (
                    <div className="p-4 text-center text-xs text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-xl font-medium">
                        <div>No proctoring violations recorded. Candidate maintained normal presence and focus throughout.</div>
                    </div>
                ) : (
                    <div className="space-y-2">
                        {events.map((ev, idx) => {
                            const isViolation = ev.kind === 'violation' || ev.kind === 'direct';
                            const evSeverity = (ev.severity || 'LOW').toUpperCase();
                            const evSev = SEVERITY_CLASSES[evSeverity] || SEVERITY_CLASSES.LOW;

                            return (
                                <div
                                    key={ev.id || idx}
                                    className={`flex items-center justify-between p-2.5 rounded-lg border text-xs ${
                                        isViolation ? 'bg-slate-50 border-slate-200' : 'bg-slate-50/50 border-slate-100'
                                    }`}
                                >
                                    <div className="flex items-center gap-3">
                                        {/* Timestamp / offset */}
                                        <div className="font-mono text-slate-400 text-2xs min-w-[50px]">
                                            {formatOffset(ev.offset_seconds)}
                                        </div>

                                        {/* Severity pill */}
                                        <span className={`px-1.5 py-0.5 rounded text-2xs font-bold border ${evSev.bg} ${evSev.text} ${evSev.border}`}>
                                            {evSeverity}
                                        </span>

                                        {/* Event name & details */}
                                        <div>
                                            <span className="font-semibold text-slate-800">{ev.event_type}</span>
                                            {ev.duration_seconds > 0 && (
                                                <span className="text-slate-400 text-2xs ml-1.5">
                                                    (duration: {ev.duration_seconds}s)
                                                </span>
                                            )}
                                            {ev.question_id && (
                                                <span className="text-indigo-600 text-2xs ml-1.5">
                                                    Q: {ev.question_id}
                                                </span>
                                            )}
                                        </div>
                                    </div>

                                    {/* Snapshot Thumbnail / Preview Button */}
                                    {ev.snapshot_url ? (
                                        <button
                                            type="button"
                                            onClick={() => setPreviewImage(ev.snapshot_url)}
                                            className="px-2.5 py-1 text-2xs font-semibold text-indigo-600 bg-white hover:bg-indigo-50 border border-indigo-200 rounded-md transition shadow-2xs cursor-pointer"
                                        >
                                            Evidence Frame
                                        </button>
                                    ) : (
                                        <span className="text-2xs text-slate-400">No snapshot</span>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}
            </div>

            {/* Modal for Annotated Evidence Snapshot Inspection */}
            {previewImage && (
                <div
                    className="fixed inset-0 z-50 bg-slate-900/80 backdrop-blur-xs flex items-center justify-center p-4 animate-fadeIn"
                    onClick={() => setPreviewImage(null)}
                >
                    <div
                        className="max-w-2xl w-full bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-2xl animate-slideUp"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="px-4 py-3 border-b border-slate-100 flex justify-between items-center">
                            <div className="text-xs font-bold text-slate-900">
                                Captured Evidence Frame (AI Detection Overlay)
                            </div>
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
                                alt="Proctoring Evidence Frame"
                                className="max-w-full max-h-[70vh] rounded-lg object-contain"
                            />
                        </div>

                        <div className="px-4 py-2.5 text-2xs text-slate-500 bg-slate-50 border-t border-slate-100">
                            Frame downscaled to 640px JPEG with in-browser bounding box annotations and timestamp watermark.
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

export default ProctoringReportPanel;
