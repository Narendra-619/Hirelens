import React from 'react';

/**
 * HireLens mark: a lens ring with a single terracotta highlight.
 * Uses currentColor for the ring so it works on light and dark surfaces.
 */
export default function BrandMark({ size = 28, className = '', title }) {
    return (
        <svg
            width={size}
            height={size}
            viewBox="0 0 32 32"
            fill="none"
            className={className}
            role={title ? 'img' : undefined}
            aria-hidden={title ? undefined : 'true'}
        >
            {title ? <title>{title}</title> : null}
            <circle cx="15" cy="16" r="10.5" stroke="currentColor" strokeWidth="2.2" />
            <circle cx="15" cy="16" r="4.25" stroke="currentColor" strokeWidth="1.6" opacity="0.5" />
            <circle cx="24" cy="8" r="3.1" fill="var(--accent, #b5452a)" />
        </svg>
    );
}
