/**
 * api.routes.js
 * =============
 * Define todas as rotas da API eCAC Session Manager.
 * Todas as rotas são protegidas pelo authMiddleware.
 *
 * Rotas disponíveis:
 *   GET  /api/sessions              → lista status de todas as sessions
 *   GET  /api/sessions/ativa        → retorna a primeira session ativa (auto-balanceamento)
 *   GET  /api/sessions/:id          → retorna session específica (renova se inativa)
 *   POST /api/sessions/:id/renovar  → força renovação de uma session
 *   POST /api/sessions/verificar    → dispara checker em todas as sessions
 */

const { Router } = require("express");
const authMiddleware = require("../middlewares/auth.middleware");
const {
  listarSessions,
  obterSession,
  obterSessionAtiva,
  forcarRenovacao,
  verificarTodasSessions,
} = require("../controllers/login_ecac.controller");

const router = Router();

// Aplica autenticação em todas as rotas deste router
router.use(authMiddleware);

// ── Rotas ─────────────────────────────────────────────────────────────────────

// IMPORTANTE: rotas estáticas antes das dinâmicas (:id) para evitar conflito

/** Lista status de todas as sessions (sem cookies) */
router.get("/sessions", listarSessions);

/** Retorna primeira session ativa disponível */
router.get("/sessions/ativa", obterSessionAtiva);

/** Dispara verificação de todas as sessions via session_checker.py */
router.post("/sessions/verificar", verificarTodasSessions);

/** Retorna session por ID — dispara renewer se inativa */
router.get("/sessions/:id", obterSession);

/** Força renovação de uma session específica */
router.post("/sessions/:id/renovar", forcarRenovacao);

module.exports = router;