const { Router } = require("express");

const authMiddleware = require("../middlewares/auth.middleware");
const {
  listarSessions,
  obterSession,
  obterSessionAtiva,
  forcarRenovacao,
  verificarTodasSessions,
  keepaliveAgora,
  obterLogs,
  obterLogJob,
} = require("../controllers/login_ecac.controller");
const { handshake, protocolo } = require("../controllers/handshake.controller");
const {
  listarSessionsOps,
  obterSessionAtivaOps,
  obterSessionOps,
  importarCookies,
} = require("../controllers/sessions_ops.controller");

const router = Router();

router.use(authMiddleware);

router.post("/handshake",          handshake);
router.get("/handshake/protocolo", protocolo);

router.get("/sessions",          listarSessions);
router.get("/sessions/ativa",    obterSessionAtiva);
router.post("/sessions/verificar", verificarTodasSessions);
router.post("/sessions/keepalive", keepaliveAgora);
router.get("/sessions/:id",      obterSession);
router.post("/sessions/:id/renovar", forcarRenovacao);
router.post("/sessions/:id/cookies", importarCookies);   // renovação via ecac_launcher

router.get("/ops/sessions",          listarSessionsOps);
router.get("/ops/sessions/ativa",    obterSessionAtivaOps);
router.get("/ops/sessions/:id",      obterSessionOps);

router.get("/logs",              obterLogs);
router.get("/logs/job/:jobId",   obterLogJob);

module.exports = router;