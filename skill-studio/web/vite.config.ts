/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const STUDIO_BACKEND_URL = process.env.SKILL_STUDIO_BACKEND_URL || "http://127.0.0.1:8090";

export default defineConfig(({ mode }) => ({
  // Vitest 4 runs on rolldown and transforms TSX with its built-in oxc
  // pipeline; the Babel-based React plugin is only needed for app builds.
  plugins: mode === "test" ? [] : [react()],
  server: {
    proxy: {
      "/v1": STUDIO_BACKEND_URL,
      "/healthz": STUDIO_BACKEND_URL,
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
  },
}));