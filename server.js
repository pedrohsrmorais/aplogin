const express = require("express");
const apiRoutes = require("./routes/api.routes");
const logMiddleware = require("./middlewares/log.middleware");

const app = express();
const PORT = process.env.PORT || 3067;

app.use(express.json());
app.use(logMiddleware);

app.get("/api/health", (_req, res) => {
  res.json({
    ok:        true,
    status:    "online",
    message:   "eCAC Session Manager online",
    timestamp: new Date().toISOString(),
  });
});

app.use("/api", apiRoutes);

app.get("/", (_req, res) => {
  res.json({ ok: true, message: "eCAC Session Manager online" });
});

app.use((_req, res) => {
  res.status(404).json({ ok: false, error: "Rota nao encontrada" });
});

app.use((err, _req, res, _next) => {
  console.error("[SERVER] Erro nao tratado:", err);
  res.status(500).json({ ok: false, error: "Erro interno do servidor" });
});

app.listen(PORT, "0.0.0.0", () => {
  console.log("[SERVER] Rodando em 0.0.0.0:" + PORT);
  console.log("[SERVER] Local:  http://localhost:" + PORT);
  console.log("[SERVER] Rede:   http://192.168.4.175:" + PORT);
  require("./services/keepalive.service").iniciar();
});

module.exports = app;