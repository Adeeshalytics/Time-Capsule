import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  base: "/review/",
  plugins: [react()],
  // Everything stays in separate files, because the server allows no inline scripts or styles.
  build: { assetsInlineLimit: 0 },
  server: { proxy: { "/v1": "http://127.0.0.1:8000" } },
  test: { environment: "jsdom" },
});
