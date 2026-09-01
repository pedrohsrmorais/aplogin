/**
 * server.js
 * =========
 * Entry point da API eCAC Session Manager.
 */

const express   = require("express");
const apiRoutes = require("./routes/api.routes");   // routes/ na raiz

const app  = express();
const PORT = process.env.PORT || 3067;

app.use(express.json());
app.use("/api", apiRoutes);

app.get("/api/health", (_req, res) => {
  res.json({
    ok:        true,
    status:    "online",
    message:   "eCAC Session Manager online",
    timestamp: new Date().toISOString(),
  });
});

app.get("/", (_req, res) => {
  res.json({ ok: true, message: "eCAC Session Manager online" });
});

app.use((_req, res) => {
  res.status(404).json({ ok: false, error: "Rota não encontrada" });
});

app.use((err, _req, res, _next) => {
  console.error("[SERVER] Erro não tratado:", err);
  res.status(500).json({ ok: false, error: "Erro interno do servidor" });
});

app.listen(PORT, "0.0.0.0", () => {
  console.log(`[SERVER] Rodando em 0.0.0.0:${PORT}`);
  console.log(`[SERVER] Local:  http://localhost:${PORT}`);
  console.log(`[SERVER] Rede:   http://<seu-ip>:${PORT}`);
});

module.exports = app;