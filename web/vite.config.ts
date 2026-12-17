import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` serves the app and forwards /api (HTTP and WebSocket) to the backend.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", ws: true },
    },
  },
});
