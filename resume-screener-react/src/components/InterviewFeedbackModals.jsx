import React, { useEffect, useState } from 'react';
import { Modal } from './Modal';
import { Button } from './Shared';
import { fetchRejectionFeedbackPreview } from '../api';

export function FinalInterviewModal({
    isOpen,
    onClose,
    onSubmit,
    candidate,
    roleTitle,
    compositeScore,
    requiresOverride = false,
    busy = false,
}) {
    const today = new Date();
    today.setDate(today.getDate() + 3);
    const defaultDate = today.toISOString().split('T')[0];

    const [interviewDate, setInterviewDate] = useState(defaultDate);
    const [interviewTime, setInterviewTime] = useState('11:00 AM IST');
    const [interviewLocation, setInterviewLocation] = useState('HireLens Corporate Office - Conference Room 4B (or Virtual Link)');
    const [pocName, setPocName] = useState('Recruitment Lead');
    const [pocEmail, setPocEmail] = useState('recruiting@hirelens.com');
    const [notes, setNotes] = useState('Please bring a government-issued photo ID and a short presentation of your past production architecture.');
    const [overrideReason, setOverrideReason] = useState('');

    useEffect(() => {
        if (isOpen) setOverrideReason('');
    }, [isOpen]);

    const handleSubmit = (e) => {
        e.preventDefault();
        onSubmit({
            interview_date: interviewDate,
            interview_time: interviewTime,
            interview_location: interviewLocation,
            poc_name: pocName,
            poc_email: pocEmail,
            notes,
            override_reason: requiresOverride ? overrideReason.trim() : null,
        });
    };

    return (
        <Modal isOpen={isOpen} onClose={onClose} maxWidth={620}>
            <div>
                <div className="flex items-center justify-between pb-4 mb-4 border-b border-slate-100">
                    <div>
                        <div className="text-2xs font-bold uppercase tracking-wider text-slate-400">
                            Round 4 &bull; Final Selection
                        </div>
                        <h2 className="text-base font-bold text-slate-900 mt-0.5">
                            Schedule Final Interview &amp; Offer
                        </h2>
                    </div>
                    {compositeScore !== null && compositeScore !== undefined && (
                        <div className="bg-slate-50 border border-slate-200 rounded-lg px-3 py-1.5 text-right">
                            <div className="text-2xs text-slate-500 font-bold uppercase tracking-wider">Cumulative Score</div>
                            <div className="text-sm font-black text-indigo-600">{compositeScore}%</div>
                        </div>
                    )}
                </div>

                <div className="bg-slate-50 border border-slate-200/80 rounded-xl p-3.5 mb-4 text-xs text-slate-700 leading-relaxed">
                    Advancing <strong className="text-slate-900">{candidate?.full_name || 'Candidate'}</strong> for <strong className="text-slate-900">{roleTitle || 'Open Role'}</strong>. 
                    This will set their stage to <strong className="text-slate-900">Offer</strong> and dispatch an official invitation email with the logistics below.
                </div>

                <form onSubmit={handleSubmit} className="space-y-3.5">
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <div>
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Interview Date *
                            </label>
                            <input
                                type="date"
                                required
                                value={interviewDate}
                                onChange={(e) => setInterviewDate(e.target.value)}
                                className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                            />
                        </div>
                        <div>
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Time &amp; Timezone *
                            </label>
                            <input
                                type="text"
                                required
                                placeholder="e.g. 11:00 AM IST"
                                value={interviewTime}
                                onChange={(e) => setInterviewTime(e.target.value)}
                                className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                            />
                        </div>
                    </div>

                    <div>
                        <label className="block text-xs font-semibold text-slate-700 mb-1">
                            Location / Venue / Virtual Room *
                        </label>
                        <input
                            type="text"
                            required
                            placeholder="e.g. Corporate HQ - 7th Floor Executive Room or Google Meet URL"
                            value={interviewLocation}
                            onChange={(e) => setInterviewLocation(e.target.value)}
                            className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                        />
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <div>
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Primary Contact Name
                            </label>
                            <input
                                type="text"
                                placeholder="e.g. Sarah Connor"
                                value={pocName}
                                onChange={(e) => setPocName(e.target.value)}
                                className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                            />
                        </div>
                        <div>
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Primary Contact Email
                            </label>
                            <input
                                type="email"
                                placeholder="e.g. talent@hirelens.com"
                                value={pocEmail}
                                onChange={(e) => setPocEmail(e.target.value)}
                                className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                            />
                        </div>
                    </div>

                    <div>
                        <label className="block text-xs font-semibold text-slate-700 mb-1">
                            Instructions / Special Notes for Candidate
                        </label>
                        <textarea
                            rows={3}
                            placeholder="Add parking details, visitor registration, dress code, or required equipment..."
                            value={notes}
                            onChange={(e) => setNotes(e.target.value)}
                            className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 resize-none"
                        />
                    </div>

                    {requiresOverride && (
                        <div className="p-3 rounded-lg bg-amber-50 border border-amber-300">
                            <label className="block text-xs font-semibold text-amber-900 mb-1">
                                Written override reason *
                            </label>
                            <p className="text-2xs text-amber-800 mb-2 leading-relaxed">
                                Round 3 is failing/missing or carries HIGH/CRITICAL proctoring risk.
                                The server requires a written reason before this offer can be extended.
                            </p>
                            <textarea
                                rows={3}
                                required
                                placeholder="Explain why the panel is overriding the Round 3 result..."
                                value={overrideReason}
                                onChange={(e) => setOverrideReason(e.target.value)}
                                className="w-full px-3 py-2 text-xs rounded-lg border border-amber-300 bg-white focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-amber-500 resize-none"
                            />
                        </div>
                    )}

                    <div className="flex justify-end gap-2.5 pt-4 border-t border-slate-100">
                        <button
                            type="button"
                            onClick={onClose}
                            disabled={busy}
                            className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            disabled={busy || (requiresOverride && !overrideReason.trim())}
                            className="px-4 py-2 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            {busy ? 'Sending Invitation...' : 'Send Final Interview Invitation & Extend Offer'}
                        </button>
                    </div>
                </form>
            </div>
        </Modal>
    );
}

export function ConstructiveRejectionModal({
    isOpen,
    onClose,
    onSubmit,
    applicationId,
    candidate,
    roleTitle,
    compositeScore,
    busy = false,
}) {
    const [loadingPreview, setLoadingPreview] = useState(false);
    const [strengths, setStrengths] = useState([]);
    const [growthAreas, setGrowthAreas] = useState([]);
    const [recruiterNote, setRecruiterNote] = useState('');
    const [reason, setReason] = useState('Candidate did not qualify after multi-round technical and interview assessment.');
    const [sendEmail, setSendEmail] = useState(true);

    const [newStrength, setNewStrength] = useState('');
    const [newGrowth, setNewGrowth] = useState('');

    useEffect(() => {
        if (!isOpen || !applicationId) return;
        let isMounted = true;
        setLoadingPreview(true);
        fetchRejectionFeedbackPreview(applicationId)
            .then((data) => {
                if (!isMounted) return;
                setStrengths(data.strengths || []);
                setGrowthAreas(data.growth_areas || []);
                if (data.default_note) {
                    setRecruiterNote(data.default_note);
                }
            })
            .catch(() => {
                if (!isMounted) return;
                setStrengths([
                    'Demonstrated strong commitment through multi-round assessments.',
                    'Solid grasp of foundational software engineering principles.',
                ]);
                setGrowthAreas([
                    'Deepen practical problem-solving on high-complexity algorithmic challenges under strict time boundaries.',
                    'Expand hands-on project depth with cloud infrastructure and system architecture metrics.',
                ]);
            })
            .finally(() => {
                if (isMounted) setLoadingPreview(false);
            });

        return () => {
            isMounted = false;
        };
    }, [isOpen, applicationId]);

    const handleRemoveStrength = (idx) => {
        setStrengths((prev) => prev.filter((_, i) => i !== idx));
    };

    const handleAddStrength = () => {
        if (!newStrength.trim()) return;
        setStrengths((prev) => [...prev, newStrength.trim()]);
        setNewStrength('');
    };

    const handleRemoveGrowth = (idx) => {
        setGrowthAreas((prev) => prev.filter((_, i) => i !== idx));
    };

    const handleAddGrowth = () => {
        if (!newGrowth.trim()) return;
        setGrowthAreas((prev) => [...prev, newGrowth.trim()]);
        setNewGrowth('');
    };

    const handleSubmit = (e) => {
        e.preventDefault();
        onSubmit({
            reason,
            send_feedback_email: sendEmail,
            strengths,
            growth_areas: growthAreas,
            recruiter_note: recruiterNote,
        });
    };

    return (
        <Modal isOpen={isOpen} onClose={onClose} maxWidth={640}>
            <div>
                <div className="flex items-center justify-between pb-4 mb-4 border-b border-slate-100">
                    <div>
                        <div className="text-2xs font-bold uppercase tracking-wider text-rose-600">
                            Assessment Outcome
                        </div>
                        <h2 className="text-base font-bold text-slate-900 mt-0.5">
                            Constructive Candidate Feedback &amp; Rejection
                        </h2>
                    </div>
                    {compositeScore !== null && compositeScore !== undefined && (
                        <div className="bg-slate-50 border border-slate-200 rounded-lg px-3 py-1.5 text-right">
                            <div className="text-2xs text-slate-500 font-bold uppercase tracking-wider">Cumulative Score</div>
                            <div className="text-sm font-black text-rose-600">{compositeScore}%</div>
                        </div>
                    )}
                </div>

                <div className="bg-rose-50/70 border border-rose-200 rounded-xl p-3.5 mb-4 text-xs text-rose-900 leading-relaxed">
                    Candidates who participated in all evaluation rounds receive a constructive, growth-oriented feedback report detailing their demonstrated strengths and specific skill shortcomings.
                </div>

                {loadingPreview ? (
                    <div className="py-8 text-center text-xs text-slate-500 font-medium">
                        Synthesizing evaluation metrics and strengths across rounds...
                    </div>
                ) : (
                    <form onSubmit={handleSubmit} className="space-y-4">
                        <div>
                            <div className="flex justify-between items-center mb-1.5">
                                <label className="text-xs font-semibold text-emerald-800">
                                    Demonstrated Strengths (Highlighted to Candidate)
                                </label>
                                <span className="text-2xs text-slate-500">{strengths.length} items</span>
                            </div>
                            <div className="space-y-1.5 mb-2">
                                {strengths.map((str, idx) => (
                                    <div key={idx} className="flex items-center justify-between bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-1.5 text-xs text-emerald-900">
                                        <span>&bull; {str}</span>
                                        <button
                                            type="button"
                                            onClick={() => handleRemoveStrength(idx)}
                                            className="text-emerald-700 hover:text-emerald-900 font-bold px-1 transition cursor-pointer"
                                            title="Remove"
                                        >
                                            ✕
                                        </button>
                                    </div>
                                ))}
                            </div>
                            <div className="flex gap-2">
                                <input
                                    type="text"
                                    placeholder="Add custom strength..."
                                    value={newStrength}
                                    onChange={(e) => setNewStrength(e.target.value)}
                                    onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); handleAddStrength(); } }}
                                    className="flex-1 px-3 py-1.5 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-emerald-500 focus:border-emerald-500"
                                />
                                <button
                                    type="button"
                                    onClick={handleAddStrength}
                                    className="px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                >
                                    + Add
                                </button>
                            </div>
                        </div>

                        <div>
                            <div className="flex justify-between items-center mb-1.5">
                                <label className="text-xs font-semibold text-indigo-900">
                                    Identified Shortcomings &amp; Growth Areas
                                </label>
                                <span className="text-2xs text-slate-500">{growthAreas.length} items</span>
                            </div>
                            <div className="space-y-1.5 mb-2">
                                {growthAreas.map((gro, idx) => (
                                    <div key={idx} className="flex items-center justify-between bg-indigo-50 border border-indigo-200 rounded-lg px-3 py-1.5 text-xs text-indigo-950">
                                        <span>&bull; {gro}</span>
                                        <button
                                            type="button"
                                            onClick={() => handleRemoveGrowth(idx)}
                                            className="text-indigo-700 hover:text-indigo-900 font-bold px-1 transition cursor-pointer"
                                            title="Remove"
                                        >
                                            ✕
                                        </button>
                                    </div>
                                ))}
                            </div>
                            <div className="flex gap-2">
                                <input
                                    type="text"
                                    placeholder="Add custom shortcoming / growth tip..."
                                    value={newGrowth}
                                    onChange={(e) => setNewGrowth(e.target.value)}
                                    onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); handleAddGrowth(); } }}
                                    className="flex-1 px-3 py-1.5 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                                />
                                <button
                                    type="button"
                                    onClick={handleAddGrowth}
                                    className="px-3 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                                >
                                    + Add
                                </button>
                            </div>
                        </div>

                        <div>
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Personal Recruiter Feedback Note (Optional)
                            </label>
                            <textarea
                                rows={2}
                                placeholder="Encouraging personal note or advice for next application..."
                                value={recruiterNote}
                                onChange={(e) => setRecruiterNote(e.target.value)}
                                className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 resize-none"
                            />
                        </div>

                        <div className="bg-slate-50 border border-slate-200/80 rounded-xl p-3.5">
                            <label className="flex items-center gap-2.5 cursor-pointer text-xs text-slate-900 font-semibold">
                                <input
                                    type="checkbox"
                                    checked={sendEmail}
                                    onChange={(e) => setSendEmail(e.target.checked)}
                                    className="w-4 h-4 rounded text-slate-900 focus:ring-slate-900 cursor-pointer"
                                />
                                Dispatch formal constructive feedback email to candidate
                            </label>
                            <div className="text-2xs text-slate-500 mt-1 ml-6 leading-relaxed">
                                {sendEmail 
                                    ? `Candidate will receive a professional breakdown email at ${candidate?.email || 'their email'}.`
                                    : 'No email will be sent. The candidate status will simply change to Rejected in the database.'}
                            </div>
                        </div>

                        <div className="flex justify-end gap-2.5 pt-4 border-t border-slate-100">
                            <button
                                type="button"
                                onClick={onClose}
                                disabled={busy}
                                className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                            >
                                Cancel
                            </button>
                            <button
                                type="submit"
                                disabled={busy}
                                className="px-4 py-2 text-xs font-semibold text-white bg-rose-600 hover:bg-rose-700 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                            >
                                {busy ? 'Processing...' : (sendEmail ? 'Reject & Send Constructive Feedback' : 'Reject Without Email')}
                            </button>
                        </div>
                    </form>
                )}
            </div>
        </Modal>
    );
}

