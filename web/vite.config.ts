import { readFileSync } from "node:fs";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The version this page was built for: the frame compares it with the server's (a page left open over an upgrade).
const version = /__version__ = "([^"]+)"/.exec(readFileSync(new URL("../illumio_ops/__init__.py", import.meta.url), "utf8"))?.[1] ?? "";

// The build lands inside the Python package so the offline bundle ships it as-is.
export default defineConfig({
  plugins: [react()],
  define: { __APP_VERSION__: JSON.stringify(version) },
  build: {
    outDir: "../illumio_ops/web/static",
    emptyOutDir: true,
    assetsDir: "assets",
    sourcemap: false,
    // Fonts stay files: the server's CSP (font-src 'self') blocks a font inlined as a data: URI.
    assetsInlineLimit: (file: string) => (file.endsWith(".woff2") ? false : undefined),
  },
});
