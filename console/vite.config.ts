import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { viteStaticCopy } from "vite-plugin-static-copy";

// Cesium loads its workers, imagery and widget styles at runtime from a base
// URL, so they are copied next to the bundle instead of being bundled.
const cesium = "node_modules/cesium/Build/Cesium";

export default defineConfig({
  plugins: [
    react(),
    viteStaticCopy({
      targets: ["Workers", "ThirdParty", "Assets", "Widgets"].map((dir) => ({
        src: `${cesium}/${dir}`,
        dest: "cesium",
      })),
    }),
  ],
  server: {
    port: 5173,
    proxy: { "/v1": { target: process.env.KEPLER_API ?? "http://localhost:8080", changeOrigin: true } },
  },
});
