import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Dev: the API runs on 8100 (uvicorn app.main:app); vite proxies /api to it.
export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 8101,
    strictPort: true,
    proxy: { '/api': 'http://127.0.0.1:8100', '/healthz': 'http://127.0.0.1:8100' },
  },
});
