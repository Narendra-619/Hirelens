import React, { useState, useRef, useEffect, useCallback } from 'react';
import { supabase } from '../lib/supabase';
import { API_URL } from '../lib/apiUrl';

const isDirectUrl = (url) => /^(blob:|data:|https?:)/i.test(url || '');
const toBackendUrl = (url) => `${API_URL}${url.startsWith('/') ? '' : '/'}${url}`;

/**
 * AudioTrackPlayer
 * Solves the Chromium/WebM audio bug where recordings lack EBML duration headers,
 * causing native <audio controls> progress bars to scrub erratically or advance too fast.
 *
 * Uses the authoritative expected duration (e.g. from server/recorder metrics)
 * while smoothly tracking real-time playback and precision seek scrubbing.
 */
export default function AudioTrackPlayer({
    src,
    expectedDurationSec = 0,
    title = '',
    className = '',
}) {
    const audioRef = useRef(null);
    const [isPlaying, setIsPlaying] = useState(false);
    const [currentTime, setCurrentTime] = useState(0);
    const [duration, setDuration] = useState(expectedDurationSec || 0);
    const [isMuted, setIsMuted] = useState(false);
    // Backend-served recordings require the caller's auth token, which an
    // <audio src> request cannot send; fetch once and play the local blob.
    const [resolvedSrc, setResolvedSrc] = useState(isDirectUrl(src) ? src : '');

    useEffect(() => {
        let canceled = false;
        let objectUrl = '';

        if (!src) {
            setResolvedSrc('');
            return undefined;
        }
        if (isDirectUrl(src)) {
            setResolvedSrc(src);
            return undefined;
        }

        (async () => {
            try {
                const { data } = await supabase.auth.getSession();
                const headers = data.session?.access_token
                    ? { Authorization: `Bearer ${data.session.access_token}` }
                    : {};
                const res = await fetch(toBackendUrl(src), { headers });
                if (!res.ok) throw new Error(`Audio fetch failed (${res.status})`);
                const blob = await res.blob();
                if (canceled) return;
                objectUrl = URL.createObjectURL(blob);
                setResolvedSrc(objectUrl);
            } catch {
                if (!canceled) setResolvedSrc('');
            }
        })();

        return () => {
            canceled = true;
            if (objectUrl) URL.revokeObjectURL(objectUrl);
        };
    }, [src]);

    useEffect(() => {
        if (expectedDurationSec && Number(expectedDurationSec) > 0) {
            setDuration(Math.round(Number(expectedDurationSec)));
        } else if (resolvedSrc) {
            // Decodes true PCM audio duration from raw arrayBuffer if server metadata is absent
            let canceled = false;
            fetch(resolvedSrc)
                .then((res) => {
                    if (!res.ok) throw new Error('Audio fetch failed');
                    return res.arrayBuffer();
                })
                .then((buf) => {
                    const actx = new (window.AudioContext || window.webkitAudioContext)();
                    return actx.decodeAudioData(buf).then((decoded) => {
                        if (!canceled && decoded && decoded.duration > 0 && isFinite(decoded.duration)) {
                            setDuration(Math.round(decoded.duration));
                        }
                        actx.close().catch(() => {});
                    });
                })
                .catch(() => {});
            return () => {
                canceled = true;
            };
        }
    }, [resolvedSrc, expectedDurationSec]);

    const handleLoadedMetadata = useCallback(() => {
        const audio = audioRef.current;
        if (!audio) return;
        const d = audio.duration;
        // Chromium WebM duration bug: ignore Infinity, NaN, or tiny default estimates when expectedDurationSec exists
        if (isFinite(d) && d > 1 && d < 3600 && (!expectedDurationSec || Number(expectedDurationSec) <= 0)) {
            setDuration(Math.round(d));
        }
    }, [expectedDurationSec]);

    const handleTimeUpdate = useCallback(() => {
        const audio = audioRef.current;
        if (!audio) return;
        setCurrentTime(audio.currentTime);
    }, []);

    const togglePlay = () => {
        const audio = audioRef.current;
        if (!audio) return;
        if (isPlaying) {
            audio.pause();
            setIsPlaying(false);
        } else {
            audio
                .play()
                .then(() => setIsPlaying(true))
                .catch((err) => {
                    console.warn('Playback error:', err);
                    setIsPlaying(false);
                });
        }
    };

    const handleSeek = (e) => {
        const audio = audioRef.current;
        const effectiveDuration = duration > 0 ? duration : 60;
        if (!audio || effectiveDuration <= 0) return;
        const rect = e.currentTarget.getBoundingClientRect();
        const clickX = e.clientX - rect.left;
        const fraction = Math.max(0, Math.min(1, clickX / rect.width));
        const targetTime = fraction * effectiveDuration;
        audio.currentTime = targetTime;
        setCurrentTime(targetTime);
    };

    const toggleMute = () => {
        const audio = audioRef.current;
        if (!audio) return;
        audio.muted = !isMuted;
        setIsMuted(!isMuted);
    };

    const formatTime = (secs) => {
        if (!isFinite(secs) || secs < 0) return '0:00';
        const s = Math.floor(secs);
        const m = Math.floor(s / 60);
        const rem = s % 60;
        return `${m}:${rem < 10 ? '0' : ''}${rem}`;
    };

    const effectiveDuration = Math.max(
        1,
        Number(expectedDurationSec) > 0
            ? Number(expectedDurationSec)
            : Number(duration) > 0
                ? Number(duration)
                : 60
    );
    const progressPct = effectiveDuration > 0
        ? Math.min(100, Math.max(0, (currentTime / effectiveDuration) * 100))
        : 0;

    return (
        <div className={`flex flex-col gap-1.5 p-2.5 bg-slate-50/90 rounded-lg border border-slate-200/90 shadow-sm ${className}`}>
            <audio
                ref={audioRef}
                src={resolvedSrc}
                onLoadedMetadata={handleLoadedMetadata}
                onTimeUpdate={handleTimeUpdate}
                onEnded={() => {
                    const audio = audioRef.current;
                    if (audio && effectiveDuration > 4 && audio.currentTime < effectiveDuration - 2) {
                        return; // Ignore premature WebM EOF event
                    }
                    setIsPlaying(false);
                }}
                onPause={() => setIsPlaying(false)}
                onPlay={() => setIsPlaying(true)}
                preload="metadata"
            />
            {title && (
                <div className="text-2xs font-semibold text-slate-500 uppercase tracking-wider flex items-center justify-between">
                    <span>{title}</span>
                    <span className="font-mono text-slate-400 lowercase">{effectiveDuration}s total</span>
                </div>
            )}
            <div className="flex items-center gap-3">
                {/* Play / Pause Button */}
                <button
                    type="button"
                    onClick={togglePlay}
                    className="w-8 h-8 rounded-full bg-slate-900 hover:bg-slate-800 text-white flex items-center justify-center transition-colors shrink-0 shadow-xs focus:outline-hidden focus:ring-2 focus:ring-indigo-500/50"
                    aria-label={isPlaying ? 'Pause' : 'Play'}
                >
                    {isPlaying ? (
                        <svg className="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24">
                            <rect x="6" y="4" width="4" height="16" rx="1" />
                            <rect x="14" y="4" width="4" height="16" rx="1" />
                        </svg>
                    ) : (
                        <svg className="w-3.5 h-3.5 fill-current ml-0.5" viewBox="0 0 24 24">
                            <path d="M8 5v14l11-7z" />
                        </svg>
                    )}
                </button>

                {/* Current Time */}
                <span className="text-2xs font-mono font-medium text-slate-700 w-9 text-right shrink-0 select-none">
                    {formatTime(currentTime)}
                </span>

                {/* Progress Scrub Bar */}
                <div
                    onClick={handleSeek}
                    className="flex-1 h-2.5 bg-slate-200/80 hover:bg-slate-300/80 rounded-full cursor-pointer relative overflow-hidden transition-colors group"
                    title="Click or drag to seek"
                >
                    <div
                        className="h-full bg-indigo-600 rounded-full transition-all duration-75 relative group-hover:bg-indigo-700"
                        style={{ width: `${progressPct}%` }}
                    />
                </div>

                {/* Total Duration */}
                <span className="text-2xs font-mono font-medium text-slate-400 w-9 text-left shrink-0 select-none">
                    {formatTime(effectiveDuration)}
                </span>

                {/* Mute Button */}
                <button
                    type="button"
                    onClick={toggleMute}
                    className="text-slate-400 hover:text-slate-600 p-1 shrink-0 transition-colors"
                    title={isMuted ? 'Unmute' : 'Mute'}
                >
                    {isMuted ? (
                        <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5.586 15H4a1 1 0 01-1-1v-4a1 1 0 011-1h1.586l4.707-4.707C10.923 3.663 12 4.109 12 5v14c0 .891-1.077 1.337-1.707.707L5.586 15z" />
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M17 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2" />
                        </svg>
                    ) : (
                        <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15.536 8.464a5 5 0 010 7.072m2.828-9.9a9 9 0 010 12.728M5.586 15H4a1 1 0 01-1-1v-4a1 1 0 011-1h1.586l4.707-4.707C10.923 3.663 12 4.109 12 5v14c0 .891-1.077 1.337-1.707.707L5.586 15z" />
                        </svg>
                    )}
                </button>
            </div>
        </div>
    );
}

