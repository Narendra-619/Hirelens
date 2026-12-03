import React, { useEffect, useState } from 'react';
import { reportApplicationIssue } from '../api';
import { useToast } from '../context/ToastContext';
import { Modal } from './Modal';

const ISSUE_TYPES = [
    { value: 'technical_issue', label: 'Technical issue' },
    { value: 'proctoring_concern', label: 'Proctoring concern' },
    { value: 'round_result', label: 'Round result' },
    { value: 'other', label: 'Something else' },
];

export default function ReportIssueModal({ isOpen, onClose, application }) {
    const toast = useToast();
    const [issueType, setIssueType] = useState('technical_issue');
    const [description, setDescription] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        if (isOpen) {
            setIssueType('technical_issue');
            setDescription('');
            setError('');
            setBusy(false);
        }
    }, [isOpen]);

    const handleSubmit = async (event) => {
        event.preventDefault();
        const message = description.trim();
        if (message.length < 5) {
            setError('Please write at least a few words about what happened.');
            return;
        }
        setBusy(true);
        setError('');
        try {
            await reportApplicationIssue(application.id, {
                round_number: 0,
                issue_type: issueType,
                description: message,
            });
            toast.success(
                'Your message was sent to the hiring team. They will review it shortly.',
                'Report submitted'
            );
            onClose?.();
        } catch (err) {
            setError(err.message || 'Could not send your message. Please try again.');
        } finally {
            setBusy(false);
        }
    };

    return (
        <Modal isOpen={isOpen} onClose={onClose} title="Report an issue" maxWidth={520}>
            <form onSubmit={handleSubmit} className="space-y-4">
                <p className="m-0 text-xs leading-relaxed text-slate-500">
                    Tell the hiring team about a problem with {application?.role_title || 'this application'}. Your
                    message goes directly to the recruiter.
                </p>

                <div>
                    <label htmlFor="issue-type" className="mb-1.5 block text-xs font-semibold text-slate-700">
                        What is this about?
                    </label>
                    <select
                        id="issue-type"
                        className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-800 focus:border-slate-400 focus:outline-none focus:ring-2 focus:ring-slate-900/10"
                        value={issueType}
                        onChange={(event) => setIssueType(event.target.value)}
                        disabled={busy}
                    >
                        {ISSUE_TYPES.map((type) => (
                            <option key={type.value} value={type.value}>
                                {type.label}
                            </option>
                        ))}
                    </select>
                </div>

                <div>
                    <label htmlFor="issue-description" className="mb-1.5 block text-xs font-semibold text-slate-700">
                        Your message
                    </label>
                    <textarea
                        id="issue-description"
                        className="w-full resize-none rounded-lg border border-slate-300 px-3 py-2.5 text-sm text-slate-800 placeholder-slate-400 focus:border-slate-400 focus:outline-none focus:ring-2 focus:ring-slate-900/10"
                        rows={5}
                        maxLength={2000}
                        placeholder="Explain what happened and what you expected."
                        value={description}
                        onChange={(event) => setDescription(event.target.value)}
                        disabled={busy}
                    />
                    <span className="mt-1 block text-right text-[11px] tabular-nums text-slate-400">
                        {description.length}/2000
                    </span>
                </div>

                {error ? (
                    <p className="m-0 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                        {error}
                    </p>
                ) : null}

                <div className="flex justify-end gap-2.5 border-t border-slate-200 pt-4">
                    <button
                        type="button"
                        className="cursor-pointer rounded-lg border border-slate-300 bg-white px-4 py-2 text-xs font-semibold text-slate-700 transition-colors hover:bg-slate-50 active:scale-[0.98]"
                        onClick={onClose}
                        disabled={busy}
                    >
                        Cancel
                    </button>
                    <button
                        type="submit"
                        className="cursor-pointer rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-slate-800 active:scale-[0.98] disabled:opacity-50"
                        disabled={busy || description.trim().length < 5}
                    >
                        {busy ? 'Sending...' : 'Send to recruiter'}
                    </button>
                </div>
            </form>
        </Modal>
    );
}
