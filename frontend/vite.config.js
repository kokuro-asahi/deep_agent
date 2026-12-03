import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// FastAPI continues to serve the production app and the same-origin cookie API.
const backend = process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8089';

export default defineConfig({
  plugins: [react()],
  base: '/static/',
  build: { outDir: '../app/static', emptyOutDir: true },
  server: {
    proxy: Object.fromEntries(['/_ui', '/v1', '/health'].map((path) => [path, { target: backend }])),
  },
  test: {
    environment: 'jsdom',
    restoreMocks: true,
    include: ['tests/**/*.test.{js,jsx}'],
  },
});
