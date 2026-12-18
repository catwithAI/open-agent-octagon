/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => ({
  // Vitest 4 runs on rolldown and transforms TSX with its built-in oxc
  // pipeline. Loading the Babel-based React plugin there only emits
  // deprecated esbuild-option warnings, so it is limited to app builds.
  plugins: mode === "test" ? [] : [react()],
  server: {
    proxy: {
      "/api": process.env.OCTAGON_BACKEND_URL || "http://127.0.0.1:8100",
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
  },
}));