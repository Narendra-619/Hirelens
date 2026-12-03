import React from 'react';
import { Link } from 'react-router-dom';
import { useDocumentTitle } from '../lib/useDocumentTitle';

export default function TermsPage() {
    useDocumentTitle('Terms of Service');

    return (
        <div className="min-h-screen flex flex-col bg-slate-50 text-slate-900 font-sans">
            {/* Header */}
            <header className="w-full border-b border-slate-200/80 bg-white/80 backdrop-blur-md px-6 py-4 flex items-center justify-between sticky top-0 z-30">
                <Link to="/" className="flex items-center gap-2.5 font-bold text-slate-900 tracking-tight">
                    <span className="w-7 h-7 rounded-lg bg-slate-900 text-white flex items-center justify-center font-extrabold text-xs">
                        HL
                    </span>
                    <span className="text-base font-bold">HireLens</span>
                </Link>
                <div className="flex items-center gap-2">
                    <Link
                        to="/login"
                        className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition shadow-2xs"
                    >
                        Sign in
                    </Link>
                    <Link
                        to="/signup"
                        className="px-3.5 py-1.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 rounded-lg transition shadow-2xs"
                    >
                        Get started
                    </Link>
                </div>
            </header>

            {/* Main Content */}
            <main className="flex-1 max-w-4xl w-full mx-auto px-4 py-8 md:py-12">
                <div className="mb-6">
                    <Link
                        to="/"
                        className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-900 transition mb-3"
                    >
                        <span>&larr;</span>
                        <span>Return to Home</span>
                    </Link>
                    <div>
                        <span className="inline-block px-2.5 py-0.5 rounded-full text-[11px] font-bold uppercase tracking-wider bg-slate-100 text-slate-700 mb-2 border border-slate-200">
                            Legal Agreement
                        </span>
                        <h1 className="text-3xl font-extrabold text-slate-900 tracking-tight mb-2">
                            Terms of Service
                        </h1>
                        <p className="text-xs text-slate-500">
                            Last revised: November 8, 2026 &bull; Effective immediately for all candidates and recruiting organizations.
                        </p>
                    </div>
                </div>

                <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6 md:p-10 space-y-8 text-sm text-slate-700 leading-relaxed">
                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            1. Agreement to Terms
                        </h2>
                        <p>
                            By accessing or using the HireLens platform, whether as an applicant, recruiter, or administrator,
                            you agree to be bound by these Terms of Service (&ldquo;Terms&rdquo;) and our Privacy Policy.
                            If you do not agree with any part of these Terms, you may not register or submit assessments.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            2. Platform Services &amp; AI-Assisted Assessment
                        </h2>
                        <p>
                            HireLens provides multi-stage candidate evaluation tools consisting of:
                        </p>
                        <ul className="list-disc pl-5 space-y-1.5 text-slate-600">
                            <li><strong>Deterministic ATS Scoring (Round 1):</strong> Algorithmic parsing of submitted resumes to verify technical qualification alignment and highlight competency gaps.</li>
                            <li><strong>Proctored Coding &amp; Technical Assessments (Round 2):</strong> Timed interactive technical challenges evaluated against unit test suites with integrity tracking.</li>
                            <li><strong>AI-Assisted HR Interviews (Round 3):</strong> Structured, automated video response capture with conversational transcript analysis, communication scoring, and behavioral assessment.</li>
                        </ul>
                        <div className="bg-slate-50 border border-slate-200 rounded-xl p-4 text-xs text-slate-600">
                            <strong className="text-slate-800">Advisory Nature of Automated Scores:</strong> Automated scores, AI confidence bands, and integrity indicators are decision-support aids designed for hiring teams. Final employment determinations remain within the sole discretion of the hiring company.
                        </div>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            3. Candidate Proctoring &amp; Browser Integrity Consent
                        </h2>
                        <p>
                            To ensure fairness across all applicants, timed technical assessments and video interviews employ in-browser proctoring tools.
                            By taking a proctored assessment, you explicitly consent to:
                        </p>
                        <ul className="list-disc pl-5 space-y-1.5 text-slate-600">
                            <li>Full-screen enforcement, window focus tracking, tab-switch logging, and external clipboard copy/paste tracking.</li>
                            <li>In-browser computer vision analysis of local webcam frames to confirm single-candidate presence, gaze alignment, and absence of prohibited secondary devices (e.g. mobile phones).</li>
                            <li>Automated generation of timestamped audit snapshots and event logs when potential violations occur, stored strictly for verified recruiter review.</li>
                        </ul>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            4. User Responsibilities &amp; Code of Conduct
                        </h2>
                        <p>
                            You agree that all information provided in your profile, resume, and assessment responses is truthful and accurate.
                            You agree not to:
                        </p>
                        <ul className="list-disc pl-5 space-y-1.5 text-slate-600">
                            <li>Use automated bots, unauthorized scripts, proxy test-takers, or external assistance during proctored sessions.</li>
                            <li>Attempt to decompile, reverse engineer, intercept, or tamper with the client-side proctoring detectors or API endpoints.</li>
                            <li>Distribute, record, or publish proprietary technical assessment questions or coding challenges.</li>
                        </ul>
                        <p>
                            Violation of these standards constitutes grounds for immediate disqualification from the hiring pipeline and revocation of account access.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            5. Data Retention &amp; Intellectual Property
                        </h2>
                        <p>
                            Applicants retain ownership of original resumes and code written during assessments.
                            HireLens retains all rights, title, and interest in and to the platform, proprietary question banks, scoring heuristics, and software.
                            Candidates may withdraw applications or request complete record deletion at any time via the candidate dashboard.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            6. Contact &amp; Legal Notices
                        </h2>
                        <p>
                            Questions regarding these Terms or licensing inquiries should be directed to{' '}
                            <a href="mailto:legal@hirelens.com" className="text-indigo-600 hover:text-indigo-800 underline">
                                legal@hirelens.com
                            </a>.
                        </p>
                    </section>
                </div>
            </main>

            {/* Footer */}
            <footer className="w-full border-t border-slate-200/80 bg-white py-4 px-6 flex flex-col sm:flex-row items-center justify-between text-xs text-slate-400 gap-2">
                <span>&copy; {new Date().getFullYear()} HireLens Technologies Inc. All rights reserved.</span>
                <div className="flex items-center gap-4 text-slate-500 font-medium">
                    <Link to="/terms" className="hover:text-slate-900 transition">Terms</Link>
                    <Link to="/privacy" className="hover:text-slate-900 transition">Privacy</Link>
                    <a href="mailto:support@hirelens.com" className="hover:text-slate-900 transition">Support</a>
                </div>
            </footer>
        </div>
    );
}
