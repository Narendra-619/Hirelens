import React, { useEffect, useState, useMemo } from 'react';
import { fetchAttemptProctoring } from '../api';

const SEVERITY_COLORS = {
    SAFE: { bg: 'bg-emerald-50', text: 'text-emerald-700', border: 'border-emerald-200' },
    LOW: { bg: 'bg-sky-50', text: 'text-sky-700', border: 'border-sky-200' },
    MEDIUM: { bg: 'bg-amber-50', text: 'text-amber-700', border: 'border-amber-200' },
    HIGH: { bg: 'bg-orange-50', text: 'text-orange-700', border: 'border-orange-200' },
    CRITICAL: { bg: 'bg-rose-50', text: 'text-rose-700', border: 'border-rose-200' },
};

export default function SnapshotsViewerModal({
    isOpen,
    onClose,
    attemptId,
    title = 'Proctoring Evidence Snapshots',
    candidateName = '',
}) {
    const [report, setReport] = useState(null);
    const [loading, setLoading] = useState(Boolean(attemptId));
    const [error, setError] = useState('');
    const [previewImage, setPreviewImage] = useState(null);
    const [previewMeta, setPreviewMeta] = useState(null);
    const [activeFilter, setActiveFilter] = useState('all'); // 'all' | 'violations' | 'intervals'

    useEffect(() => {
        if (!isOpen) return;

        if (!attemptId) {
            setReport(null);
            setError('');
            setLoading(false);
            return;
        }

        let mounted = true;
        setReport(null);
        setLoading(true);
        setError('');

        fetchAttemptProctoring(attemptId)
            .then((data) => {
                if (mounted) {
                    setReport(data);
                    setLoading(false);
                }
            })
            .catch((err) => {
                if (mounted) {
                    setError(err.message || 'Could not load snapshots.');
                    setLoading(false);
                }
            });

        return () => {
            mounted = false;
        };
    }, [isOpen, attemptId]);

    // Handle ESC key to close modal
    useEffect(() => {
        if (!isOpen) return;
        const handleKeyDown = (e) => {
            if (e.key === 'Escape') {
                if (previewImage) {
                    setPreviewImage(null);
                    setPreviewMeta(null);
                } else {
                    onClose();
                }
            }
        };
        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [isOpen, previewImage, onClose]);

    const snapshots = useMemo(() => {
        const raw = report?.snapshots || [];
        // If raw snapshots is empty, extract from events with snapshot_url
        if (!raw.length && report?.events) {
            return report.events
                .filter((ev) => ev.snapshot_url)
                .map((ev, i) => {
                    const rawType = String(ev.event_type || ev.type || 'violation');
                    const kind = String(ev.kind || '').toLowerCase();
                    const severity = String(ev.severity || '').toUpperCase();
                    // Only frames backed by a flagged event are violations;
                    // routine interval snapshots must stay unflagged.
                    const isViolation =
                        rawType.toUpperCase() !== 'INTERVAL_SNAPSHOT' &&
                        (kind === 'violation' ||
                            kind === 'direct' ||
                            ['MEDIUM', 'HIGH', 'CRITICAL'].includes(severity));
                    return {
                        id: ev.id || `ev_${i}`,
                        name: `${rawType}.jpg`,
                        snapshot_url: ev.snapshot_url,
                        is_violation: isViolation,
                        event_type: rawType.replace('_', ' '),
                        created_at: ev.timestamp,
                    };
                });
        }
        return raw;
    }, [report]);

    const filteredSnapshots = useMemo(() => {
        if (activeFilter === 'violations') {
            return snapshots.filter((s) => s.is_violation);
        }
        if (activeFilter === 'intervals') {
            return snapshots.filter((s) => !s.is_violation);
        }
        return snapshots;
    }, [snapshots, activeFilter]);

    if (!isOpen) return null;

    const severity = (report?.proctoring_severity || 'SAFE').toUpperCase();
    const sevClass = SEVERITY_COLORS[severity] || SEVERITY_COLORS.SAFE;
    const riskScore = report?.proctoring_risk_score ?? 0;
    const violationCount = snapshots.filter((s) => s.is_violation).length;
    const intervalCount = snapshots.filter((s) => !s.is_violation).length;

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/70 backdrop-blur-xs animate-fadeIn"
            onClick={onClose}
        >
            <div
                className="w-full max-w-5xl max-h-[90vh] flex flex-col bg-white rounded-2xl border border-slate-200 shadow-2xl overflow-hidden animate-slideUp"
                onClick={(e) => e.stopPropagation()}
            >
                {/* Header */}
                <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between shrink-0 bg-white">
                    <div>
                        <div className="flex items-center gap-2.5">
                            <span className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                                Webcam Audit &amp; Snapshot Evidence
                            </span>
                            {attemptId && (
                                <span
                                    className={`inline-flex items-center px-2 py-0.5 rounded-full text-2xs font-semibold border ${sevClass.bg} ${sevClass.text} ${sevClass.border}`}
                                >
                                    {severity} ({riskScore}/100)
                                </span>
                            )}
                        </div>
                        <h3 className="text-base font-bold text-slate-900 mt-0.5">
                            {title} {candidateName ? `• ${candidateName}` : ''}
                        </h3>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        className="w-8 h-8 rounded-full flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition cursor-pointer text-sm"
                        aria-label="Close snapshots modal"
                    >
                        ✕
                    </button>
                </div>

                {/* Subheader & Filter Tabs */}
                {attemptId && (
                <div className="px-6 py-3 bg-slate-50 border-b border-slate-100 flex items-center justify-between flex-wrap gap-3 shrink-0">
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onClick={() => setActiveFilter('all')}
                            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
                                activeFilter === 'all'
                                    ? 'bg-slate-900 text-white shadow-xs'
                                    : 'bg-white text-slate-600 hover:bg-slate-100 border border-slate-200'
                            }`}
                        >
                            All Frames ({snapshots.length})
                        </button>
                        <button
                            type="button"
                            onClick={() => setActiveFilter('violations')}
                            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer flex items-center gap-1.5 ${
                                activeFilter === 'violations'
                                    ? 'bg-rose-600 text-white shadow-xs'
                                    : 'bg-white text-rose-700 hover:bg-rose-50 border border-rose-200'
                            }`}
                        >
                            <span className="w-2 h-2 rounded-full bg-rose-500 animate-pulse" />
                            Flagged Violations ({violationCount})
                        </button>
                        <button
                            type="button"
                            onClick={() => setActiveFilter('intervals')}
                            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
                                activeFilter === 'intervals'
                                    ? 'bg-slate-900 text-white shadow-xs'
                                    : 'bg-white text-slate-600 hover:bg-slate-100 border border-slate-200'
                            }`}
                        >
                            Routine Checks ({intervalCount})
                        </button>
                    </div>

                    <div className="text-2xs text-slate-500">
                        {violationCount > 0 ? (
                            <span className="text-rose-600 font-bold">
                                ⚠ {violationCount} anomaly frame(s) flagged for recruiter inspection
                            </span>
                        ) : (
                            <span className="text-emerald-700 font-medium">✓ No anomaly frames detected</span>
                        )}
                    </div>
                </div>
                )}

                {/* Main Content Area */}
                <div className="p-6 overflow-y-auto grow">
                    {!attemptId && (
                        <div className="p-8 text-center text-xs text-slate-500 bg-slate-50 border border-slate-200 rounded-xl">
                            <p className="font-semibold text-slate-700 mb-1">No Interview Attempt Found</p>
                            <p className="m-0">
                                This application does not have a recorded interview attempt yet.
                                Snapshots become available after the candidate starts the interview.
                            </p>
                        </div>
                    )}

                    {loading && (
                        <div className="py-16 text-center text-slate-500 text-xs">
                            <div className="w-8 h-8 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin mx-auto mb-3" />
                            <p>Loading encrypted proctoring evidence frames from secure storage...</p>
                        </div>
                    )}

                    {error && (
                        <div className="p-4 bg-rose-50 border border-rose-200 rounded-xl text-rose-800 text-xs">
                            <strong className="font-semibold">Error: </strong> {error}
                        </div>
                    )}

                    {attemptId && !loading && !error && filteredSnapshots.length === 0 && (
                        <div className="p-8 text-center text-xs text-slate-500 bg-slate-50 border border-slate-200 rounded-xl">
                            <p className="font-semibold text-slate-700 mb-1">No Snapshots Found</p>
                            <p className="m-0">
                                {activeFilter === 'violations'
                                    ? 'No proctoring violations or mobile device flags were detected during this session.'
                                    : 'No camera snapshots were recorded for this attempt.'}
                            </p>
                        </div>
                    )}

                    {attemptId && !loading && !error && filteredSnapshots.length > 0 && (
                        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-4">
                            {filteredSnapshots.map((snap, idx) => {
                                const isViolation = snap.is_violation;
                                const timeStr = snap.created_at
                                    ? new Date(snap.created_at).toLocaleTimeString()
                                    : `Frame #${idx + 1}`;

                                return (
                                    <div
                                        key={snap.id || idx}
                                        onClick={() => {
                                            setPreviewImage(snap.snapshot_url);
                                            setPreviewMeta(snap);
                                        }}
                                        className={`group relative bg-slate-900 rounded-xl overflow-hidden border cursor-pointer transition hover:shadow-lg ${
                                            isViolation
                                                ? 'border-rose-400 ring-2 ring-rose-300/60'
                                                : 'border-slate-200 hover:border-indigo-300'
                                        }`}
                                    >
                                        {/* Image thumbnail */}
                                        <div className="h-36 w-full relative bg-slate-950 flex items-center justify-center overflow-hidden">
                                            <img
                                                src={snap.snapshot_url}
                                                alt={snap.event_type || 'Webcam Snapshot'}
                                                className="w-full h-full object-cover transition duration-300 group-hover:scale-105"
                                                loading="lazy"
                                            />
                                            {/* Hover Zoom Overlay */}
                                            <div className="absolute inset-0 bg-slate-900/40 opacity-0 group-hover:opacity-100 transition flex items-center justify-center">
                                                <span className="px-2.5 py-1 rounded bg-white/90 text-slate-900 text-2xs font-bold shadow-xs">
                                                    🔍 Click to enlarge
                                                </span>
                                            </div>
                                        </div>

                                        {/* Frame Metadata Footer */}
                                        <div className="p-2.5 bg-white border-t border-slate-100 flex items-center justify-between text-2xs">
                                            <div>
                                                <div
                                                    className={`font-bold truncate max-w-[120px] ${
                                                        isViolation ? 'text-rose-600' : 'text-slate-800'
                                                    }`}
                                                >
                                                    {snap.event_type || (isViolation ? 'Violation' : 'Routine Check')}
                                                </div>
                                                <div className="text-slate-400 font-mono text-3xs mt-0.5">
                                                    {timeStr}
                                                </div>
                                            </div>

                                            <span
                                                className={`px-1.5 py-0.5 rounded text-3xs font-black uppercase ${
                                                    isViolation
                                                        ? 'bg-rose-100 text-rose-700'
                                                        : 'bg-slate-100 text-slate-600'
                                                }`}
                                            >
                                                {isViolation ? 'FLAG' : 'CHECK'}
                                            </span>
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>

                {/* Footer Note */}
                <div className="px-6 py-3 border-t border-slate-100 bg-white flex items-center justify-between shrink-0 text-2xs text-slate-400">
                    <div>
                        Frames captured client-side and secured in encrypted storage. Strictly for authorized recruiter review.
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        className="px-4 py-1.5 bg-slate-900 hover:bg-slate-800 text-white rounded-lg text-xs font-semibold transition cursor-pointer"
                    >
                        Close
                    </button>
                </div>
            </div>

            {/* High-Resolution Full-Size Lightbox Modal */}
            {previewImage && (
                <div
                    className="fixed inset-0 z-60 bg-slate-950/85 backdrop-blur-md flex items-center justify-center p-4 animate-fadeIn"
                    onClick={() => {
                        setPreviewImage(null);
                        setPreviewMeta(null);
                    }}
                >
                    <div
                        className="max-w-4xl w-full bg-slate-900 rounded-2xl border border-slate-700 overflow-hidden shadow-2xl animate-slideUp flex flex-col"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Lightbox Header */}
                        <div className="px-5 py-3 border-b border-slate-800 flex justify-between items-center bg-slate-950/80">
                            <div>
                                <span className="text-xs font-bold text-white flex items-center gap-2">
                                    {previewMeta?.is_violation && (
                                        <span className="w-2 h-2 rounded-full bg-rose-500 animate-pulse" />
                                    )}
                                    {previewMeta?.event_type || 'Captured Evidence Frame'}
                                </span>
                                <span className="text-2xs text-slate-400 font-mono block mt-0.5">
                                    {previewMeta?.name} • {previewMeta?.created_at ? new Date(previewMeta.created_at).toLocaleString() : ''}
                                </span>
                            </div>
                            <button
                                type="button"
                                onClick={() => {
                                    setPreviewImage(null);
                                    setPreviewMeta(null);
                                }}
                                className="w-8 h-8 rounded-full flex items-center justify-center text-slate-400 hover:text-white hover:bg-slate-800 text-sm transition cursor-pointer"
                            >
                                ✕
                            </button>
                        </div>

                        {/* Image Canvas */}
                        <div className="p-4 bg-black flex items-center justify-center min-h-[400px] max-h-[75vh]">
                            <img
                                src={previewImage}
                                alt="High Resolution Evidence Frame"
                                className="max-w-full max-h-[70vh] rounded-lg object-contain shadow-2xl"
                            />
                        </div>

                        {/* Lightbox Footer */}
                        <div className="px-5 py-2.5 bg-slate-950 border-t border-slate-800 flex items-center justify-between text-2xs text-slate-400">
                            <span>
                                Frame downscaled to 640px JPEG with in-browser detection bounding boxes and timestamp watermarking.
                            </span>
                            <a
                                href={previewImage}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-indigo-400 hover:text-indigo-300 font-medium underline"
                            >
                                Open original &rarr;
                            </a>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

