import { defineConfig } from "vite";

export default defineConfig({
  server: {
    // Fixed, so the address printed by ftna-start is the real one: if the port
    // is taken, Vite stops instead of moving to another.
    port: Number(process.env.FTNA_APP_PORT || 5300),
    strictPort: true,
    // The backend's port; ftna-start passes FTNA_PORT through.
    proxy: { "/api": `http://localhost:${process.env.FTNA_PORT || 8300}` },
  },
});
