import React from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { roleHome } from '../lib/roles';
import BrandMark from './BrandMark';
import { Button, Spinner } from './Shared';

export const ProtectedRoute = ({ roles, children }) => {
    const { session, role, initializing, profileLoading, profileError, refreshProfile, signOut } = useAuth();
    const location = useLocation();

    if (initializing || (session && profileLoading && !role)) {
        return (
            <div className="full-page-state">
                <Spinner label="Checking your session..." />
            </div>
        );
    }

    if (!session) {
        return <Navigate to="/login" state={{ from: location.pathname }} replace />;
    }

    if (profileError && !role) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
                <div className="w-full max-w-md rounded-[10px] border border-slate-200 bg-white p-8 text-center">
                    <BrandMark size={32} className="mx-auto text-slate-900" />
                    <h1 className="mt-4 text-xl font-semibold tracking-tight text-slate-900">
                        We couldn't load your workspace
                    </h1>
                    <p className="mt-2 text-sm leading-relaxed text-slate-500">{profileError}</p>
                    <div className="mt-6 flex justify-center gap-2">
                        <Button onClick={refreshProfile}>Try again</Button>
                        <Button variant="outline" onClick={signOut}>Sign out</Button>
                    </div>
                </div>
            </div>
        );
    }

    if (!role) {
        return (
            <div className="full-page-state">
                <Spinner label="Loading your profile..." />
            </div>
        );
    }

    if (roles && !roles.includes(role)) {
        return <Navigate to={roleHome(role)} replace />;
    }

    return children;
};

export const HomeRedirect = () => {
    const { session, role, initializing, profileLoading } = useAuth();
    if (initializing || (session && profileLoading && !role)) {
        return (
            <div className="full-page-state">
                <Spinner label="Opening your workspace..." />
            </div>
        );
    }
    if (!session) return <Navigate to="/login" replace />;
    return <Navigate to={roleHome(role)} replace />;
};
