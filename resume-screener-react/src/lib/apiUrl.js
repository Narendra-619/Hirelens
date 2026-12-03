// Single source of truth for the backend origin. In development the fallback
// points at the local uvicorn server; a production bundle without
// VITE_API_URL would otherwise call localhost from the candidate's browser.
const configuredUrl = import.meta.env.VITE_API_URL;

if (import.meta.env.PROD && !configuredUrl) {
    console.error(
        'VITE_API_URL is not set. Production builds must configure the public API URL; ' +
            'falling back to http://127.0.0.1:8000 is not reachable for users.'
    );
}

export const API_URL = (configuredUrl || 'http://127.0.0.1:8000').replace(/\/$/, '');
