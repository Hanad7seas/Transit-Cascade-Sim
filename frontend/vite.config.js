import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend base URL can be overridden at build time with VITE_API_BASE.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
  },
});
