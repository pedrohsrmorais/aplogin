/**
 * server.js
 * =========
 * Entry point da API eCAC Session Manager.
 * Sobe o servidor Express e registra as rotas.
 */

const express = require("express");
const apiRoutes = require("./src/routes/api.routes");

const app  = express();
const PORT = process.env.PORT || 3000;

// ── Middlewares globais ───────────────────────────────────────────────────────

app.use(express.json());

// ── Rotas ─────────────────────────────────────────────────────────────────────

app.use("/api", apiRoutes);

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

app.listen(PORT, () => {
  console.log(`[SERVER] eCAC Session Manager rodando na porta ${PORT}`);
});

module.exports = app;