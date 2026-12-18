import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    port: 5190,
    strictPort: true,
    // the staged engine bundle and Rust build output are huge; never watch them
    watch: { ignored: ["**/src-tauri/**"] },
  },
});
