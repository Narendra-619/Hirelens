import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// https://vitejs.dev/config/
export default defineConfig(({ command, mode }) => {
    const env = loadEnv(mode, process.cwd(), 'VITE_')
    if (command === 'build' && mode === 'production' && !String(env.VITE_API_URL || '').trim()) {
        throw new Error(
            'VITE_API_URL must be configured for production builds so candidate browsers never target 127.0.0.1:8000.'
        )
    }

    return {
        plugins: [react()],
        server: {
            port: 3000,
            // Fail instead of silently moving to another port: the backend's
            // ALLOWED_ORIGINS is configured for localhost:3000, so a fallback port
            // looks like "backend is not listening" because CORS blocks every call.
            strictPort: true,
            proxy: {
                '/api': 'http://127.0.0.1:8000',
            },
        },
    }
})
