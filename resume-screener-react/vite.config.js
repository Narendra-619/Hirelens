import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vitejs.dev/config/
export default defineConfig({
    plugins: [react()],
    server: {
        port: 3000,
        // Fail instead of silently moving to another port: the backend's
        // ALLOWED_ORIGINS is configured for localhost:3000, so a fallback port
        // looks like "backend is not listening" because CORS blocks every call.
        strictPort: true,
        proxy: {
            '/api': 'http://127.0.0.1:8000'
        }
    }
})
