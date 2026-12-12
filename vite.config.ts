import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
export default defineConfig({
  plugins: [vue()],
  build: { rollupOptions: { input: ["index.html", "manage.html"] } },
  server: { proxy: { "/api": "http://127.0.0.1:8080" } },
});
