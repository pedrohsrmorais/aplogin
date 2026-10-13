/**
 * sessions_ops.controller.js
 * ==========================
 * Controller READ-ONLY para sessions_operations/.
 *
 * O time consome cookies já prontos neste diretório — não há fila de login,
 * renovação forçada nem qualquer escrita nos JSONs. Tudo isso continua vivendo
 * no fluxo original (sessions/ + login_ecac.controller.js).
 *
 * Rotas registradas em api.routes.js:
 *   GET  /api/ops/sessions          → listarSessionsOps
 *   GET  /api/ops/sessions/ativa    → obterSessionAtivaOps
 *   GET  /api/ops/sessions/:id      → obterSessionOps
 */

const {
  lerSession,
  listarArquivosSessions,
  procurarSession,
  identificacao,
  sessionDisponivel,
  cookieHeader,
  SESSIONS_OPS_DIR,
} = require("../services/sessions_ops.service");

console.log("[OpsController] SESSIONS_OPS_DIR →", SESSIONS_OPS_DIR);

function _enviarSession(res, data) {
  return res.json({
    ok:            true,
    ...identificacao(data),
    status:        "active",
    logged_in_at:  data.logged_in_at,
    total_cookies: data.total_cookies,
    cookie_header: cookieHeader(data.cookies),
    cookies:       data.cookies,
  });
}

/**
 * GET /api/ops/sessions
 */
function listarSessionsOps(req, res) {
  const arquivos = listarArquivosSessions();

  if (arquivos.length === 0) {
    return res.status(404).json({
      ok:    false,
      error: "Nenhuma session encontrada em sessions_operations/. " +
             "Certifique-se de que os JSONs foram copiados/linkados para esse diretório.",
    });
  }

  const sessions = arquivos.map((filePath) => {
    const data = lerSession(filePath);
    if (!data) return null;
    return {
      ...identificacao(data),
      titular_cnpj:      data.titular_cnpj      || null,
      status:            data.status,
      logged_in_at:      data.logged_in_at,
      last_verified_at:  data.last_verified_at,
      last_used_at:      data.last_used_at,
      last_keepalive_at: data.last_keepalive_at || null,
      total_cookies:     data.total_cookies     || 0,
      error_message:     data.error_message,
    };
  }).filter(Boolean);

  return res.json({ ok: true, total: sessions.length, sessions });
}

/**
 * GET /api/ops/sessions/ativa
 * Devolve o cookie da primeira session ativa. Não inicia login — se nenhuma
 * estiver ativa, retorna 409.
 */
function obterSessionAtivaOps(req, res) {
  const arquivos = listarArquivosSessions();

  if (arquivos.length === 0) {
    return res.status(404).json({
      ok:    false,
      error: "Nenhuma session encontrada em sessions_operations/.",
    });
  }

  for (const filePath of arquivos) {
    const data = lerSession(filePath);
    if (!data) continue;
    if (sessionDisponivel(data)) return _enviarSession(res, data);
  }

  const inativas = arquivos
    .map(lerSession)
    .filter((d) => d && d.status !== "active");

  return res.status(409).json({
    ok:       false,
    status:   "inactive",
    message:  "Nenhuma session ativa disponível em sessions_operations/. " +
              "Peça o certificado desejado em GET /api/ops/sessions/:id.",
    inativas: inativas.map((d) => ({ id: d.id, nome: d.nome })),
  });
}

/**
 * GET /api/ops/sessions/:id
 * Devolve o cookie de um certificado específico. Se não estiver ativa,
 * retorna 503 — não tenta logar.
 */
function obterSessionOps(req, res) {
  const idOuNome = req.params.id;
  const sessao   = procurarSession(idOuNome);

  if (!sessao) {
    return res.status(404).json({
      ok:    false,
      error: `Session '${idOuNome}' não encontrada em sessions_operations/.`,
    });
  }

  const { data } = sessao;

  if (sessionDisponivel(data)) return _enviarSession(res, data);

  return res.status(503).json({
    ok:      false,
    ...identificacao(data),
    status:  data.status || "inactive",
    message: `Session '${data.nome}' existe em sessions_operations/ mas não está ativa. ` +
             `Aguarde o fluxo principal renová-la em sessions/.`,
  });
}

module.exports = {
  listarSessionsOps,
  obterSessionAtivaOps,
  obterSessionOps,
};