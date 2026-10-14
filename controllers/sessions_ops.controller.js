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
 *
 * NOVA ROTA (escrita, não ops):
 *   POST /api/sessions/:id/cookies  → importarCookies
 *   Recebe cookies capturados pelo ecac_launcher (renovação local pelo usuário)
 *   e os salva em sessions/ marcando status como "active".
 */

const fs   = require("fs");
const path = require("path");

const {
  lerSession,
  listarArquivosSessions,
  procurarSession,
  identificacao,
  sessionDisponivel,
  cookieHeader,
  SESSIONS_OPS_DIR,
} = require("../services/sessions_ops.service");

// Diretório de escrita (sessions/, não o ops/ read-only)
const SESSIONS_DIR = path.join(__dirname, "../sessions");

console.log("[OpsController] SESSIONS_OPS_DIR →", SESSIONS_OPS_DIR);
console.log("[OpsController] SESSIONS_DIR      →", SESSIONS_DIR);

// ─────────────────────────────────────────────────────────────────────────────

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

// ─────────────────────────────────────────────────────────────────────────────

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

// ─────────────────────────────────────────────────────────────────────────────

/**
 * POST /api/sessions/:id/cookies
 * ================================
 * Recebe cookies capturados localmente pelo ecac_launcher (fluxo de renovação
 * manual pelo usuário) e os persiste em sessions/<id>.json, marcando a sessão
 * como "active".
 *
 * Body esperado:
 *   { "cookies": [ { nome, valor, dominio, path, http_only, secure, samesite, expira }, … ] }
 *
 * Resposta de sucesso (200):
 *   { ok, session_id, nome, total_cookies, logged_in_at }
 *
 * ATENÇÃO: escreve em sessions/ (não em sessions_operations/, que é read-only).
 */
function importarCookies(req, res) {
  const { id }      = req.params;
  const { cookies } = req.body || {};

  // ── Validação ──────────────────────────────────────────────────────────────
  if (!Array.isArray(cookies) || cookies.length === 0) {
    return res.status(400).json({
      ok:    false,
      error: "Campo 'cookies' ausente ou vazio.",
    });
  }

  // Valida estrutura mínima de pelo menos um cookie
  const primeiro = cookies[0];
  if (!primeiro.nome || primeiro.valor === undefined) {
    return res.status(400).json({
      ok:    false,
      error: "Cookies com formato inválido. Esperado: { nome, valor, dominio, path, … }",
    });
  }

  // ── Lê a session existente ─────────────────────────────────────────────────
  const sessionPath = path.join(SESSIONS_DIR, `${id}.json`);

  if (!fs.existsSync(sessionPath)) {
    return res.status(404).json({
      ok:    false,
      error: `Session ${id} não encontrada em sessions/.`,
    });
  }

  let session;
  try {
    session = JSON.parse(fs.readFileSync(sessionPath, "utf8"));
  } catch (e) {
    return res.status(500).json({
      ok:    false,
      error: `Erro ao ler session ${id}: ${e.message}`,
    });
  }

  // ── Atualiza e salva ───────────────────────────────────────────────────────
  const agora = new Date().toISOString();

  session.cookies        = cookies;
  session.total_cookies  = cookies.length;
  session.status         = "active";
  session.logged_in_at   = agora;
  session.last_used_at   = agora;
  session.error_message  = null;

  // Registra que a renovação foi feita pelo launcher (auditoria)
  session.renovado_pelo_launcher = agora;

  const tmp = sessionPath + ".tmp";
  try {
    fs.writeFileSync(tmp, JSON.stringify(session, null, 2), "utf8");
    fs.renameSync(tmp, sessionPath);  // escrita atômica: API nunca lê pela metade
  } catch (e) {
    try { fs.unlinkSync(tmp); } catch (_) {}
    return res.status(500).json({
      ok:    false,
      error: `Erro ao salvar session ${id}: ${e.message}`,
    });
  }

  console.log(
    `[importarCookies] Session ${id} (${session.nome}) renovada via launcher` +
    ` — ${cookies.length} cookies — ${agora}`
  );

  return res.json({
    ok:           true,
    session_id:   id,
    nome:         session.nome,
    total_cookies: cookies.length,
    logged_in_at:  agora,
  });
}

// ─────────────────────────────────────────────────────────────────────────────

module.exports = {
  listarSessionsOps,
  obterSessionAtivaOps,
  obterSessionOps,
  importarCookies,
};