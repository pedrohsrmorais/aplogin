/**
 * login_ecac.controller.js
 * ========================
 * Controller responsável por:
 *   - Listar sessions disponíveis
 *   - Retornar uma session ativa (com cookies prontos)
 *   - Detectar session inativa e disparar o session_renewer.py para renová-la
 *   - Retornar status de todas as sessions
 */

const fs             = require("fs");
const path           = require("path");
const { execFile }   = require("child_process");
const { randomUUID } = require("crypto");

// ── Caminhos ──────────────────────────────────────────────────────────────────

const SESSIONS_DIR   = path.resolve(__dirname, "../sessions");
const PYTHON_DIR     = path.resolve(__dirname, "../python");
const RENEWER_SCRIPT = path.join(PYTHON_DIR, "session_renewer.py");
const CHECKER_SCRIPT = path.join(PYTHON_DIR, "session_checker.py");
const LOGS_DIR       = path.resolve(__dirname, "../logs");
const PYTHON_LOGS    = path.join(PYTHON_DIR, "logs");
const LOG_OUT        = path.join(LOGS_DIR, "api-out.log");
const LOG_ERR        = path.join(LOGS_DIR, "api-error.log");

// ── Modo de login ─────────────────────────────────────────────────────────────
// Versão inicial: login 100% MANUAL pelo painel (python/painel_sessions.py).
// O login automático (session_renewer.py → standalone_login.py) fica desligado;
// para religar, suba a API com AUTO_LOGIN=1.
const AUTO_LOGIN = process.env.AUTO_LOGIN === "1";
const MSG_LOGIN_MANUAL =
  "Login automático desativado — faça o login manual pelo painel (python/painel_sessions.py).";

// ── Diagnóstico de caminhos (aparece no console ao subir o servidor) ──────────
console.log("[Controller] SESSIONS_DIR →", SESSIONS_DIR);
console.log("[Controller] PYTHON_DIR   →", PYTHON_DIR);
console.log("[Controller] AUTO_LOGIN   →", AUTO_LOGIN ? "ligado" : "DESLIGADO (login manual)");

// ── Estado em memória para evitar disparos paralelos ─────────────────────────
// Mapeia cert_id → jobId enquanto o renewer estiver rodando para aquele cert.

const _renewingInProgress = new Map();

// ── Helpers ───────────────────────────────────────────────────────────────────

function _lerSession(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf-8"));
  } catch (e) {
    console.error(`[Controller] Erro ao ler session '${filePath}':`, e.message);
    return null;
  }
}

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

function lerUltimasLinhas(filePath, n) {
  try {
    const conteudo = fs.readFileSync(filePath, "utf-8");
    const linhas   = conteudo.split("\n").filter(Boolean);
    return linhas.slice(-n);
  } catch (e) {
    return [];
  }
}

/**
 * Dispara o session_renewer.py de forma assíncrona para um cert específico.
 * Retorna o jobId gerado, ou null se já estiver renovando.
 * @param {number|string} certId
 * @returns {string|null} jobId
 */
function _dispararRenewer(certId) {
  if (!AUTO_LOGIN) {
    console.log(`[Controller] AUTO_LOGIN desligado — renewer NÃO disparado para session ${certId}`);
    return null;
  }

  if (_renewingInProgress.get(certId)) {
    console.log(`[Controller] Renewer já em andamento para session ${certId} — ignorando disparo duplo`);
    return null;
  }

  const jobId = randomUUID().split("-")[0];
  _renewingInProgress.set(certId, jobId);
  console.log(`[Controller] Disparando session_renewer.py para session ${certId} | job=${jobId}`);

  execFile(
    "python",
    [RENEWER_SCRIPT, "--session-id", String(certId), "--job-id", jobId],
    { env: { ...process.env }, cwd: PYTHON_DIR },
    (err, stdout, stderr) => {
      _renewingInProgress.delete(certId);

      if (err) {
        console.error(`[Controller] session_renewer falhou para session ${certId} | job=${jobId}:`, err.message);
        if (stderr) console.error("[Controller] stderr:", stderr.trim());
      } else {
        console.log(`[Controller] session_renewer concluído para session ${certId} | job=${jobId}`);
        if (stdout) console.log("[Controller] stdout:", stdout.trim());
      }
    }
  );

  return jobId;
}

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
      renovando:        !!_renewingInProgress.get(data.id),
      job_id:           _renewingInProgress.get(data.id) || null,
    };
  }).filter(Boolean);

  return res.json({ ok: true, total: sessions.length, sessions });
}

function obterSession(req, res) {
  const certId   = parseInt(req.params.id, 10);
  const filePath = path.join(SESSIONS_DIR, `${certId}.json`);

  if (!fs.existsSync(filePath)) {
    return res.status(404).json({ ok: false, error: `Session '${certId}' não encontrada` });
  }

  const data = _lerSession(filePath);
  if (!data) {
    return res.status(500).json({ ok: false, error: "Erro ao ler arquivo de session" });
  }

  if (data.status === "active" && data.cookies && data.cookies.length > 0) {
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

  if (!AUTO_LOGIN) {
    return res.status(409).json({
      ok:            false,
      id:            data.id,
      nome:          data.nome,
      status:        "inactive",
      message:       `Session ${certId} inativa. ${MSG_LOGIN_MANUAL}`,
      erro_anterior: data.error_message || null,
    });
  }

  if (_renewingInProgress.get(certId)) {
    return res.status(202).json({
      ok:      false,
      status:  "renewing",
      job_id:  _renewingInProgress.get(certId),
      message: `Session ${certId} está sendo renovada. Tente novamente em alguns instantes.`,
    });
  }

  const jobId = _dispararRenewer(certId);

  return res.status(202).json({
    ok:            false,
    status:        "renewing",
    job_id:        jobId,
    message:       `Session ${certId} estava inativa. Renovação iniciada.`,
    erro_anterior: data.error_message || null,
  });
}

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

  const inativas = arquivos
    .map(_lerSession)
    .filter((d) => d && d.status !== "active");

  if (!AUTO_LOGIN) {
    return res.status(409).json({
      ok:       false,
      status:   "inactive",
      message:  `Nenhuma session ativa disponível. ${MSG_LOGIN_MANUAL}`,
      inativas: inativas.map((d) => ({ id: d.id, nome: d.nome })),
    });
  }

  const jobs = [];
  for (const data of inativas) {
    if (!_renewingInProgress.get(data.id)) {
      const jobId = _dispararRenewer(data.id);
      jobs.push({ id: data.id, job_id: jobId });
    }
  }

  return res.status(202).json({
    ok:      false,
    status:  "renewing",
    message: "Nenhuma session ativa disponível. Renovação iniciada para sessions inativas.",
    jobs,
  });
}

function forcarRenovacao(req, res) {
  const certId   = parseInt(req.params.id, 10);
  const filePath = path.join(SESSIONS_DIR, `${certId}.json`);

  if (!fs.existsSync(filePath)) {
    return res.status(404).json({ ok: false, error: `Session '${certId}' não encontrada` });
  }

  // Sem login automático, "renovar" apagaria uma sessão válida sem ter como
  // repor — então não mexe em nada e orienta o login manual.
  if (!AUTO_LOGIN) {
    return res.status(409).json({
      ok:      false,
      status:  "manual",
      message: `Nada foi alterado na session ${certId}. ${MSG_LOGIN_MANUAL}`,
    });
  }

  if (_renewingInProgress.get(certId)) {
    return res.status(202).json({
      ok:      false,
      status:  "renewing",
      job_id:  _renewingInProgress.get(certId),
      message: `Session ${certId} já está em processo de renovação.`,
    });
  }

  try {
    const data = _lerSession(filePath);
    if (data) {
      data.status        = "inactive";
      data.error_message = "Renovação forçada via API";
      fs.writeFileSync(filePath, JSON.stringify(data, null, 2), "utf-8");
    }
  } catch (e) {
    console.warn("[Controller] Não foi possível marcar session como inativa:", e.message);
  }

  const jobId = _dispararRenewer(certId);

  return res.status(202).json({
    ok:      true,
    status:  "renewing",
    job_id:  jobId,
    message: `Renovação forçada iniciada para session ${certId}.`,
  });
}

function verificarTodasSessions(req, res) {
  _dispararChecker();

  return res.status(202).json({
    ok:      true,
    message: "Verificação de todas as sessions iniciada em background.",
  });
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

function obterLogJob(req, res) {
  const { jobId } = req.params;
  const n         = parseInt(req.query.lines || "100", 10);
  const logPath   = path.join(PYTHON_LOGS, `session_renewer_${jobId}.log`);

  if (!fs.existsSync(logPath)) {
    return res.status(404).json({
      ok:    false,
      error: `Log do job '${jobId}' não encontrado. Pode ainda estar iniciando.`,
    });
  }

  return res.json({
    ok:    true,
    jobId,
    lines: lerUltimasLinhas(logPath, n),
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
  obterLogJob,
};