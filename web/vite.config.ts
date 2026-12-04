/// <reference types="vitest" />
import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { configDefaults } from "vitest/config";

const API = process.env.SMT_API_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  // the build id the API reports in X-SMT-Build (set by the web Dockerfile); "" = no check
  define: { "import.meta.env.VITE_BUILD_ID": JSON.stringify(process.env.VITE_BUILD_ID ?? "") },
  resolve: { alias: { "@": path.resolve(__dirname, "src") } },
  // fonts always as files: the small @fontsource subsets were inlined as data: URLs, which the
  // CSP (font-src = default-src 'self') refuses, 6 console errors on every page (04/12 audit)
  build: { assetsInlineLimit: (file: string) => (/\.(woff2?|ttf|otf)$/.test(file) ? false : undefined) },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: API, changeOrigin: false },
      "/ws": { target: API.replace(/^http/, "ws"), ws: true },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    exclude: [...configDefaults.exclude, "e2e/**"],
    css: false,
    // the page tests render whole pages: in a full parallel run (100 files) a few took 5.3 s
    // against the 5 s default and failed only there (04/12 audit); alone they take 1-2 s
    testTimeout: 20_000,
  },
});
