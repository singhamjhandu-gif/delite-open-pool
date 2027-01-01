import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// One public port: the browser calls /api on the frontend and Vite forwards it to FastAPI.
const server = {
  host: true,
  port: 5173,
  strictPort: true,
  allowedHosts: ['.app.github.dev'],
  proxy: { '/api': 'http://127.0.0.1:8000', '/health': 'http://127.0.0.1:8000' },
}

export default defineConfig({ plugins: [react()], server, preview: server })
