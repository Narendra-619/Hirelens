import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { authMe } from '../api';
import { describeAuthError } from '../lib/authErrors';
import { supabase } from '../lib/supabase';

const AuthContext = createContext(null);

const authRedirect = (path) => `${window.location.origin}${path}`;

export function AuthProvider({ children }) {
    const [session, setSession] = useState(null);
    const [profile, setProfile] = useState(null);
    const [initializing, setInitializing] = useState(true);
    const [profileLoading, setProfileLoading] = useState(false);
    const [profileError, setProfileError] = useState('');

    const refreshProfile = useCallback(async () => {
        setProfileLoading(true);
        setProfileError('');
        try {
            const nextProfile = await authMe();
            setProfile(nextProfile);
            return nextProfile;
        } catch (error) {
            if (error.status === 401) {
                // The session is present locally but the API rejects it (expired
                // token, disabled or deleted profile). Surface it: without an
                // error the route guards have no profile and no message, and
                // the app would sit on "Loading your profile..." forever.
                setProfile(null);
                setProfileError('Your session is no longer valid. Please sign in again.');
            } else {
                setProfileError(describeAuthError(error, 'Could not load your profile.'));
            }
            return null;
        } finally {
            setProfileLoading(false);
        }
    }, []);

    useEffect(() => {
        let active = true;

        supabase.auth.getSession().then(({ data }) => {
            if (!active) return;
            setSession(data.session);
            if (data.session) {
                refreshProfile().finally(() => {
                    if (active) setInitializing(false);
                });
            } else {
                setInitializing(false);
            }
        }).catch(() => {
            // A rejected session lookup must not leave the app on an infinite
            // auth spinner. Treat it as signed out and let the user retry.
            if (!active) return;
            setSession(null);
            setProfile(null);
            setProfileError('Could not verify your session. Please sign in again.');
            setInitializing(false);
        });

        const { data: listener } = supabase.auth.onAuthStateChange((event, nextSession) => {
            if (!active) return;
            setSession(nextSession);
            if (event === 'SIGNED_OUT' || !nextSession) {
                setProfile(null);
                setProfileError('');
                return;
            }
            refreshProfile();
        });

        return () => {
            active = false;
            listener.subscription.unsubscribe();
        };
    }, [refreshProfile]);

    const signIn = async (email, password) => {
        const { error } = await supabase.auth.signInWithPassword({ email, password });
        if (error) throw error;
        return refreshProfile();
    };

    const signUp = async ({ email, password, fullName }) => {
        const { data, error } = await supabase.auth.signUp({
            email,
            password,
            options: {
                data: { full_name: fullName },
                emailRedirectTo: authRedirect('/auth/confirm'),
            },
        });
        if (error) throw error;
        if (data.session) {
            await refreshProfile();
        }
        return data;
    };

    const resendConfirmation = async (email) => {
        const { error } = await supabase.auth.resend({
            type: 'signup',
            email,
            options: { emailRedirectTo: authRedirect('/auth/confirm') },
        });
        if (error) throw error;
    };

    const requestPasswordReset = async (email) => {
        const { error } = await supabase.auth.resetPasswordForEmail(email, {
            redirectTo: authRedirect('/reset-password'),
        });
        if (error) throw error;
    };

    const updatePassword = async (password) => {
        const { error } = await supabase.auth.updateUser({ password });
        if (error) throw error;
    };

    const signOut = async () => {
        await supabase.auth.signOut();
        setProfile(null);
        setSession(null);
    };

    const value = {
        session,
        user: session?.user || null,
        profile,
        role: profile?.role || null,
        initializing,
        profileLoading,
        profileError,
        signIn,
        signUp,
        resendConfirmation,
        requestPasswordReset,
        updatePassword,
        signOut,
        refreshProfile,
    };

    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export const useAuth = () => {
    const context = useContext(AuthContext);
    if (!context) {
        throw new Error('useAuth must be used inside AuthProvider.');
    }
    return context;
};
