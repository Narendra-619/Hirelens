import React from 'react';
import { Link } from 'react-router-dom';
import { useDocumentTitle } from '../lib/useDocumentTitle';
import { useAuth } from '../context/AuthContext';
import { roleHome } from '../lib/roles';

export default function NotFoundPage() {
    useDocumentTitle('404 Page Not Found');
    const { session, role } = useAuth();

    const homeDestination = session && role ? roleHome(role) : '/login';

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
                <div>
                    <Link
                        to={homeDestination}
                        className="px-3.5 py-1.5 text-xs font-semibold text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition shadow-2xs"
                    >
                        {session ? 'Back to Workspace' : 'Sign In'}
                    </Link>
                </div>
            </header>

            {/* Main Content */}
            <main className="flex-1 flex items-center justify-center p-6">
                <div className="max-w-md w-full bg-white rounded-2xl border border-slate-200 shadow-sm p-8 text-center">
                    <div className="text-7xl font-black text-slate-200 tracking-tighter mb-1 select-none">
                        404
                    </div>
                    <span className="inline-block px-2.5 py-0.5 rounded-full text-[11px] font-bold uppercase tracking-wider bg-slate-100 text-slate-700 mb-3 border border-slate-200/80">
                        Error 404
                    </span>
                    <h1 className="text-2xl font-bold text-slate-900 mb-2">Page not found</h1>
                    <p className="text-sm text-slate-500 leading-relaxed mb-6">
                        The destination you requested may have moved, expired, or does not exist.
                        Check the web address or navigate back to your workspace.
                    </p>

                    <div className="flex flex-col sm:flex-row gap-2.5 justify-center">
                        <Link
                            to={homeDestination}
                            className="px-4 py-2.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white font-semibold text-sm transition shadow-2xs inline-flex items-center justify-center gap-1.5"
                        >
                            <span>Return to {session ? 'Workspace' : 'Sign In'}</span>
                            <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M14 5l7 7m0 0l-7 7m7-7H3" />
                            </svg>
                        </Link>
                        <button
                            type="button"
                            className="px-4 py-2.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 font-medium text-sm transition shadow-2xs cursor-pointer"
                            onClick={() => window.history.back()}
                        >
                            &larr; Previous Page
                        </button>
                    </div>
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
