import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 5173 and 8000 are used by another local project, so this one uses 5180 / 8010.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5180,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8010" },
  },
});
