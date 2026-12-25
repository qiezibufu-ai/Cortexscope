import { defineConfig } from 'vite';

export default defineConfig({
  base: './',
  build: {
    outDir: '../backend/web_dist',
    emptyOutDir: true,
    target: 'es2022',
    assetsInlineLimit: 8192,
  },
  server: {
    port: 5173,
    strictPort: true,
  },
});
