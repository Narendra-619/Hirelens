import React, { useEffect, useState } from 'react';
import {
    adminPurgeApplicationsRange,
    adminStats,
    adminUsers,
    createRecruiter,
    updateAdminUser,
} from '../api';
import {
    Alert,
    Badge,
    Button,
    EmptyState,
    Skeleton,
    StatCard,
    StatCardSkeleton,
    formatDate,
} from '../components/Shared';
import { ConfirmModal } from '../components/Modal';
import { useToast } from '../context/ToastContext';
import { useDocumentTitle } from '../lib/useDocumentTitle';

export default function AdminDashboard() {
    useDocumentTitle('Platform Administration');
    const toast = useToast();
    const [users, setUsers] = useState([]);
    const [userTotal, setUserTotal] = useState(0);
    const [pagination, setPagination] = useState({ page: 1, totalPages: 0 });
    const [stats, setStats] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [success, setSuccess] = useState('');
    const [form, setForm] = useState({ full_name: '', email: '', password: '' });
    const [busy, setBusy] = useState(false);

    // Modal state for toggle user confirmation
    const [userToToggle, setUserToToggle] = useState(null);

    // Date-range application cleanup state
    const formatInputDate = (dateObj) => dateObj.toISOString().slice(0, 10);
    const defaultEnd = new Date();
    const defaultStart = new Date(defaultEnd.getTime() - 30 * 24 * 60 * 60 * 1000);
    const [purgeRange, setPurgeRange] = useState({
        start_date: formatInputDate(defaultStart),
        end_date: formatInputDate(defaultEnd),
    });
    const [purgePreview, setPurgePreview] = useState(null);
    const [purgeBusy, setPurgeBusy] = useState(false);
    const [confirmPurgeOpen, setConfirmPurgeOpen] = useState(false);

    const applyRangePreset = (preset) => {
        const now = new Date();
        let start;
        let end = now;
        if (preset === 'last30') {
            start = new Date(now.getTime() - 30 * 24 * 60 * 60 * 1000);
        } else if (preset === 'last90') {
            start = new Date(now.getTime() - 90 * 24 * 60 * 60 * 1000);
        } else {
            // Older than 90 days
            start = new Date('2020-01-01T00:00:00Z');
            end = new Date(now.getTime() - 90 * 24 * 60 * 60 * 1000);
        }
        setPurgeRange({ start_date: formatInputDate(start), end_date: formatInputDate(end) });
        setPurgePreview(null);
    };

    const handlePreviewPurge = async () => {
        setError('');
        setSuccess('');
        setPurgeBusy(true);
        try {
            const res = await adminPurgeApplicationsRange({ ...purgeRange, dry_run: true });
            setPurgePreview(res);
        } catch (err) {
            setError(err.message);
            toast.error(err.message, 'Preview Failed');
        } finally {
            setPurgeBusy(false);
        }
    };

    const handleConfirmPurgeRange = async () => {
        setError('');
        setSuccess('');
        setPurgeBusy(true);
        try {
            const res = await adminPurgeApplicationsRange({ ...purgeRange, dry_run: false });
            const msg = `Deleted ${res.deleted_count} of ${res.matched_count} applications from ${res.start_date} to ${res.end_date}.`;
            setSuccess(msg);
            toast.success(msg, 'Cleanup Complete');
            setConfirmPurgeOpen(false);
            setPurgePreview(null);
            await load(pagination.page);
        } catch (err) {
            setError(err.message);
            toast.error(err.message, 'Cleanup Failed');
        } finally {
            setPurgeBusy(false);
        }
    };

    const load = async (requestedPage = 1) => {
        setLoading(true);
        setError('');
        try {
            const [usersResult, statsResult] = await Promise.all([
                adminUsers(requestedPage, 25),
                adminStats(),
            ]);
            setUsers(usersResult.items || []);
            setUserTotal(usersResult.total ?? 0);
            setPagination({
                page: usersResult.page ?? requestedPage,
                totalPages: usersResult.total_pages ?? 0,
            });
            setStats(statsResult);
        } catch (err) {
            setError(err.message);
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        load(1);
    }, []);

    const handleCreate = async (event) => {
        event.preventDefault();
        setError('');
        setSuccess('');
        setBusy(true);
        try {
            await createRecruiter(form);
            const msg = `Recruiter account created for ${form.email}.`;
            setSuccess(msg);
            toast.success(msg, 'Account Created');
            setForm({ full_name: '', email: '', password: '' });
            await load(1);
        } catch (err) {
            setError(err.message);
            toast.error(err.message, 'Failed to Create Recruiter');
        } finally {
            setBusy(false);
        }
    };

    const handleConfirmToggleUser = async () => {
        if (!userToToggle) return;
        const user = userToToggle;
        setError('');
        setSuccess('');
        setBusy(true);
        try {
            await updateAdminUser(user.id, { is_active: !user.is_active });
            const msg = `${user.email} is now ${user.is_active ? 'disabled' : 'enabled'}.`;
            setSuccess(msg);
            toast.success(msg, 'User Updated');
            setUserToToggle(null);
            await load(pagination.page);
        } catch (err) {
            setError(err.message);
            toast.error(err.message, 'Update Failed');
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
            {/* Page Hero */}
            <section className="mb-8">
                <span className="inline-block px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-slate-100 text-slate-700 mb-2 border border-slate-200">
                    Administration
                </span>
                <h1 className="text-2xl sm:text-3xl font-extrabold text-slate-900 tracking-tight">
                    People and access
                </h1>
                <p className="text-sm text-slate-500 mt-1">
                    Create recruiter accounts and manage who can sign in to the workspace.
                </p>
            </section>

            {error ? <div className="mb-6"><Alert>{error}</Alert></div> : null}
            {success ? <div className="mb-6"><Alert tone="success">{success}</Alert></div> : null}

            {/* Stat Grid */}
            <section className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
                {loading || !stats ? (
                    <>
                        <StatCardSkeleton />
                        <StatCardSkeleton />
                        <StatCardSkeleton />
                        <StatCardSkeleton />
                    </>
                ) : (
                    <>
                        <StatCard label="Total users" value={userTotal} />
                        <StatCard label="Candidates" value={stats.users?.candidate ?? '\u2014'} />
                        <StatCard label="Recruiters" value={stats.users?.recruiter ?? '\u2014'} />
                        <StatCard label="Applications" value={stats.applications?.total ?? '\u2014'} />
                    </>
                )}
            </section>

            {/* Main Admin Grid */}
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start">
                {/* Create Recruiter Form Card */}
                <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6">
                    <div className="mb-5 pb-3 border-b border-slate-100">
                        <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">
                            Invite-only
                        </span>
                        <h2 className="text-lg font-bold text-slate-900 m-0">
                            Create recruiter
                        </h2>
                    </div>
                    <form onSubmit={handleCreate} className="space-y-4">
                        <div>
                            <label htmlFor="recruiterName" className="block text-xs font-semibold text-slate-700 mb-1.5">
                                Full name
                            </label>
                            <input
                                id="recruiterName"
                                type="text"
                                value={form.full_name}
                                onChange={(event) =>
                                    setForm((curr) => ({ ...curr, full_name: event.target.value }))
                                }
                                placeholder="Aarav Mehta"
                                required
                                className="w-full px-3 py-2 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition"
                            />
                        </div>
                        <div>
                            <label htmlFor="recruiterEmail" className="block text-xs font-semibold text-slate-700 mb-1.5">
                                Email
                            </label>
                            <input
                                id="recruiterEmail"
                                type="email"
                                value={form.email}
                                onChange={(event) =>
                                    setForm((curr) => ({ ...curr, email: event.target.value }))
                                }
                                placeholder="recruiter@hirelens.internal"
                                required
                                className="w-full px-3 py-2 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition"
                            />
                        </div>
                        <div>
                            <label htmlFor="recruiterPassword" className="block text-xs font-semibold text-slate-700 mb-1.5">
                                Temporary password
                            </label>
                            <input
                                id="recruiterPassword"
                                type="password"
                                value={form.password}
                                onChange={(event) =>
                                    setForm((curr) => ({ ...curr, password: event.target.value }))
                                }
                                minLength={8}
                                placeholder="Minimum 8 characters"
                                required
                                className="w-full px-3 py-2 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition"
                            />
                        </div>
                        <button
                            type="submit"
                            disabled={busy}
                            className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white font-semibold text-sm rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            {busy ? 'Creating...' : 'Create recruiter account'}
                        </button>
                    </form>
                </div>

                {/* Directory Table Card */}
                <div className="bg-white rounded-xl border border-slate-200 shadow-sm p-6 lg:col-span-2 overflow-hidden">
                    <div className="mb-5 pb-3 border-b border-slate-100 flex items-center justify-between">
                        <div>
                            <span className="text-xs font-bold text-slate-500 uppercase tracking-wider block mb-1">
                                Directory
                            </span>
                            <h2 className="text-lg font-bold text-slate-900 m-0">
                                All users
                            </h2>
                        </div>
                        <span className="text-xs px-2.5 py-1 rounded-full bg-slate-100 text-slate-600 font-semibold border border-slate-200/60">
                            {userTotal} accounts
                        </span>
                    </div>

                    {loading ? (
                        <div className="overflow-x-auto">
                            <table className="w-full text-left text-sm border-collapse">
                                <thead>
                                    <tr className="border-b border-slate-200 bg-slate-50/70 text-[11px] font-bold text-slate-500 uppercase tracking-wider">
                                        <th className="py-2.5 px-3">User</th>
                                        <th className="py-2.5 px-3">Role</th>
                                        <th className="py-2.5 px-3">Status</th>
                                        <th className="py-2.5 px-3">Joined</th>
                                        <th className="py-2.5 px-3 text-right">Action</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {Array.from({ length: 4 }).map((_, i) => (
                                        <tr key={i} className="border-b border-slate-100">
                                            <td className="py-3 px-3">
                                                <Skeleton width="130px" height="16px" />
                                                <Skeleton width="180px" height="12px" className="mt-1" />
                                            </td>
                                            <td className="py-3 px-3"><Skeleton width="80px" height="20px" radius="999px" /></td>
                                            <td className="py-3 px-3"><Skeleton width="60px" height="20px" radius="999px" /></td>
                                            <td className="py-3 px-3"><Skeleton width="80px" height="14px" /></td>
                                            <td className="py-3 px-3 text-right"><Skeleton width="70px" height="30px" radius="8px" /></td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    ) : users.length ? (
                        <div className="overflow-x-auto">
                            <table className="w-full text-left text-sm border-collapse">
                                <thead>
                                    <tr className="border-b border-slate-200 bg-slate-50/70 text-[11px] font-bold text-slate-500 uppercase tracking-wider">
                                        <th className="py-2.5 px-3">User</th>
                                        <th className="py-2.5 px-3">Role</th>
                                        <th className="py-2.5 px-3">Status</th>
                                        <th className="py-2.5 px-3">Joined</th>
                                        <th className="py-2.5 px-3 text-right">Action</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {users.map((user) => (
                                        <tr key={user.id} className="border-b border-slate-100 hover:bg-slate-50/60 transition">
                                            <td className="py-3 px-3">
                                                <strong className="block text-slate-900 font-semibold">{user.full_name || 'Unnamed'}</strong>
                                                <small className="block text-slate-500 text-xs">
                                                    <a href={`mailto:${user.email}`} className="text-indigo-600 hover:underline">
                                                        {user.email}
                                                    </a>
                                                </small>
                                            </td>
                                            <td className="py-3 px-3"><Badge status={user.role} /></td>
                                            <td className="py-3 px-3">
                                                <span
                                                    className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold border ${
                                                        user.is_active
                                                            ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                                            : 'bg-rose-50 text-rose-700 border-rose-200'
                                                    }`}
                                                >
                                                    {user.is_active ? 'Active' : 'Disabled'}
                                                </span>
                                            </td>
                                            <td className="py-3 px-3 text-slate-500 text-xs">{formatDate(user.created_at)}</td>
                                            <td className="py-3 px-3 text-right">
                                                {user.role !== 'admin' ? (
                                                    <button
                                                        type="button"
                                                        onClick={() => setUserToToggle(user)}
                                                        disabled={busy}
                                                        className={`px-3 py-1 text-xs font-semibold rounded-lg border transition shadow-2xs cursor-pointer ${
                                                            user.is_active
                                                                ? 'bg-white hover:bg-rose-50 text-rose-700 border-slate-200 hover:border-rose-200'
                                                                : 'bg-white hover:bg-emerald-50 text-emerald-700 border-slate-200 hover:border-emerald-200'
                                                        }`}
                                                    >
                                                        {user.is_active ? 'Disable' : 'Enable'}
                                                    </button>
                                                ) : null}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    ) : (
                        <EmptyState title="No users found" />
                    )}

                    {pagination.totalPages > 1 ? (
                        <nav
                            className="mt-4 flex items-center justify-between gap-3 border-t border-slate-100 pt-3"
                            aria-label="User pagination"
                        >
                            <span className="text-xs tabular-nums text-slate-500">
                                Page {pagination.page} of {pagination.totalPages}
                            </span>
                            <div className="flex items-center gap-2">
                                <Button
                                    variant="outline"
                                    onClick={() => load(Math.max(1, pagination.page - 1))}
                                    disabled={loading || pagination.page <= 1}
                                >
                                    Previous
                                </Button>
                                <Button
                                    variant="outline"
                                    onClick={() => load(Math.min(pagination.totalPages, pagination.page + 1))}
                                    disabled={loading || pagination.page >= pagination.totalPages}
                                >
                                    Next
                                </Button>
                            </div>
                        </nav>
                    ) : null}
                </div>
            </div>

            {/* Data Retention & Custom Date-Range Cleanup */}
            <section className="mt-8 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <div>
                        <h2 className="text-lg font-bold text-slate-900">Data retention &amp; cleanup</h2>
                        <p className="text-xs text-slate-500 mt-0.5">
                            Preview and delete applications (plus attached media) submitted within a custom date range.
                        </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                        <Button variant="outline" onClick={() => applyRangePreset('last30')} disabled={purgeBusy}>
                            Last 30 days
                        </Button>
                        <Button variant="outline" onClick={() => applyRangePreset('last90')} disabled={purgeBusy}>
                            Last 90 days
                        </Button>
                        <Button variant="outline" onClick={() => applyRangePreset('older90')} disabled={purgeBusy}>
                            Older than 90 days
                        </Button>
                    </div>
                </div>

                <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-3 sm:items-end">
                    <div>
                        <label className="block text-xs font-semibold text-slate-700 mb-1" htmlFor="purge-start">
                            From date
                        </label>
                        <input
                            id="purge-start"
                            type="date"
                            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
                            value={purgeRange.start_date}
                            onChange={(e) => {
                                setPurgeRange((prev) => ({ ...prev, start_date: e.target.value }));
                                setPurgePreview(null);
                            }}
                        />
                    </div>
                    <div>
                        <label className="block text-xs font-semibold text-slate-700 mb-1" htmlFor="purge-end">
                            To date
                        </label>
                        <input
                            id="purge-end"
                            type="date"
                            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
                            value={purgeRange.end_date}
                            onChange={(e) => {
                                setPurgeRange((prev) => ({ ...prev, end_date: e.target.value }));
                                setPurgePreview(null);
                            }}
                        />
                    </div>
                    <div className="flex gap-2">
                        <Button variant="outline" onClick={handlePreviewPurge} disabled={purgeBusy}>
                            {purgeBusy ? 'Checking…' : 'Preview count'}
                        </Button>
                        <Button
                            variant="danger"
                            onClick={() => setConfirmPurgeOpen(true)}
                            disabled={purgeBusy || !purgePreview || purgePreview.matched_count === 0}
                        >
                            Delete records
                        </Button>
                    </div>
                </div>

                {purgePreview ? (
                    <p className="mt-3 text-xs text-slate-600">
                        Found <strong>{purgePreview.matched_count}</strong> application(s) between{' '}
                        <strong>{purgePreview.start_date}</strong> and <strong>{purgePreview.end_date}</strong>.
                    </p>
                ) : null}
            </section>

            {/* Animated Confirm Modal replacing window.confirm */}
            <ConfirmModal
                isOpen={!!userToToggle}
                onClose={() => setUserToToggle(null)}
                onConfirm={handleConfirmToggleUser}
                title={userToToggle?.is_active ? 'Disable User?' : 'Enable User?'}
                message={`Are you sure you want to ${userToToggle?.is_active ? 'disable' : 'enable'} login access for ${userToToggle?.email}?`}
                confirmText={userToToggle?.is_active ? 'Disable User' : 'Enable User'}
                tone={userToToggle?.is_active ? 'danger' : 'primary'}
                busy={busy}
            />

            <ConfirmModal
                isOpen={confirmPurgeOpen}
                onClose={() => setConfirmPurgeOpen(false)}
                onConfirm={handleConfirmPurgeRange}
                title="Delete Applications in Range?"
                message={`This permanently deletes ${purgePreview?.matched_count ?? 0} application(s) created between ${purgeRange.start_date} and ${purgeRange.end_date}, along with their rounds and associated media.`}
                confirmText="Delete Permanently"
                tone="danger"
                busy={purgeBusy}
            />
        </div>
    );
}
