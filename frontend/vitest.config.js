import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Component/unit tests run under jsdom.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.{js,jsx}", "src/**/__tests__/**/*.test.{js,jsx}"],
  },
});
