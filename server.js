/**
 * server.js
 * =========
 * Entry point da API eCAC Session Manager.
 * Sobe o servidor Express e registra as rotas.
 */

const express = require("express");
const apiRoutes = require("./src/routes/api.routes");

const app  = express();
const PORT = process.env.PORT || 3067;

// ── Middlewares globais ───────────────────────────────────────────────────────

app.use(express.json());

// ── Rotas ─────────────────────────────────────────────────────────────────────

app.use("/api", apiRoutes);

// ── Health check ──────────────────────────────────────────────────────────────

app.get("/api/health", (_req, res) => {
  res.json({
    ok:        true,
    status:    "online",
    message:   "eCAC Session Manager online",
    timestamp: new Date().toISOString(),
  });
});

// ── Health check raiz ─────────────────────────────────────────────────────────

app.get("/", (_req, res) => {
  res.json({ ok: true, message: "eCAC Session Manager online" });
});

// ── Handler de rota não encontrada ────────────────────────────────────────────

app.use((_req, res) => {
  res.status(404).json({ ok: false, error: "Rota não encontrada" });
});

// ── Handler de erros globais ──────────────────────────────────────────────────

app.use((err, _req, res, _next) => {
  console.error("[SERVER] Erro não tratado:", err);
  res.status(500).json({ ok: false, error: "Erro interno do servidor" });
});

// ── Start ─────────────────────────────────────────────────────────────────────

app.listen(PORT, "0.0.0.0", () => {
  console.log(`[SERVER] eCAC Session Manager rodando em 0.0.0.0:${PORT}`);
  console.log(`[SERVER] Acesso local:  http://localhost:${PORT}`);
  console.log(`[SERVER] Acesso na rede: http://<seu-ip>:${PORT}`);
});

module.exports = app;