import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// `npm run dev` serves the UI on :5173 and forwards API and websocket calls to the
// local gateway (docker compose, port 8080), the same paths the cloud Gateway uses.
const target = 'http://localhost:8080'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': target,
      '/admin': target,
      '/ws': { target, ws: true },
    },
  },
})
