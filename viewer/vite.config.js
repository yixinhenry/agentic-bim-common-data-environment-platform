import { resolve } from "node:path";
import { defineConfig } from "vite";


const dependencyRoot = process.env.BIM_VIEWER_NODE_MODULES;
const aliases = dependencyRoot
  ? {
      "@thatopen/fragments": resolve(dependencyRoot, "@thatopen/fragments"),
      "three": resolve(dependencyRoot, "three"),
      "web-ifc": resolve(dependencyRoot, "web-ifc"),
    }
  : {};

export default defineConfig({
  resolve: { alias: aliases },
  build: {
    target: "es2022",
    rollupOptions: { input: ["index.html", "generation.html"] },
    chunkSizeWarningLimit: 8000,
  },
});
