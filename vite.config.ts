import { defineConfig } from "vite";

export default defineConfig({
  root: ".",
  server: {
    host: "127.0.0.1",
    port: 5174,
    strictPort: true,
    proxy: {
      "/api": "http://127.0.0.1:10010",
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
