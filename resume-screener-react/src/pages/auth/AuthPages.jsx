import React, { useEffect, useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { sendAuthOtp, verifyAuthOtp } from '../../api';
import { Alert, Spinner } from '../../components/Shared';
import BrandMark from '../../components/BrandMark';
import { useAuth } from '../../context/AuthContext';
import { describeAuthError } from '../../lib/authErrors';
import { roleHome } from '../../lib/roles';
import { supabase } from '../../lib/supabase';
import { useDocumentTitle } from '../../lib/useDocumentTitle';

/* -------------------------------------------------------------------------- */
/* Pure SVG Icons (No lucide-react dependencies)                              */
/* -------------------------------------------------------------------------- */

const EyeIcon = ({ size = 16 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z" />
        <circle cx="12" cy="12" r="3" />
    </svg>
);

const EyeOffIcon = ({ size = 16 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M9.88 9.88a3 3 0 1 0 4.24 4.24" />
        <path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68" />
        <path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61" />
        <line x1="2" y1="2" x2="22" y2="22" />
    </svg>
);

const CheckIcon = ({ size = 14 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
        <polyline points="20 6 9 17 4 12" />
    </svg>
);

const TimerIcon = ({ size = 15 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <circle cx="12" cy="12" r="10" />
        <polyline points="12 6 12 12 16 14" />
    </svg>
);

const MailIcon = ({ size = 18 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2" y="4" width="20" height="16" rx="2" />
        <path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7" />
    </svg>
);

const RefreshIcon = ({ size = 15 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67" />
    </svg>
);

const HelpIcon = ({ size = 14 }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <circle cx="12" cy="12" r="10" />
        <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
        <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
);

const ChevronDownIcon = ({ size = 12, className = '' }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" className={className}>
        <polyline points="6 9 12 15 18 9" />
    </svg>
);

/* -------------------------------------------------------------------------- */
/* Auth Layout                                                                */
/* -------------------------------------------------------------------------- */

const HIRING_ROUNDS = [
    {
        num: '01',
        title: 'Resume Screening',
        detail: 'Evidence-verified skill & experience scoring',
    },
    {
        num: '02',
        title: 'Technical Assessment',
        detail: 'Timed MCQs & 5-language Docker code sandbox',
    },
    {
        num: '03',
        title: 'Voice HR Interview',
        detail: 'Spoken answers, rubric scoring & proctoring',
    },
];

const AuthLayout = ({ children }) => (
    <div className="min-h-screen grid lg:grid-cols-[1.08fr_0.92fr] bg-slate-50 font-sans">
        {/* Left Branding Showcase */}
        <section className="auth-story hidden lg:flex lg:min-h-screen">
            <Link to="/" className="flex items-center gap-2 font-semibold text-white tracking-tight w-fit" title="HireLens Home">
                <BrandMark size={28} className="text-white" />
                <span className="text-lg font-semibold">HireLens</span>
            </Link>

            <div className="max-w-lg my-auto py-4">
                <span className="eyebrow text-indigo-400 mb-2.5">End-to-end hiring pipeline</span>
                <h1>
                    See the fit before<br />the first interview.
                </h1>
                <p className="mt-4 text-[0.95rem] leading-relaxed">
                    Verified resume screening, sandboxed coding tests, and proctored voice HR interviews in one hiring record.
                </p>

                {/* 3-Round Pipeline Summary */}
                <ol className="mt-6 space-y-2.5">
                    {HIRING_ROUNDS.map((round) => (
                        <li
                            key={round.num}
                            className="flex items-start gap-3 rounded-lg border border-white/[0.08] bg-white/[0.03] px-3.5 py-2.5"
                        >
                            <span className="mt-0.5 font-mono text-[11px] font-semibold text-emerald-400 tabular-nums shrink-0">
                                {round.num}
                            </span>
                            <div className="min-w-0">
                                <div className="text-[13px] font-semibold text-white leading-tight">{round.title}</div>
                                <div className="text-[11px] text-slate-400 leading-snug mt-0.5">{round.detail}</div>
                            </div>
                        </li>
                    ))}
                </ol>

                {/* Compact Sample Record Across All 3 Rounds */}
                <div className="mt-5 rounded-[10px] border border-white/10 bg-white/[0.04] p-3.5">
                    <div className="flex items-center justify-between gap-3">
                        <div className="flex items-center gap-2.5 min-w-0">
                            <span className="w-8 h-8 rounded-full bg-white/10 text-white flex items-center justify-center text-[11px] font-semibold shrink-0">
                                AM
                            </span>
                            <div className="min-w-0">
                                <div className="text-[13px] font-semibold text-white truncate leading-tight">Aarav Mehta</div>
                                <div className="text-[11px] text-slate-400 truncate">AI/ML Engineer &middot; 6 yrs exp</div>
                            </div>
                        </div>
                        <span className="inline-flex items-center gap-1.5 rounded-md border border-emerald-400/25 bg-emerald-400/10 px-2 py-0.5 text-[11px] font-medium text-emerald-300 shrink-0">
                            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
                            Strong match
                        </span>
                    </div>

                    <div className="mt-3 grid grid-cols-3 gap-2 border-t border-white/10 pt-3 text-[11px]">
                        <div>
                            <div className="text-slate-400">R1 ATS</div>
                            <div className="font-semibold text-white tabular-nums mt-0.5">90.4/100</div>
                        </div>
                        <div>
                            <div className="text-slate-400">R2 Coding</div>
                            <div className="font-semibold text-white tabular-nums mt-0.5">2/2 passed</div>
                        </div>
                        <div>
                            <div className="text-slate-400">R3 HR Voice</div>
                            <div className="font-semibold text-emerald-300 mt-0.5">Advance &middot; SAFE</div>
                        </div>
                    </div>
                </div>
            </div>

            <div className="flex justify-between items-center text-xs text-slate-500 pt-4 border-t border-white/10">
                <span>&copy; {new Date().getFullYear()} HireLens Technologies Inc.</span>
                <div className="flex gap-4">
                    <Link to="/terms" className="hover:text-slate-300 transition-colors">Terms</Link>
                    <Link to="/privacy" className="hover:text-slate-300 transition-colors">Privacy</Link>
                    <a href="mailto:support@hirelens.com" className="hover:text-slate-300 transition-colors">Support</a>
                </div>
            </div>
        </section>

        {/* Right Form Panel */}
        <section className="auth-panel min-h-screen flex-col gap-5">
            <Link to="/" className="flex lg:hidden items-center gap-2 font-semibold text-slate-900 tracking-tight" title="HireLens Home">
                <BrandMark size={26} className="text-slate-900" />
                <span className="text-base font-semibold">HireLens</span>
            </Link>
            <div className="auth-card w-full bg-white rounded-[10px] border border-slate-200 p-8">
                {children}
            </div>
            <div className="flex items-center gap-4 text-[11px] text-slate-500">
                <Link to="/privacy" className="hover:text-slate-700 transition-colors">Privacy Policy</Link>
                <span>&middot;</span>
                <Link to="/terms" className="hover:text-slate-700 transition-colors">Terms of Service</Link>
            </div>
        </section>
    </div>
);

const readHashError = () => {
    const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ''));
    const searchParams = new URLSearchParams(window.location.search);
    return (
        hashParams.get('error_description') ||
        hashParams.get('error') ||
        searchParams.get('error_description') ||
        searchParams.get('error') ||
        ''
    );
};

const extractRateLimitSeconds = (message) => {
    if (!message || typeof message !== 'string') return null;
    const match = message.match(/(\d+)\s*seconds?/i);
    if (match) return parseInt(match[1], 10);
    if (/rate\s*limit/i.test(message) || /security purposes/i.test(message)) {
        return 60;
    }
    return null;
};

/* -------------------------------------------------------------------------- */
/* Sign In Page                                                               */
/* -------------------------------------------------------------------------- */

export function LoginPage() {
    useDocumentTitle('Sign In');
    const { signIn, session, role, initializing } = useAuth();
    const navigate = useNavigate();
    const [searchParams] = useSearchParams();
    const resetSuccess = searchParams.get('reset') === '1';
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [showPassword, setShowPassword] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [resending, setResending] = useState(false);
    const [submitting, setSubmitting] = useState(false);
    const [resendCooldown, setResendCooldown] = useState(0);
    const needsConfirmation = /email not confirmed/i.test(error);

    // Countdown timer for resend cooldown
    useEffect(() => {
        if (resendCooldown <= 0) return;
        const timer = setInterval(() => {
            setResendCooldown((prev) => (prev <= 1 ? 0 : prev - 1));
        }, 1000);
        return () => clearInterval(timer);
    }, [resendCooldown]);

    if (!initializing && session && role) {
        return <Navigate to={roleHome(role)} replace />;
    }

    const handleSubmit = async (event) => {
        event.preventDefault();
        setError('');
        setNotice('');
        setSubmitting(true);
        try {
            const profile = await signIn(email.trim(), password);
            navigate(roleHome(profile?.role), { replace: true });
        } catch (err) {
            setError(describeAuthError(err, 'Could not sign in.'));
        } finally {
            setSubmitting(false);
        }
    };

    const handleResend = async () => {
        if (resendCooldown > 0 || resending) return;
        setError('');
        setNotice('');
        if (!email.trim()) {
            setError('Enter your email address first.');
            return;
        }
        setResending(true);
        try {
            await sendAuthOtp(email.trim());
            setNotice('Verification code sent! Check your inbox.');
            setResendCooldown(60);
        } catch (err) {
            const seconds = extractRateLimitSeconds(err.message);
            if (seconds) {
                setResendCooldown(seconds);
                setNotice(`Please wait ${seconds}s before requesting another verification code.`);
            } else {
                setError(describeAuthError(err, 'Could not resend the verification code.'));
            }
        } finally {
            setResending(false);
        }
    };

    return (
        <AuthLayout>
            <div className="mb-6">
                <span className="text-xs font-medium text-slate-500 block mb-1">
                    Welcome back
                </span>
                <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Sign in</h2>
                <p className="text-xs text-slate-500 mt-1">For candidates and hiring teams &mdash; use your registered email.</p>
            </div>
            {resetSuccess ? (
                <div className="mb-4">
                    <Alert tone="success">
                        Your password was updated. Sign in with your new password.
                    </Alert>
                </div>
            ) : null}
            {notice ? <div className="mb-4"><Alert tone="success">{notice}</Alert></div> : null}
            {error ? <div className="mb-4"><Alert>{error}</Alert></div> : null}
            <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                    <label htmlFor="email" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Email address
                    </label>
                    <input
                        id="email"
                        type="email"
                        autoComplete="email"
                        value={email}
                        onChange={(event) => setEmail(event.target.value)}
                        required
                        className="w-full px-3.5 py-2.5 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                        placeholder="you@example.com"
                    />
                </div>
                <div>
                    <label htmlFor="password" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Password
                    </label>
                    <div className="relative">
                        <input
                            id="password"
                            type={showPassword ? 'text' : 'password'}
                            autoComplete="current-password"
                            value={password}
                            onChange={(event) => setPassword(event.target.value)}
                            required
                            className="w-full px-3.5 py-2.5 pr-10 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                            placeholder="Enter password"
                        />
                        <button
                            type="button"
                            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 transition-colors cursor-pointer"
                            onClick={() => setShowPassword((prev) => !prev)}
                            aria-label={showPassword ? 'Hide password' : 'Show password'}
                            title={showPassword ? 'Hide password' : 'Show password'}
                        >
                            {showPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                        </button>
                    </div>
                </div>
                <div className="flex justify-end text-xs">
                    <Link to="/forgot-password" className="text-indigo-600 hover:underline font-medium">
                        Forgot password?
                    </Link>
                </div>
                <button
                    type="submit"
                    className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                    disabled={submitting}
                >
                    {submitting ? 'Signing in...' : 'Sign in \u2192'}
                </button>
                {needsConfirmation ? (
                    <div className="mt-2">
                        <button
                            type="button"
                            className="w-full py-2 px-3 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                            onClick={handleResend}
                            disabled={resending || resendCooldown > 0}
                        >
                            {resending
                                ? 'Sending code...'
                                : resendCooldown > 0
                                ? `Resend code (${resendCooldown}s)`
                                : 'Resend verification code'}
                        </button>
                    </div>
                ) : null}
            </form>
            <p className="text-xs text-slate-500 text-center mt-6">
                New candidate?{' '}
                <Link to="/signup" className="text-indigo-600 hover:underline font-semibold">
                    Create an account
                </Link>
            </p>
        </AuthLayout>
    );
}

/* -------------------------------------------------------------------------- */
/* Sign Up Page with OTP Verification                                         */
/* -------------------------------------------------------------------------- */

export function SignupPage() {
    useDocumentTitle('Create Candidate Account');
    const { signUp, signIn, session, role, initializing } = useAuth();
    const navigate = useNavigate();

    // Form inputs
    const [fullName, setFullName] = useState('');
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [confirm, setConfirm] = useState('');
    const [showPassword, setShowPassword] = useState(false);
    const [showConfirm, setShowConfirm] = useState(false);

    // Flow state: 'form' | 'otp'
    const [step, setStep] = useState('form');
    const [otp, setOtp] = useState('');
    const [showHelp, setShowHelp] = useState(false);

    // Feedback & loading states
    const [error, setError] = useState('');
    const [verifyError, setVerifyError] = useState('');
    const [resendNotice, setResendNotice] = useState('');
    const [resendError, setResendError] = useState('');
    const [submitting, setSubmitting] = useState(false);
    const [verifying, setVerifying] = useState(false);
    const [resending, setResending] = useState(false);
    const [resendCooldown, setResendCooldown] = useState(0);

    // Active countdown timer on the resend button
    useEffect(() => {
        if (resendCooldown <= 0) return;
        const timer = setInterval(() => {
            setResendCooldown((prev) => (prev <= 1 ? 0 : prev - 1));
        }, 1000);
        return () => clearInterval(timer);
    }, [resendCooldown]);

    if (!initializing && session && role) {
        return <Navigate to={roleHome(role)} replace />;
    }

    const handleSubmit = async (event) => {
        event.preventDefault();
        setError('');
        setVerifyError('');
        setResendNotice('');
        setResendError('');

        if (password.length < 8) {
            setError('Use at least 8 characters for your password.');
            return;
        }
        if (password !== confirm) {
            setError('The passwords do not match.');
            return;
        }

        setSubmitting(true);
        const cleanEmail = email.trim();
        const cleanName = fullName.trim();

        try {
            // Dispatch 6-digit OTP code directly to candidate's email via backend
            await sendAuthOtp(cleanEmail, cleanName);

            // Transition immediately to the OTP verification step
            setStep('otp');
            setResendNotice(`Verification code sent to ${cleanEmail}. Check your inbox.`);
            setResendCooldown(60);
        } catch (err) {
            const seconds = extractRateLimitSeconds(err.message);
            if (seconds) {
                setResendCooldown(seconds);
                setError(`Too many attempts. Please wait ${seconds} seconds before trying again.`);
            } else {
                setError(
                    describeAuthError(
                        err,
                        'Could not send verification code. Please make sure the backend is running.'
                    )
                );
            }
        } finally {
            setSubmitting(false);
        }
    };

    const handleVerifyOtp = async (event) => {
        if (event) event.preventDefault();
        setVerifyError('');
        setResendError('');
        setResendNotice('');

        const cleanOtp = otp.trim().replace(/\D/g, '');
        if (cleanOtp.length !== 6) {
            setVerifyError('Please enter the complete 6-digit verification code.');
            return;
        }

        setVerifying(true);
        const cleanEmail = email.trim();

        try {
            // 1. Verify OTP with backend (marks candidate email as confirmed)
            await verifyAuthOtp(cleanEmail, cleanOtp, password, fullName.trim());

            // 2. Sign in to Supabase to establish an active candidate session
            const nextProfile = await signIn(cleanEmail, password);
            const nextRole = nextProfile?.role || 'candidate';
            navigate(roleHome(nextRole), { replace: true });
        } catch (err) {
            setVerifyError(describeAuthError(err, 'Invalid or expired verification code.'));
        } finally {
            setVerifying(false);
        }
    };

    const handleResendOtp = async () => {
        if (resendCooldown > 0 || resending) return;
        setResendNotice('');
        setResendError('');
        setVerifyError('');
        setResending(true);

        const cleanEmail = email.trim();
        const cleanName = fullName.trim();

        try {
            await sendAuthOtp(cleanEmail, cleanName);
            setResendNotice('New verification code sent! Check your inbox.');
            setResendCooldown(60);
        } catch (err) {
            const seconds = extractRateLimitSeconds(err.message);
            if (seconds) {
                setResendCooldown(seconds);
                setResendNotice(`Please wait ${seconds}s before requesting another verification code.`);
            } else {
                setResendError(describeAuthError(err, 'Could not resend the verification code.'));
            }
        } finally {
            setResending(false);
        }
    };

    // --------------------------------------------------------------------------
    // OTP Verification View (Compact, streamlined Apple Executive Slate)
    // --------------------------------------------------------------------------
    if (step === 'otp') {
        return (
            <AuthLayout>
                <div>
                    <div className="text-center mb-4">
                        <div className="w-10 h-10 rounded-[10px] bg-indigo-50 border border-indigo-200 flex items-center justify-center text-indigo-700 mx-auto mb-2">
                            <MailIcon size={18} />
                        </div>
                        <span className="text-xs font-medium text-indigo-700 block mb-1">
                            Email verification
                        </span>
                        <h2 className="text-xl font-bold text-slate-900 m-0 tracking-tight">
                            Enter verification code
                        </h2>
                        <p className="text-xs text-slate-500 mt-1">
                            Enter the 6-digit code sent to your email to activate your account.
                        </p>
                    </div>

                    <div className="p-2.5 px-3.5 bg-slate-50 border border-slate-200 rounded-lg flex items-center justify-between text-xs mb-3">
                        <div className="flex items-center gap-2 truncate">
                            <span className="text-slate-400 flex">
                                <MailIcon size={14} />
                            </span>
                            <span className="text-slate-700 font-medium truncate" title={email}>
                                {email}
                            </span>
                        </div>
                        <button
                            type="button"
                            className="text-indigo-600 font-semibold hover:underline shrink-0 ml-2 cursor-pointer"
                            onClick={() => {
                                setStep('form');
                                setOtp('');
                                setVerifyError('');
                                setResendError('');
                                setResendNotice('');
                            }}
                            title="Edit email address"
                        >
                            Change
                        </button>
                    </div>

                    {resendNotice ? (
                        <div className="mb-3">
                            <Alert tone="success">{resendNotice}</Alert>
                        </div>
                    ) : null}

                    {verifyError ? (
                        <div className="mb-3">
                            <Alert tone="error">{verifyError}</Alert>
                        </div>
                    ) : null}

                    {resendError ? (
                        <div className="mb-3">
                            <Alert tone="error">{resendError}</Alert>
                        </div>
                    ) : null}

                    <form onSubmit={handleVerifyOtp} className="space-y-3">
                        <div>
                            <input
                                id="otpCode"
                                type="text"
                                inputMode="numeric"
                                autoComplete="one-time-code"
                                pattern="[0-9]*"
                                maxLength={6}
                                className="w-full py-3 px-4 text-center tracking-[0.5em] font-mono text-2xl font-semibold bg-slate-50 border border-slate-200 rounded-lg focus:bg-white focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                                placeholder="· · · · · ·"
                                value={otp}
                                onChange={(e) => {
                                    const val = e.target.value.replace(/\D/g, '').slice(0, 6);
                                    setOtp(val);
                                }}
                                autoFocus
                                required
                            />
                        </div>

                        <button
                            type="submit"
                            className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] cursor-pointer flex items-center justify-center gap-2"
                            disabled={verifying || otp.length < 6}
                        >
                            {verifying ? (
                                <>
                                    <span className="w-4 h-4 rounded-full border-2 border-white/20 border-t-white animate-spin" />
                                    <span>Verifying code...</span>
                                </>
                            ) : (
                                'Verify & Continue \u2192'
                            )}
                        </button>

                        <button
                            type="button"
                            className="w-full py-2 px-3 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-200 disabled:opacity-50 rounded-lg transition-colors active:scale-[0.98] cursor-pointer flex items-center justify-center gap-1.5"
                            onClick={handleResendOtp}
                            disabled={resending || resendCooldown > 0}
                        >
                            {resending ? (
                                <>
                                    <span className="w-3.5 h-3.5 rounded-full border-2 border-slate-400 border-t-slate-700 animate-spin" />
                                    <span>Sending code...</span>
                                </>
                            ) : resendCooldown > 0 ? (
                                <>
                                    <TimerIcon size={14} />
                                    <span>Resend code ({resendCooldown}s)</span>
                                </>
                            ) : (
                                <>
                                    <RefreshIcon size={14} />
                                    <span>Resend verification code</span>
                                </>
                            )}
                        </button>
                    </form>

                    <div className="mt-4 pt-3 border-t border-slate-100">
                        <button
                            type="button"
                            className="flex items-center justify-center gap-1.5 text-xs text-slate-500 hover:text-slate-800 transition-colors mx-auto cursor-pointer"
                            onClick={() => setShowHelp((prev) => !prev)}
                            onMouseEnter={() => setShowHelp(true)}
                        >
                            <HelpIcon size={13} />
                            <span>Didn't receive the email? Help &amp; tips</span>
                            <ChevronDownIcon size={12} className={showHelp ? 'rotate-180 transition-transform' : 'transition-transform'} />
                        </button>

                        {showHelp ? (
                            <div className="mt-2.5 p-3.5 bg-slate-50 border border-slate-200 rounded-lg text-xs text-slate-600 space-y-1.5 animate-fadeIn" onMouseLeave={() => setShowHelp(false)}>
                                <div className="font-bold text-slate-800 mb-1">Email Verification Help</div>
                                <ul className="list-disc pl-4 space-y-1 text-slate-600">
                                    <li>Check your <strong>Spam</strong>, <strong>Junk</strong>, or <strong>Promotions</strong> folder.</li>
                                    <li>Verification codes remain valid for <strong>10 minutes</strong>.</li>
                                    <li>Use the resend button above once the timer resets.</li>
                                    <li>If you made a typo, click <em>Change</em> above to fix your email.</li>
                                </ul>
                            </div>
                        ) : null}
                    </div>

                    <div className="text-xs text-slate-500 text-center mt-4 pt-3 border-t border-slate-100">
                        Already confirmed your email?{' '}
                        <Link to="/login" className="text-indigo-600 font-semibold hover:underline">
                            Sign in &rarr;
                        </Link>
                    </div>
                </div>
            </AuthLayout>
        );
    }

    // --------------------------------------------------------------------------
    // Candidate Registration Form
    // --------------------------------------------------------------------------
    const passwordLengthValid = password.length >= 8;
    const passwordsMatch = Boolean(password && confirm && password === confirm);
    const passwordsMismatch = Boolean(password && confirm && password !== confirm);

    return (
        <AuthLayout>
            <div className="mb-6">
                <span className="text-xs font-medium text-slate-500 block mb-1">
                    Candidate signup
                </span>
                <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Create your account</h2>
                <p className="text-xs text-slate-500 mt-1">Register to take proctored assessments and track applications.</p>
            </div>
            {error ? <div className="mb-4"><Alert>{error}</Alert></div> : null}
            <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                    <label htmlFor="fullName" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Full name
                    </label>
                    <input
                        id="fullName"
                        type="text"
                        autoComplete="name"
                        placeholder="e.g. Narendra Kumar"
                        value={fullName}
                        onChange={(event) => setFullName(event.target.value)}
                        required
                        className="w-full px-3.5 py-2.5 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                    />
                </div>
                <div>
                    <label htmlFor="signupEmail" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Email address
                    </label>
                    <input
                        id="signupEmail"
                        type="email"
                        autoComplete="email"
                        placeholder="candidate@example.com"
                        value={email}
                        onChange={(event) => setEmail(event.target.value)}
                        required
                        className="w-full px-3.5 py-2.5 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                    />
                </div>
                <div>
                    <label htmlFor="signupPassword" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Password
                    </label>
                    <div className="relative">
                        <input
                            id="signupPassword"
                            type={showPassword ? 'text' : 'password'}
                            autoComplete="new-password"
                            placeholder="At least 8 characters"
                            value={password}
                            onChange={(event) => setPassword(event.target.value)}
                            required
                            className="w-full px-3.5 py-2.5 pr-10 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                        />
                        <button
                            type="button"
                            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 transition-colors cursor-pointer"
                            onClick={() => setShowPassword((prev) => !prev)}
                            aria-label={showPassword ? 'Hide password' : 'Show password'}
                            title={showPassword ? 'Hide password' : 'Show password'}
                        >
                            {showPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                        </button>
                    </div>
                    {password ? (
                        <div className={`flex items-center gap-1.5 text-xs mt-1.5 ${passwordLengthValid ? 'text-emerald-600' : 'text-slate-400'}`}>
                            {passwordLengthValid ? (
                                <>
                                    <CheckIcon size={13} />
                                    <span>Password meets minimum 8 characters</span>
                                </>
                            ) : (
                                <span>{8 - password.length} more characters needed</span>
                            )}
                        </div>
                    ) : null}
                </div>
                <div>
                    <label htmlFor="confirmPassword" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Confirm password
                    </label>
                    <div className="relative">
                        <input
                            id="confirmPassword"
                            type={showConfirm ? 'text' : 'password'}
                            autoComplete="new-password"
                            placeholder="Re-enter your password"
                            value={confirm}
                            onChange={(event) => setConfirm(event.target.value)}
                            required
                            className="w-full px-3.5 py-2.5 pr-10 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                        />
                        <button
                            type="button"
                            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 transition-colors cursor-pointer"
                            onClick={() => setShowConfirm((prev) => !prev)}
                            aria-label={showConfirm ? 'Hide password' : 'Show password'}
                            title={showConfirm ? 'Hide password' : 'Show password'}
                        >
                            {showConfirm ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                        </button>
                    </div>
                    {confirm ? (
                        <div className={`flex items-center gap-1.5 text-xs mt-1.5 ${passwordsMatch ? 'text-emerald-600' : passwordsMismatch ? 'text-rose-600' : 'text-slate-400'}`}>
                            {passwordsMatch ? (
                                <>
                                    <CheckIcon size={13} />
                                    <span>Passwords match</span>
                                </>
                            ) : (
                                <span>Passwords do not match</span>
                            )}
                        </div>
                    ) : null}
                </div>
                <button
                    type="submit"
                    className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] cursor-pointer flex items-center justify-center gap-2"
                    disabled={submitting}
                >
                    {submitting ? (
                        <>
                            <span className="w-4 h-4 rounded-full border-2 border-white/20 border-t-white animate-spin" />
                            <span>Sending verification code...</span>
                        </>
                    ) : (
                        'Create candidate account \u2192'
                    )}
                </button>
            </form>
            <p className="text-xs text-slate-500 text-center mt-6">
                Already registered?{' '}
                <Link to="/login" className="text-indigo-600 hover:underline font-semibold">
                    Sign in
                </Link>
            </p>
        </AuthLayout>
    );
}

/* -------------------------------------------------------------------------- */
/* Forgot Password Page                                                       */
/* -------------------------------------------------------------------------- */

export function ForgotPasswordPage() {
    useDocumentTitle('Reset Password');
    const { requestPasswordReset, session, role, initializing } = useAuth();
    const [email, setEmail] = useState('');
    const [error, setError] = useState('');
    const [success, setSuccess] = useState('');
    const [submitting, setSubmitting] = useState(false);

    if (!initializing && session && role) {
        return <Navigate to={roleHome(role)} replace />;
    }

    const handleSubmit = async (event) => {
        event.preventDefault();
        setError('');
        setSuccess('');
        setSubmitting(true);
        try {
            await requestPasswordReset(email.trim());
            setSuccess('If an account exists for that email, a reset link is on its way.');
        } catch (err) {
            setError(describeAuthError(err, 'Could not send the reset email.'));
        } finally {
            setSubmitting(false);
        }
    };

    return (
        <AuthLayout>
            <div className="mb-6">
                <span className="text-xs font-medium text-slate-500 block mb-1">
                    Account recovery
                </span>
                <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Reset your password</h2>
                <p className="text-xs text-slate-500 mt-1">Enter the email address used for your account.</p>
            </div>
            {error ? <div className="mb-4"><Alert>{error}</Alert></div> : null}
            {success ? <div className="mb-4"><Alert tone="success">{success}</Alert></div> : null}
            {success ? (
                <p className="text-xs text-slate-500 text-center mt-6">
                    Remembered it?{' '}
                    <Link to="/login" className="text-indigo-600 hover:underline font-semibold">
                        Back to sign in
                    </Link>
                </p>
            ) : (
                <>
                    <form onSubmit={handleSubmit} className="space-y-4">
                        <div>
                            <label htmlFor="resetEmail" className="block text-xs font-semibold text-slate-700 mb-1.5">
                                Email address
                            </label>
                            <input
                                id="resetEmail"
                                type="email"
                                autoComplete="email"
                                value={email}
                                onChange={(event) => setEmail(event.target.value)}
                                required
                                className="w-full px-3.5 py-2.5 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                                placeholder="you@example.com"
                            />
                        </div>
                        <button
                            type="submit"
                            className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                            disabled={submitting}
                        >
                            {submitting ? 'Sending reset link...' : 'Send reset link'}
                        </button>
                    </form>
                    <p className="text-xs text-slate-500 text-center mt-6">
                        Remembered it?{' '}
                        <Link to="/login" className="text-indigo-600 hover:underline font-semibold">
                            Back to sign in
                        </Link>
                    </p>
                </>
            )}
        </AuthLayout>
    );
}

/* -------------------------------------------------------------------------- */
/* Reset Password Page                                                        */
/* -------------------------------------------------------------------------- */

export function ResetPasswordPage() {
    useDocumentTitle('Choose New Password');
    const { updatePassword, signOut, session, initializing } = useAuth();
    const [hashError, setHashError] = useState('');
    const [password, setPassword] = useState('');
    const [confirm, setConfirm] = useState('');
    const [showPassword, setShowPassword] = useState(false);
    const [showConfirm, setShowConfirm] = useState(false);
    const [error, setError] = useState('');
    const [submitting, setSubmitting] = useState(false);
    const [completed, setCompleted] = useState(false);

    useEffect(() => {
        const message = readHashError();
        if (message) {
            setHashError(message);
            window.history.replaceState(null, '', window.location.pathname);
        }
    }, []);

    if (initializing) {
        return (
            <AuthLayout>
                <Spinner label="Checking your reset link..." />
            </AuthLayout>
        );
    }

    if (completed) {
        return (
            <AuthLayout>
                <div className="mb-6">
                    <span className="text-xs font-medium text-slate-500 block mb-1">
                        Password updated
                    </span>
                    <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">You're all set</h2>
                    <p className="text-xs text-slate-500 mt-1">Sign in with your new password to continue.</p>
                </div>
                <div className="mb-4">
                    <Alert tone="success">Your password was changed successfully.</Alert>
                </div>
                <p className="text-xs text-slate-500 text-center mt-6">
                    <Link to="/login" className="text-indigo-600 hover:underline font-semibold">
                        Back to sign in
                    </Link>
                </p>
            </AuthLayout>
        );
    }

    if (hashError || !session) {
        return (
            <AuthLayout>
                <div className="mb-6">
                    <span className="text-xs font-medium text-rose-600 block mb-1">
                        Account recovery
                    </span>
                    <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Reset link unavailable</h2>
                    <p className="text-xs text-slate-500 mt-1">This link is invalid or has expired.</p>
                </div>
                <div className="mb-4">
                    <Alert>{hashError || 'Open the reset link from your email, or request a new one.'}</Alert>
                </div>
                <p className="text-xs text-slate-500 text-center mt-6">
                    <Link to="/forgot-password" className="text-indigo-600 hover:underline font-semibold">
                        Request a new reset link
                    </Link>
                </p>
            </AuthLayout>
        );
    }

    const handleSubmit = async (event) => {
        event.preventDefault();
        setError('');
        if (password.length < 8) {
            setError('Use at least 8 characters for your password.');
            return;
        }
        if (password !== confirm) {
            setError('The passwords do not match.');
            return;
        }
        setSubmitting(true);
        try {
            await updatePassword(password);
            setCompleted(true);
            await signOut();
        } catch (err) {
            setError(describeAuthError(err, 'Could not update your password.'));
        } finally {
            setSubmitting(false);
        }
    };

    return (
        <AuthLayout>
            <div className="mb-6">
                <span className="text-xs font-medium text-slate-500 block mb-1">
                    Account recovery
                </span>
                <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Choose a new password</h2>
                <p className="text-xs text-slate-500 mt-1">Use at least 8 characters.</p>
            </div>
            {error ? <div className="mb-4"><Alert>{error}</Alert></div> : null}
            <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                    <label htmlFor="newPassword" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        New password
                    </label>
                    <div className="relative">
                        <input
                            id="newPassword"
                            type={showPassword ? 'text' : 'password'}
                            autoComplete="new-password"
                            value={password}
                            onChange={(event) => setPassword(event.target.value)}
                            required
                            className="w-full px-3.5 py-2.5 pr-10 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                            placeholder="At least 8 characters"
                        />
                        <button
                            type="button"
                            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 transition-colors cursor-pointer"
                            onClick={() => setShowPassword((prev) => !prev)}
                            aria-label={showPassword ? 'Hide password' : 'Show password'}
                            title={showPassword ? 'Hide password' : 'Show password'}
                        >
                            {showPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                        </button>
                    </div>
                </div>
                <div>
                    <label htmlFor="confirmNewPassword" className="block text-xs font-semibold text-slate-700 mb-1.5">
                        Confirm password
                    </label>
                    <div className="relative">
                        <input
                            id="confirmNewPassword"
                            type={showConfirm ? 'text' : 'password'}
                            autoComplete="new-password"
                            value={confirm}
                            onChange={(event) => setConfirm(event.target.value)}
                            required
                            className="w-full px-3.5 py-2.5 pr-10 bg-white text-slate-900 placeholder-slate-400 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-400 transition-colors"
                            placeholder="Re-enter password"
                        />
                        <button
                            type="button"
                            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 transition-colors cursor-pointer"
                            onClick={() => setShowConfirm((prev) => !prev)}
                            aria-label={showConfirm ? 'Hide password' : 'Show password'}
                            title={showConfirm ? 'Hide password' : 'Show password'}
                        >
                            {showConfirm ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
                        </button>
                    </div>
                </div>
                <button
                    type="submit"
                    className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                    disabled={submitting}
                >
                    {submitting ? 'Updating password...' : 'Update password'}
                </button>
            </form>
        </AuthLayout>
    );
}

/* -------------------------------------------------------------------------- */
/* Confirm Email Page                                                         */
/* -------------------------------------------------------------------------- */

export function ConfirmEmailPage() {
    useDocumentTitle('Confirm Email');
    const { session, role, initializing, profileLoading } = useAuth();
    const [hashError, setHashError] = useState('');
    const [exchanging, setExchanging] = useState(false);

    useEffect(() => {
        const message = readHashError();
        if (message) {
            setHashError(message);
            window.history.replaceState(null, '', window.location.pathname);
            return;
        }

        const params = new URLSearchParams(window.location.search);
        const code = params.get('code');
        if (code && !session) {
            setExchanging(true);
            supabase.auth.exchangeCodeForSession(code)
                .catch((err) => {
                    setHashError(describeAuthError(err, 'Verification link expired or invalid.'));
                })
                .finally(() => {
                    setExchanging(false);
                });
        }
    }, [session]);

    if (initializing || exchanging || (session && profileLoading && !role)) {
        return (
            <AuthLayout>
                <Spinner label="Confirming your email..." />
            </AuthLayout>
        );
    }

    if (hashError) {
        return (
            <AuthLayout>
                <div className="mb-6">
                    <span className="text-xs font-medium text-rose-600 block mb-1">
                        Email confirmation
                    </span>
                    <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Confirmation failed</h2>
                    <p className="text-xs text-slate-500 mt-1">The link is invalid, expired, or has already been used.</p>
                </div>
                <div className="mb-4">
                    <Alert>{hashError}</Alert>
                </div>
                <div className="mt-4">
                    <Link
                        className="w-full py-2.5 px-4 bg-white hover:bg-slate-50 border border-slate-200 text-slate-700 font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] block text-center"
                        to="/signup"
                    >
                        Create an account again
                    </Link>
                </div>
                <p className="text-xs text-slate-500 text-center mt-6">
                    Already confirmed?{' '}
                    <Link to="/login" className="text-indigo-600 hover:underline font-semibold">
                        Back to sign in
                    </Link>
                </p>
            </AuthLayout>
        );
    }

    if (session) {
        return (
            <AuthLayout>
                <div className="text-center mb-6">
                    <div className="w-12 h-12 rounded-full bg-emerald-50 border border-emerald-200 flex items-center justify-center text-emerald-600 mx-auto mb-3">
                        <CheckIcon size={24} />
                    </div>
                    <span className="text-xs font-medium text-emerald-700 block mb-1">
                        Verification Complete
                    </span>
                    <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Email confirmed!</h2>
                    <p className="text-xs text-slate-500 mt-1">
                        Your candidate account is verified and ready to use.
                    </p>
                </div>
                <div className="mb-4">
                    <Alert tone="success">Your email address has been successfully verified.</Alert>
                </div>
                <div className="mt-6">
                    <Link
                        className="w-full py-2.5 px-4 bg-slate-900 hover:bg-slate-800 text-white font-semibold text-sm rounded-lg transition-colors active:scale-[0.98] block text-center"
                        to={role ? roleHome(role) : '/login'}
                    >
                        Continue to Portal &rarr;
                    </Link>
                </div>
            </AuthLayout>
        );
    }

    return (
        <AuthLayout>
            <div className="mb-6">
                <span className="text-xs font-medium text-slate-500 block mb-1">
                    Email confirmation
                </span>
                <h2 className="text-2xl font-semibold tracking-tight text-slate-900 m-0">Check your email</h2>
                <p className="text-xs text-slate-500 mt-1">Open the confirmation link from your inbox to finish creating your account.</p>
            </div>
            <div className="mb-4">
                <Alert>This confirmation link is invalid or has expired.</Alert>
            </div>
            <p className="text-xs text-slate-500 text-center mt-6">
                Need a new link?{' '}
                <Link to="/signup" className="text-indigo-600 hover:underline font-semibold">
                    Create your account again
                </Link>
            </p>
        </AuthLayout>
    );
}
