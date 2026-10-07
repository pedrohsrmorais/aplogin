/**
 * login_ecac.controller.js
 * ========================
 * Controller responsável por:
 *   - Listar sessions disponíveis
 *   - Retornar uma session ativa (com cookies prontos)
 *   - Detectar session inativa e disparar o session_renewer.py para renová-la
 *   - Retornar status de todas as sessions
 */

const fs           = require("fs");
const path         = require("path");
const { execFile } = require("child_process");

// ── Caminhos ──────────────────────────────────────────────────────────────────

const SESSIONS_DIR   = path.resolve(__dirname, "../sessions");
const PYTHON_DIR     = path.resolve(__dirname, "../python");
const RENEWER_SCRIPT = path.join(PYTHON_DIR, "session_renewer.py");
const CHECKER_SCRIPT = path.join(PYTHON_DIR, "session_checker.py");

// ── Diagnóstico de caminhos (aparece no console ao subir o servidor) ──────────
console.log("[Controller] SESSIONS_DIR →", SESSIONS_DIR);
console.log("[Controller] PYTHON_DIR   →", PYTHON_DIR);

// ── Estado em memória para evitar disparos paralelos ─────────────────────────
// Mapeia cert_id → true enquanto o renewer estiver rodando para aquele cert.

const _renewingInProgress = new Map();

// ── Helpers ───────────────────────────────────────────────────────────────────

/**
 * Lê e retorna o JSON de uma session. Retorna null em caso de erro.
 * @param {string} filePath
 * @returns {object|null}
 */
function _lerSession(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf-8"));
  } catch (e) {
    console.error(`[Controller] Erro ao ler session '${filePath}':`, e.message);
    return null;
  }
}

/**
 * Retorna todos os arquivos .json de sessions/, ordenados por nome.
 * @returns {string[]} Lista de caminhos absolutos
 */
function _listarArquivosSessions() {
  if (!fs.existsSync(SESSIONS_DIR)) {
    console.warn("[Controller] Diretório sessions/ não encontrado:", SESSIONS_DIR);
    return [];
  }
  return fs
    .readdirSync(SESSIONS_DIR)
    .filter((f) => f.endsWith(".json"))
    .sort()
    .map((f) => path.join(SESSIONS_DIR, f));
}

/**
 * Dispara o session_renewer.py de forma assíncrona para um cert específico.
 * Usa um arquivo de session temporário isolado para não bloquear outros certs.
 * @param {number|string} certId - ID do certificado a renovar
 */
function _dispararRenewer(certId) {
  if (_renewingInProgress.get(certId)) {
    console.log(`[Controller] Renewer já em andamento para session ${certId} — ignorando disparo duplo`);
    return;
  }

  _renewingInProgress.set(certId, true);
  console.log(`[Controller] Disparando session_renewer.py para session ${certId}...`);

  // Passa a variável de ambiente SESSION_ID para que o renewer
  // processe apenas aquela session específica
  const env = {
    ...process.env,
    SESSION_ID: String(certId),
  };

  execFile(
    "python",
    [RENEWER_SCRIPT, "--session-id", String(certId)],
    { env, cwd: PYTHON_DIR },
    (err, stdout, stderr) => {
      _renewingInProgress.delete(certId);

      if (err) {
        console.error(`[Controller] session_renewer falhou para session ${certId}:`, err.message);
        if (stderr) console.error("[Controller] stderr:", stderr.trim());
      } else {
        console.log(`[Controller] session_renewer concluído para session ${certId}`);
        if (stdout) console.log("[Controller] stdout:", stdout.trim());
      }
    }
  );
}

/**
 * Dispara o session_checker.py de forma assíncrona.
 * Útil para re-verificar todas as sessions sem bloquear a requisição.
 */
function _dispararChecker() {
  console.log("[Controller] Disparando session_checker.py...");
  execFile(
    "python",
    [CHECKER_SCRIPT],
    { cwd: PYTHON_DIR },
    (err, stdout, stderr) => {
      if (err) {
        console.error("[Controller] session_checker falhou:", err.message);
        if (stderr) console.error("[Controller] stderr:", stderr.trim());
      } else {
        console.log("[Controller] session_checker concluído");
        if (stdout) console.log("[Controller] stdout:", stdout.trim());
      }
    }
  );
}

// ── Controllers ───────────────────────────────────────────────────────────────

/**
 * GET /api/sessions
 * -----------------
 * Retorna o status de todas as sessions (sem expor os cookies).
 */
function listarSessions(req, res) {
  const arquivos = _listarArquivosSessions();

  if (arquivos.length === 0) {
    return res.status(404).json({
      ok: false,
      error: "Nenhuma session encontrada. Execute session_init.py primeiro.",
    });
  }

  const sessions = arquivos.map((filePath) => {
    const data = _lerSession(filePath);
    if (!data) return null;

    return {
      id:               data.id,
      nome:             data.nome,
      status:           data.status,
      logged_in_at:     data.logged_in_at,
      last_verified_at: data.last_verified_at,
      last_used_at:     data.last_used_at,
      total_cookies:    data.total_cookies || 0,
      error_message:    data.error_message,
      renovando:        _renewingInProgress.get(data.id) || false,
    };
  }).filter(Boolean);

  return res.json({ ok: true, total: sessions.length, sessions });
}

/**
 * GET /api/sessions/:id
 * ----------------------
 * Retorna uma session específica pelo ID.
 * - Se ativa  → devolve os cookies prontos para uso
 * - Se inativa → dispara o renewer e responde 202 (renovação em andamento)
 * - Se renovando → responde 202 (aguardar)
 */
function obterSession(req, res) {
  const certId   = parseInt(req.params.id, 10);
  const filePath = path.join(SESSIONS_DIR, `${certId}.json`);

  if (!fs.existsSync(filePath)) {
    return res.status(404).json({
      ok: false,
      error: `Session '${certId}' não encontrada`,
    });
  }

  const data = _lerSession(filePath);
  if (!data) {
    return res.status(500).json({
      ok: false,
      error: "Erro ao ler arquivo de session",
    });
  }

  // Session ativa → retorna cookies
  if (data.status === "active" && data.cookies && data.cookies.length > 0) {
    // Atualiza last_used_at sem bloquear a resposta
    try {
      data.last_used_at = new Date().toISOString();
      fs.writeFileSync(filePath, JSON.stringify(data, null, 2), "utf-8");
    } catch (e) {
      console.warn("[Controller] Não foi possível atualizar last_used_at:", e.message);
    }

    return res.json({
      ok:            true,
      id:            data.id,
      nome:          data.nome,
      status:        "active",
      logged_in_at:  data.logged_in_at,
      total_cookies: data.total_cookies,
      cookies:       data.cookies,
    });
  }

  // Já está renovando → informa o cliente para aguardar
  if (_renewingInProgress.get(certId)) {
    return res.status(202).json({
      ok:      false,
      status:  "renewing",
      message: `Session ${certId} está sendo renovada. Tente novamente em alguns instantes.`,
    });
  }

  // Inativa → dispara o renewer e responde 202
  _dispararRenewer(certId);

  return res.status(202).json({
    ok:      false,
    status:  "renewing",
    message: `Session ${certId} estava inativa. Renovação iniciada. Tente novamente em alguns instantes.`,
    erro_anterior: data.error_message || null,
  });
}

/**
 * GET /api/sessions/ativa
 * ------------------------
 * Retorna a primeira session ativa disponível (balanceamento simples).
 * Útil quando o cliente não precisa de um cert específico.
 */
function obterSessionAtiva(req, res) {
  const arquivos = _listarArquivosSessions();

  if (arquivos.length === 0) {
    return res.status(404).json({
      ok: false,
      error: "Nenhuma session encontrada. Execute session_init.py primeiro.",
    });
  }

  for (const filePath of arquivos) {
    const data = _lerSession(filePath);
    if (!data) continue;

    if (data.status === "active" && data.cookies && data.cookies.length > 0) {
      // Atualiza last_used_at
      try {
        data.last_used_at = new Date().toISOString();
        fs.writeFileSync(filePath, JSON.stringify(data, null, 2), "utf-8");
      } catch (e) {
        console.warn("[Controller] Não foi possível atualizar last_used_at:", e.message);
      }

      return res.json({
        ok:            true,
        id:            data.id,
        nome:          data.nome,
        status:        "active",
        logged_in_at:  data.logged_in_at,
        total_cookies: data.total_cookies,
        cookies:       data.cookies,
      });
    }
  }

  // Nenhuma ativa → dispara renewer para todas inativas e retorna 202
  const inativas = arquivos
    .map(_lerSession)
    .filter((d) => d && d.status !== "active");

  for (const data of inativas) {
    if (!_renewingInProgress.get(data.id)) {
      _dispararRenewer(data.id);
    }
  }

  return res.status(202).json({
    ok:      false,
    status:  "renewing",
    message: "Nenhuma session ativa disponível. Renovação iniciada para sessions inativas.",
    sessions_em_renovacao: inativas.map((d) => d.id),
  });
}

/**
 * POST /api/sessions/:id/renovar
 * --------------------------------
 * Força a renovação de uma session específica (mesmo que esteja ativa).
 */
function forcarRenovacao(req, res) {
  const certId   = parseInt(req.params.id, 10);
  const filePath = path.join(SESSIONS_DIR, `${certId}.json`);

  if (!fs.existsSync(filePath)) {
    return res.status(404).json({
      ok: false,
      error: `Session '${certId}' não encontrada`,
    });
  }

  if (_renewingInProgress.get(certId)) {
    return res.status(202).json({
      ok:      false,
      status:  "renewing",
      message: `Session ${certId} já está em processo de renovação.`,
    });
  }

  // Marca a session como inativa antes de renovar
  try {
    const data = _lerSession(filePath);
    if (data) {
      data.status = "inactive";
      data.error_message = "Renovação forçada via API";
      fs.writeFileSync(filePath, JSON.stringify(data, null, 2), "utf-8");
    }
  } catch (e) {
    console.warn("[Controller] Não foi possível marcar session como inativa:", e.message);
  }

  _dispararRenewer(certId);

  return res.status(202).json({
    ok:      true,
    status:  "renewing",
    message: `Renovação forçada iniciada para session ${certId}.`,
  });
}

/**
 * POST /api/sessions/verificar
 * -----------------------------
 * Dispara o session_checker.py para re-verificar todas as sessions.
 */
function verificarTodasSessions(req, res) {
  _dispararChecker();

  return res.status(202).json({
    ok:      true,
    message: "Verificação de todas as sessions iniciada em background.",
  });
}

const LOGS_DIR     = path.resolve(__dirname, "../logs");
const LOG_OUT      = path.join(LOGS_DIR, "api-out.log");
const LOG_ERR      = path.join(LOGS_DIR, "api-error.log");

function lerUltimasLinhas(filePath, n) {
  try {
    const conteudo = fs.readFileSync(filePath, "utf-8");
    const linhas   = conteudo.split("\n").filter(Boolean);
    return linhas.slice(-n);
  } catch (e) {
    return [];
  }
}

function obterLogs(req, res) {
  const n = parseInt(req.query.lines || "50", 10);

  return res.json({
    ok:    true,
    lines: n,
    out:   lerUltimasLinhas(LOG_OUT, n),
    error: lerUltimasLinhas(LOG_ERR, n),
  });
}

// ── Exports ───────────────────────────────────────────────────────────────────

module.exports = {
  listarSessions,
  obterSession,
  obterSessionAtiva,
  forcarRenovacao,
  verificarTodasSessions,
  obterLogs, 
};