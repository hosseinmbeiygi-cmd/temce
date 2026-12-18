import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "node:path";
import { fileURLToPath } from "node:url";

const configDirectory = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/__tests__/setup.ts"],
    css: true,
    // Windows CI/dev environments can leave Vitest's default fork workers
    // alive after jsdom teardown. Threads with one bounded worker keep the
    // suite deterministic and avoid orphaned Node processes.
    pool: "threads",
    maxWorkers: 1,
    fileParallelism: false,
  },
  resolve: {
    alias: {
      "@": path.resolve(configDirectory, "./src"),
    },
  },
});
