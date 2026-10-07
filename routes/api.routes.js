/**
 * api.routes.js
 * =============
 * Rotas da API eCAC Session Manager.
 */

const { Router } = require("express");
const authMiddleware = require("../middlewares/auth.middleware");
const {
  listarSessions,
  obterSession,
  obterSessionAtiva,
  forcarRenovacao,
  verificarTodasSessions,
  obterLogs,
} = require("../controllers/login_ecac.controller");

const router = Router();

router.use(authMiddleware);

router.get("/sessions",              listarSessions);
router.get("/sessions/ativa",        obterSessionAtiva);
router.post("/sessions/verificar",   verificarTodasSessions);
router.get("/sessions/:id",          obterSession);
router.post("/sessions/:id/renovar", forcarRenovacao);
router.get("/logs", obterLogs);

module.exports = router;