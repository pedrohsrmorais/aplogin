/**
 * server.js
 * =========
 * Entry point da API eCAC Session Manager.
 */

const express   = require("express");
const apiRoutes = require("./routes/api.routes");

const app  = express();
const PORT = process.env.PORT || 3067;

app.use(express.json());

// ── Health check (sem autenticação, antes das rotas da API) ──────────────────
app.get("/api/health", (_req, res) => {
  res.json({
    ok:        true,
    status:    "online",
    message:   "eCAC Session Manager online",
    timestamp: new Date().toISOString(),
  });
});

// ── Rotas da API ─────────────────────────────────────────────────────────────
app.use("/api", apiRoutes);

// ── Raiz ─────────────────────────────────────────────────────────────────────
app.get("/", (_req, res) => {
  res.json({ ok: true, message: "eCAC Session Manager online" });
});

//