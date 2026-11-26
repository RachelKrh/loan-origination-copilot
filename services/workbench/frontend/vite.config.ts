import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In development the UI runs on 5173 and forwards /api to the backend on 8100.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { '/api': 'http://localhost:8100' },
  },
})
