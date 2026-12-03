import React from 'react';
import { Link } from 'react-router-dom';
import { useDocumentTitle } from '../lib/useDocumentTitle';

export default function PrivacyPolicyPage() {
    useDocumentTitle('Privacy Policy');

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
                            Data Protection &amp; Confidentiality
                        </span>
                        <h1 className="text-3xl font-extrabold text-slate-900 tracking-tight mb-2">
                            Privacy Policy
                        </h1>
                        <p className="text-xs text-slate-500">
                            Last revised: November 8, 2026 &bull; Compliant with GDPR, CCPA, and global biometric privacy standards.
                        </p>
                    </div>
                </div>

                <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6 md:p-10 space-y-8 text-sm text-slate-700 leading-relaxed">
                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            1. Introduction &amp; Privacy Commitment
                        </h2>
                        <p>
                            HireLens (&ldquo;we&rdquo;, &ldquo;us&rdquo;, &ldquo;our&rdquo;) is committed to treating your personal and professional data
                            with the utmost respect, transparency, and industry-standard security.
                            This Privacy Policy explains how candidate information, resume files, audio recordings, and proctoring telemetry
                            are collected, processed, and safeguarded when using our recruitment platform.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            2. Information We Collect
                        </h2>
                        <p>
                            We collect only the data necessary to provide fair, accurate talent evaluations:
                        </p>
                        <ul className="list-disc pl-5 space-y-1.5 text-slate-600">
                            <li><strong>Candidate Credentials &amp; Profile:</strong> Full name, verified email address, phone number, and account access credentials.</li>
                            <li><strong>Resume &amp; Employment History:</strong> PDF, DOCX, or text files uploaded by the applicant, including extracted work experience, educational degrees, and technical skills.</li>
                            <li><strong>Assessment Submissions:</strong> Code artifacts, unit test executions, algorithm solutions, and multiple-choice answers submitted during Round 2.</li>
                            <li><strong>Video &amp; Audio Transcripts:</strong> Audio recordings, voice clarity samples, and transcribed spoken answers recorded during Round 3 HR video sessions.</li>
                            <li><strong>Integrity Telemetry:</strong> Window focus metrics, tab-switch timestamps, clipboard paste events, and violation snapshots captured during proctored sessions.</li>
                        </ul>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            3. Edge-First In-Browser AI Vision (Privacy-Preserving)
                        </h2>
                        <div className="bg-slate-50 border border-slate-200 rounded-xl p-4 text-xs text-slate-600">
                            <strong className="text-slate-800">Privacy by Design:</strong> Our facial mesh tracking, head pose estimation, and device detection models run entirely locally within your web browser using WebAssembly (WASM). Continuous video streams are NOT continuously transmitted across the network or stored in the cloud. Webcam frames are analyzed ephemerally in volatile memory on your device.
                        </div>
                        <p>
                            Only when an unambiguous integrity rule is triggered (e.g. multiple people in frame, detected mobile phone, or tab exit) is a localized security thumbnail recorded and securely encrypted for recruiter audit review.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            4. How Information Is Shared
                        </h2>
                        <p>
                            We do not sell, rent, or monetize your personal information or assessment results to third parties or advertising networks.
                            Information is shared solely with the specific hiring organization and authorized recruiters managing the job requisition you applied for.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            5. Data Retention &amp; Right to Erasure (GDPR / CCPA)
                        </h2>
                        <p>
                            You have the right to request deletion of your account and associated application records at any time.
                            When you delete an application from your dashboard, your uploaded resume file is permanently removed from storage,
                            and all associated scoring metrics and assessment history are erased.
                        </p>
                    </section>

                    <section className="space-y-3">
                        <h2 className="text-lg font-bold text-slate-900 pb-2 border-b border-slate-100">
                            6. Contact Our Data Protection Team
                        </h2>
                        <p>
                            For inquiries concerning data privacy, access requests, or regulatory compliance, contact our Data Protection Officer at{' '}
                            <a href="mailto:privacy@hirelens.com" className="text-indigo-600 hover:text-indigo-800 underline">
                                privacy@hirelens.com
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
