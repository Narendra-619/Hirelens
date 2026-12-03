import React from 'react';
import { Card, formatScore } from './Shared';

const bandMeta = {
    'Strong Match': { tone: 'good' },
    'Shortlist Recommended': { tone: 'good' },
    'Needs Review': { tone: 'warn' },
    'Low Match': { tone: 'bad' },
};

export const bandForScore = (score, screening) => {
    if (score === null || score === undefined || !screening?.bands?.length) return null;
    const value = Number(score);
    if (!Number.isFinite(value)) return null;
    return (
        screening.bands.find(
            (band) =>
                value >= band.min &&
                (band.max_exclusive ? value < band.max : value <= band.max)
        ) || null
    );
};

export const ScreeningGuide = ({ screening, score = null, compact = false }) => {
    if (!screening?.bands?.length) return null;
    const active = bandForScore(score, screening);
    const activeMeta = active ? bandMeta[active.status] : null;
    const hasScore = score !== null && score !== undefined;

    return (
        <Card className={`screening-guide${compact ? ' compact' : ''}`}>
            <div className="section-heading compact">
                <div>
                    <span className="eyebrow">ATS rules</span>
                    <h2>Screening thresholds</h2>
                </div>
                {hasScore ? (
                    <span className={`screening-active ${activeMeta?.tone || ''}`}>
                        ATS {formatScore(score)} {'\u00B7'} {active?.status || 'No band'}
                    </span>
                ) : null}
            </div>
            <div className="screening-bands">
                {screening.bands.map((band) => (
                    <div
                        key={band.status}
                        className={`screening-band ${band.status === active?.status ? 'active' : ''}`}
                    >
                        <div className="band-top">
                            <strong>{band.status}</strong>
                        </div>
                        <span className="band-range">
                            {band.min} {band.max < 100 ? `– ${band.max}` : '+'}
                        </span>
                    </div>
                ))}
            </div>
            <p className="screening-note">
                ATS bands are advisory. The score never auto-rejects; a recruiter makes the final
                hiring decision based on the evidence.
            </p>
        </Card>
    );
};
