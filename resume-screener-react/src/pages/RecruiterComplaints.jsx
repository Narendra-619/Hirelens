import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { recruiterComplaints } from '../api';
import { Alert, Badge, Button, EmptyState, formatDateTime } from '../components/Shared';
import { useDocumentTitle } from '../lib/useDocumentTitle';

const ISSUE_LABELS = {
    technical_issue: 'Technical issue',
    proctoring_concern: 'Proctoring concern',
    round_result: 'Round result',
    other: 'Other',
};

const typeLabel = (value) =>
    ISSUE_LABELS[value] || String(value || 'Issue').replace(/_/g, ' ');

export default function RecruiterComplaints() {
    useDocumentTitle('Candidate Complaints');
    const [complaints, setComplaints] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');

    const load = useCallback(async () => {
        setLoading(true);
        setError('');
        try {
            const result = await recruiterComplaints();
            setComplaints(result.items || []);
        } catch (err) {
            setError(err.message || 'Failed to load complaints.');
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    return (
        <div className="mx-auto w-full max-w-4xl px-4 py-8 sm:px-6 lg:px-8">
            <header className="mb-6 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
                <div>
                    <span className="eyebrow">Recruiter workspace</span>
                    <h1 className="m-0 text-2xl font-semibold tracking-tight text-slate-900 sm:text-[1.75rem]">
                        Candidate complaints
                    </h1>
                    <p className="m-0 mt-1.5 text-sm text-slate-500">
                        Messages and issue reports candidates have sent to the hiring team.
                    </p>
                </div>
                <Button variant="outline" onClick={load} disabled={loading}>
                    Refresh
                </Button>
            </header>

            {error ? (
                <div className="mb-4">
                    <Alert tone="error">{error}</Alert>
                </div>
            ) : null}

            {loading ? (
                <div className="space-y-3">
                    {[0, 1, 2].map((row) => (
                        <div
                            key={row}
                            className="h-32 animate-pulse rounded-[10px] border border-slate-200 bg-white"
                        />
                    ))}
                </div>
            ) : complaints.length ? (
                <div className="space-y-3">
                    {complaints.map((item) => (
                        <article
                            key={item.id}
                            className="rounded-[10px] border border-slate-200 bg-white p-4 sm:p-5"
                        >
                            <div className="flex flex-wrap items-start justify-between gap-2">
                                <div className="min-w-0">
                                    <h2 className="m-0 truncate text-sm font-semibold text-slate-900">
                                        {item.candidate_name || 'Candidate'}
                                    </h2>
                                    <p className="m-0 mt-0.5 break-words text-xs text-slate-500">
                                        {item.role_title || 'Unknown role'}
                                        {item.candidate_email ? ` · ${item.candidate_email}` : ''}
                                    </p>
                                </div>
                                <span className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                                    {item.round_number ? `Round ${item.round_number}` : 'General complaint'}
                                </span>
                            </div>

                            <p className="mb-0 mt-3 whitespace-pre-wrap break-words text-sm leading-relaxed text-slate-700">
                                {item.description || 'No message provided.'}
                            </p>

                            <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3 text-xs text-slate-500">
                                <span className="inline-flex items-center gap-1.5">
                                    {typeLabel(item.issue_type)}
                                </span>
                                <span aria-hidden="true">·</span>
                                <span>{formatDateTime(item.reported_at || item.created_at)}</span>
                                {item.decision_status ? (
                                    <>
                                        <span aria-hidden="true">·</span>
                                        <Badge status={item.decision_status} />
                                    </>
                                ) : null}
                                <Link
                                    className="ml-auto rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50"
                                    to={`/recruiter/applications/${item.application_id}`}
                                >
                                    Open application
                                </Link>
                            </div>
                        </article>
                    ))}
                </div>
            ) : (
                <EmptyState title="No complaints yet">
                    When a candidate reports a problem from their dashboard, it will appear here.
                </EmptyState>
            )}
        </div>
    );
}
