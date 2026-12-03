import React, { useEffect, useRef, useState } from 'react';
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { roleHome, roleLabel } from '../lib/roles';
import BrandMark from './BrandMark';

const Brand = () => (
    <Link to="/" className="flex items-center gap-2 font-semibold text-slate-900 tracking-tight group">
        <BrandMark size={28} className="text-slate-900 transition-colors group-hover:text-indigo-700" />
        <span className="text-base font-semibold text-slate-900">HireLens</span>
    </Link>
);

export default function Layout() {
    const { profile, role, signOut } = useAuth();
    const navigate = useNavigate();
    const location = useLocation();
    const [mobileOpen, setMobileOpen] = useState(false);
    const drawerRef = useRef(null);

    const handleSignOut = async () => {
        await signOut();
        navigate('/login', { replace: true });
    };

    // Close mobile menu whenever location changes
    useEffect(() => {
        setMobileOpen(false);
    }, [location.pathname]);

    // Handle Escape key to close mobile menu
    useEffect(() => {
        const handleKeyDown = (e) => {
            if (e.key === 'Escape' && mobileOpen) {
                setMobileOpen(false);
            }
        };
        if (mobileOpen) {
            document.body.style.overflow = 'hidden';
            window.addEventListener('keydown', handleKeyDown);
        } else {
            document.body.style.overflow = '';
        }
        return () => {
            document.body.style.overflow = '';
            window.removeEventListener('keydown', handleKeyDown);
        };
    }, [mobileOpen]);

    const links = [];
    if (role === 'candidate') {
        links.push({ to: '/dashboard', label: 'My applications' });
    }
    if (role === 'recruiter' || role === 'admin') {
        links.push({ to: '/recruiter', label: 'Candidates' });
        links.push({ to: '/recruiter/complaints', label: 'Complaints' });
    }
    if (role === 'admin') {
        links.push({ to: '/admin', label: 'Admin' });
    }

    return (
        <div className="min-h-screen flex flex-col bg-slate-50 text-slate-900 font-sans">
            <header className="sticky top-0 z-40 w-full bg-white border-b border-slate-200 px-4 sm:px-6 lg:px-8 py-3 flex items-center justify-between">
                <div className="flex items-center gap-4">
                    <button
                        type="button"
                        className="md:hidden p-1.5 rounded-lg text-slate-600 hover:text-slate-900 hover:bg-slate-100 transition-colors cursor-pointer"
                        onClick={() => setMobileOpen((prev) => !prev)}
                        aria-expanded={mobileOpen}
                        aria-label={mobileOpen ? 'Close navigation menu' : 'Open navigation menu'}
                    >
                        {mobileOpen ? (
                            <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M6 18L18 6M6 6l12 12" />
                            </svg>
                        ) : (
                            <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 6h16M4 12h16M4 18h16" />
                            </svg>
                        )}
                    </button>
                    <Brand />

                    {/* Desktop navigation */}
                    <nav className="hidden md:flex items-center gap-1 ml-4">
                        {links.map(({ to, label }) => (
                            <NavLink
                                key={to}
                                to={to}
                                end={to === '/recruiter'}
                                className={({ isActive }) =>
                                    `px-3 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                                        isActive
                                            ? 'bg-slate-100 text-slate-900 border-slate-200'
                                            : 'text-slate-600 border-transparent hover:text-slate-900 hover:bg-slate-50'
                                    }`
                                }
                            >
                                <span>{label}</span>
                            </NavLink>
                        ))}
                    </nav>
                </div>

                <div className="flex items-center gap-3">
                    <div className="hidden sm:block text-right">
                        <strong className="text-xs font-semibold text-slate-900 block leading-tight">
                            {profile?.full_name || profile?.email}
                        </strong>
                        <span className="text-[11px] font-medium text-slate-500 block leading-tight">
                            {roleLabel(role)}
                        </span>
                    </div>
                    <button
                        type="button"
                        className="px-3 py-1.5 text-xs font-semibold text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                        onClick={handleSignOut}
                        title="Sign out"
                        aria-label="Sign out of account"
                    >
                        Sign out
                    </button>
                </div>
            </header>

            {/* Mobile Drawer & Backdrop */}
            {mobileOpen && (
                <div
                    className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-xs flex md:hidden"
                    onClick={() => setMobileOpen(false)}
                    aria-hidden="true"
                >
                    <div
                        className="w-72 max-w-[85vw] bg-white h-full shadow-overlay flex flex-col p-6 animate-fadeIn"
                        ref={drawerRef}
                        role="dialog"
                        aria-modal="true"
                        aria-label="Navigation drawer"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="flex items-center justify-between pb-4 border-b border-slate-200">
                            <Brand />
                            <button
                                type="button"
                                className="p-1 rounded-lg text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer"
                                onClick={() => setMobileOpen(false)}
                                aria-label="Close menu"
                            >
                                <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M6 18L18 6M6 6l12 12" />
                                </svg>
                            </button>
                        </div>

                        <div className="py-4 border-b border-slate-200 flex items-center gap-3">
                            <span className="w-9 h-9 rounded-full bg-slate-900 text-white font-bold text-sm flex items-center justify-center shrink-0">
                                {(profile?.full_name || profile?.email || 'U')[0].toUpperCase()}
                            </span>
                            <div className="min-w-0">
                                <strong className="block text-xs font-semibold text-slate-900 truncate">
                                    {profile?.full_name || 'User'}
                                </strong>
                                <small className="block text-[11px] text-slate-500 truncate">
                                    {profile?.email}
                                </small>
                                <span className="inline-block mt-0.5 px-2 py-0.5 rounded text-[10px] font-semibold bg-slate-100 text-slate-700">
                                    {roleLabel(role)}
                                </span>
                            </div>
                        </div>

                        <nav className="flex-1 py-4 space-y-1">
                            <span className="mb-2 block px-3 text-[11px] font-medium text-slate-500">
                                Workspace
                            </span>
                            {links.map(({ to, label }) => (
                                <NavLink
                                    key={to}
                                    to={to}
                                    end={to === '/recruiter'}
                                    className={({ isActive }) =>
                                        `block px-3 py-2 rounded-lg text-xs font-medium transition-colors ${
                                            isActive
                                                ? 'bg-slate-100 text-slate-900'
                                                : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
                                        }`
                                    }
                                >
                                    <span>{label}</span>
                                </NavLink>
                            ))}
                        </nav>

                        <div className="pt-4 border-t border-slate-200 space-y-3">
                            <button
                                type="button"
                                className="w-full py-2 px-3 text-xs font-medium text-slate-700 hover:text-slate-900 bg-white hover:bg-slate-50 border border-slate-200 rounded-lg transition-colors cursor-pointer"
                                onClick={handleSignOut}
                            >
                                Sign out
                            </button>
                            <div className="flex items-center justify-center gap-3 text-xs text-slate-500">
                                <Link to="/terms" className="transition-colors hover:text-slate-700">Terms</Link>
                                <span>&bull;</span>
                                <Link to="/privacy" className="transition-colors hover:text-slate-700">Privacy</Link>
                                <span>&bull;</span>
                                <a href="mailto:support@hirelens.com" className="transition-colors hover:text-slate-700">Support</a>
                            </div>
                        </div>
                    </div>
                </div>
            )}

            <main className="flex-1 w-full">
                <Outlet />
            </main>

            <footer className="w-full border-t border-slate-200 bg-white py-4 px-4 sm:px-6 lg:px-8 flex flex-col sm:flex-row items-center justify-between text-xs text-slate-500 gap-3">
                <div className="flex items-center gap-2">
                    <span>&copy; {new Date().getFullYear()} HireLens Technologies Inc. All rights reserved.</span>
                    <span className="hidden sm:inline">&bull;</span>
                    <span className="hidden sm:inline text-slate-500 font-medium">Intelligent Talent Screening Suite</span>
                </div>
                <div className="flex items-center gap-4 text-slate-500 font-medium">
                    <Link to={roleHome(role)} className="transition-colors hover:text-slate-900">Workspace</Link>
                    <Link to="/terms" className="transition-colors hover:text-slate-900">Terms of Service</Link>
                    <Link to="/privacy" className="transition-colors hover:text-slate-900">Privacy Policy</Link>
                    <a href="mailto:support@hirelens.com" className="transition-colors hover:text-slate-900">Support</a>
                </div>
            </footer>
        </div>
    );
}
