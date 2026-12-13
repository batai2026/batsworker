import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Standalone test config (kept separate from vite.config.ts so the production `vite build` is
// untouched). Reused by later frontend phases — add new `*.test.tsx` files under src/.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: [
        "src/**/*.test.{ts,tsx}",
        "src/**/types.ts",
        "src/**/*.d.ts",
        "src/main.tsx",
        "src/vite-env.d.ts",
      ],
      reporter: ["text", "html"],
      thresholds: {
        // Floor enforced by `vitest run --coverage` (npm test), pinned by
        // tests/test_gui_coverage_gate.py — lowering these is a deliberate decision that must
        // update that test too (same pattern as the Python gate in tests/test_coverage_gate.py).
        // Baseline measured 2026-12-12 on the whole suite (243 tests):
        //   lines 33.82, statements 32.16, functions 24.68, branches 26.39.
        // Thresholds sit 2-5pts under the baseline to absorb noise; raising is encouraged.
        statements: 28,
        branches: 20,
        functions: 20,
        lines: 30,
      },
    },
  },
});
