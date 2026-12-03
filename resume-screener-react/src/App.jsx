import React, { lazy, Suspense } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import Layout from './components/Layout';
import { HomeRedirect, ProtectedRoute } from './components/Guards';
import { AuthProvider } from './context/AuthContext';
import { ToastProvider } from './context/ToastContext';

// Route-level code splitting: each screen loads on first visit instead of
// shipping the whole app (assessment, interview, proctoring, admin) upfront.
const AdminDashboard = lazy(() => import('./pages/AdminDashboard'));
const CandidateApplication = lazy(() => import('./pages/CandidateApplication'));
const CandidateDashboard = lazy(() => import('./pages/CandidateDashboard'));
const TechnicalAssessmentPage = lazy(() => import('./pages/TechnicalAssessmentPage'));
const CandidateHRInterview = lazy(() => import('./pages/CandidateHRInterview'));
const RecruiterApplication = lazy(() => import('./pages/RecruiterApplication'));
const RecruiterComplaints = lazy(() => import('./pages/RecruiterComplaints'));
const RecruiterDashboard = lazy(() => import('./pages/RecruiterDashboard'));
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'));
const TermsPage = lazy(() => import('./pages/TermsPage'));
const PrivacyPolicyPage = lazy(() => import('./pages/PrivacyPolicyPage'));

const LoginPage = lazy(() =>
    import('./pages/auth/AuthPages').then((module) => ({ default: module.LoginPage }))
);
const SignupPage = lazy(() =>
    import('./pages/auth/AuthPages').then((module) => ({ default: module.SignupPage }))
);
const ConfirmEmailPage = lazy(() =>
    import('./pages/auth/AuthPages').then((module) => ({ default: module.ConfirmEmailPage }))
);
const ForgotPasswordPage = lazy(() =>
    import('./pages/auth/AuthPages').then((module) => ({ default: module.ForgotPasswordPage }))
);
const ResetPasswordPage = lazy(() =>
    import('./pages/auth/AuthPages').then((module) => ({ default: module.ResetPasswordPage }))
);

const RouteFallback = () => (
    <div
        className="flex min-h-[60vh] w-full items-center justify-center bg-slate-50"
        role="status"
        aria-live="polite"
    >
        <div className="flex flex-col items-center gap-3">
            <span
                className="h-6 w-6 animate-spin rounded-full border-2 border-slate-300 border-t-slate-700"
                aria-hidden="true"
            />
            <span className="text-xs font-medium text-slate-500">Loading…</span>
        </div>
    </div>
);

function App() {
    return (
        <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
            <ToastProvider>
                <AuthProvider>
                    <Suspense fallback={<RouteFallback />}>
                        <Routes>
                            <Route path="/login" element={<LoginPage />} />
                            <Route path="/signup" element={<SignupPage />} />
                            <Route path="/auth/confirm" element={<ConfirmEmailPage />} />
                            <Route path="/forgot-password" element={<ForgotPasswordPage />} />
                            <Route path="/reset-password" element={<ResetPasswordPage />} />
                            <Route path="/terms" element={<TermsPage />} />
                            <Route path="/privacy" element={<PrivacyPolicyPage />} />
                            <Route
                                element={(
                                    <ProtectedRoute>
                                        <Layout />
                                    </ProtectedRoute>
                                )}
                            >
                                <Route path="/" element={<HomeRedirect />} />
                                <Route
                                    path="/dashboard"
                                    element={(
                                        <ProtectedRoute roles={['candidate']}>
                                            <CandidateDashboard />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/applications/:id"
                                    element={(
                                        <ProtectedRoute roles={['candidate']}>
                                            <CandidateApplication />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/applications/:id/quiz"
                                    element={(
                                        <ProtectedRoute roles={['candidate']}>
                                            <TechnicalAssessmentPage />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/applications/:id/interview"
                                    element={(
                                        <ProtectedRoute roles={['candidate']}>
                                            <CandidateHRInterview />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/applications/:id/round-3"
                                    element={(
                                        <ProtectedRoute roles={['candidate']}>
                                            <CandidateHRInterview />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/recruiter"
                                    element={(
                                        <ProtectedRoute roles={['recruiter', 'admin']}>
                                            <RecruiterDashboard />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/recruiter/candidates"
                                    element={<Navigate to="/recruiter" replace />}
                                />
                                <Route
                                    path="/recruiter/complaints"
                                    element={(
                                        <ProtectedRoute roles={['recruiter', 'admin']}>
                                            <RecruiterComplaints />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/recruiter/applications/:id"
                                    element={(
                                        <ProtectedRoute roles={['recruiter', 'admin']}>
                                            <RecruiterApplication />
                                        </ProtectedRoute>
                                    )}
                                />
                                <Route
                                    path="/admin"
                                    element={(
                                        <ProtectedRoute roles={['admin']}>
                                            <AdminDashboard />
                                        </ProtectedRoute>
                                    )}
                                />
                            </Route>
                            {/* Public Branded 404 Catch-All */}
                            <Route path="*" element={<NotFoundPage />} />
                        </Routes>
                    </Suspense>
                </AuthProvider>
            </ToastProvider>
        </BrowserRouter>
    );
}

export default App;
