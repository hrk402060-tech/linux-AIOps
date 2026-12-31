import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react()],
  publicDir: false,
  build: {
    rollupOptions: {
      input: 'management.html',
      output: { manualChunks: { react: ['react', 'react-dom'] } },
    },
    chunkSizeWarningLimit: 1000,
  },
});
