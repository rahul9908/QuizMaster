import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Dev server only: forwards /api to a backend you run yourself (compose no longer publishes 8000).
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': process.env.API_PROXY_TARGET || 'http://localhost:8000' } },
});
