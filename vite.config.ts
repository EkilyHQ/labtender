import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import { staticBindings } from "./occtBindings";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  plugins: [
    tailwindcss(),
    vue(),
    {
      name: "occt-static-bindings",
      enforce: "pre",
      load(id) {
        if (!id.endsWith("/occt-import-js/dist/occt-import-js.js?url")) return;
        const source = staticBindings(readFileSync(id.split("?")[0], "utf8"));
        if (this.meta.watchMode) return;
        const ref = this.emitFile({
          type: "asset",
          name: "occt-import-js.js",
          source,
        });
        return "export default import.meta.ROLLUP_FILE_URL_" + ref;
      },
    },
  ],
  build: { rollupOptions: { input: ["index.html", "manage.html"] } },
  server: { proxy: { "/api": "http://127.0.0.1:8080" } },
});
