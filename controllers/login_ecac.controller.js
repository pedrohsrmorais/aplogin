/**
 * login_ecac.controller.js
 * ========================
 * Controller responsável por:
 *   - Listar sessions disponíveis
 *   - Retornar a session do certificado pedido (com cookies prontos)
 *   - Session inativa → entra na fila de login (services/login_manual.service):
 *     das 19h às 9h o standalone loga sozinho; no restante um operador loga.
 *     A requisição fica aberta até o login concluir e recebe o cookie.
 *   - Retornar status de todas as sessions
 */

const fs           = require("fs");
const path         = require("path");
const { execFile } = require("child_process");
const loginManual  = require("../services/login_manual.service");
const keepalive    = require("../services/keepalive.service");
const {
  SESSIONS_DIR,
  lerSession:             _lerSession,
  listarArquivosSessions: _listarArquivosSessions,
  procurarSession:        _procurarSession,
  sessionDisponivel:      _sessionDisponivel,
  cookieHeader:           _cookieHeader,
  identificacao,
  marcarUso,
  indisponibilidade,
  bloqueio,
  liberar,
} = require("../services/sessions.service");

// ── Caminhos ──────────────────────────────────────────────────────────────────

const PYTHON_DIR     = path.resolve(__dirname, "../python");
const CHECKER_SCRIPT = path.join(PYTHON_DIR, "session_checker.py");
const LOGS_DIR       = path.resolve(__dirname, "../logs");
const PYTHON_LOGS    = path.join(PYTHON_DIR, "logs");
const LOG_OUT        = path.join(LOGS_DIR, "api-out.log");
const LOG_ERR        = path.join(LOGS_DIR, "api-error.log");

// Quanto tempo a requisição fica aberta esperando o login concluir.
// Passou disso → 202 com o job_id; o cliente pede de novo e pega o cookie.
const AGUARDAR_LOGIN_S = parseInt(process.env.AGUARDAR_LOGIN_S || "600", 10);

console.log("[Controller] SESSIONS_DIR →", SESSIONS_DIR);
console.log("[Controller] PYTHON_DIR   →", PYTHON_DIR);
console.log("[Controller] Modo de login →", loginManual.descricaoHorario(), `| agora: ${loginManual.modoLogin()}`);
console.log("[Controller] Espera p/ login →", AGUARDAR_LOGIN_S, "s por requisição");

// ── Helpers ───────────────────────────────────────────────────────────────────

/** Marca last_used_at e envia a session com os cookies. */
function _enviarSession(res, filePath, data) {
  marcarUso(filePath, data);

  return res.json({
    ok:            true,
    ...identificacao(data),
    status:        "active",
    logged_in_at:  data.logged_in_at,
    total_cookies: data.total_cookies,
    cookie_header: _cookieHeader(data.cookies),
    cookies:       data.cookies,
  });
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

/** Certificado lotado no eCAC: o cliente deve usar outro certificado até a liberação. */
function _responderIndisponivel(res, data, ind) {
  if (ind?.restante_s) res.set("Retry-After", String(ind.restante_s));
  return res.status(503).json({
    ok:                    false,
    ...identificacao(data),
    status:                "certificado_lotado",
    indisponivel:          true,
    pular_certificado:     true,
    codigo_ecac:           "93003",
    indisponivel_desde:    ind?.desde || null,
    origem:                ind?.origem || null,
    tentar_novamente_em_s: ind?.restante_s || null,
    message:               `Certificado '${data.nome}' LOTADO no eCAC (código 93003: limite de dispositivos ` +
                           `conectados). Pule este certificado e siga para o próximo até a liberação.`,
  });
}

/**
 * Coloca o certificado na fila de login (ou reaproveita o job dele) e espera
 * concluir. Tudo que acontece com a requisição vai para a janela do job.
 */
async function _aguardarLogin(req, res, certId, filePath, data) {
  const cliente = req.ip;

  // Certificado lotado (marcado pelo painel, captura ou login anterior): responde
  // na hora, sem tentar logar, até o prazo de nova tentativa
  const bloq = bloqueio(data);
  if (bloq) return _responderIndisponivel(res, data, bloq);

  const { job } = loginManual.obterOuCriarJob(certId, data.nome);
  const fila    = loginManual.posicaoNaFila(job);

  loginManual.logJob(job,
    `→ REQUEST  ${req.method} ${req.originalUrl} | cliente ${cliente} | ` +
    `sem session ativa — aguardando login ${job.modo || loginManual.modoLogin()} (até ${AGUARDAR_LOGIN_S}s)` +
    (fila > 0 ? ` | posição na fila: ${fila}` : ""));

  const resultado = await loginManual.aguardarJob(job, AGUARDAR_LOGIN_S * 1000, res);

  if (resultado === "desconectou") {
    loginManual.logJob(job, `[X] Cliente ${cliente} desconectou antes da resposta (o login segue; ele pega o cookie ao pedir de novo)`);
    return;
  }

  if (resultado === "ok") {
    const nova = _lerSession(filePath);
    if (_sessionDisponivel(nova)) {
      _enviarSession(res, filePath, nova);
      loginManual.logJob(job,
        `← RESPONSE 200 → ${cliente} | session '${nova.nome}' ativa | ${nova.total_cookies} cookies entregues`);
      return;
    }
  }

  if (resultado === "lotado") {
    const atual = _lerSession(filePath) || data;
    _responderIndisponivel(res, atual, indisponibilidade(atual));
    loginManual.logJob(job, `← RESPONSE 503 → ${cliente} | certificado indisponível (lotado, eCAC 93003)`);
    return;
  }

  if (resultado === "timeout") {
    res.status(202).json({
      ok:           false,
      id:           data.id,
      nome:         data.nome,
      status:       "login_manual_em_andamento",
      modo:         job.modo || null,
      job_id:       job.id,
      posicao_fila: loginManual.posicaoNaFila(job),
      message:      `Login de '${data.nome}' ainda em andamento. Peça de novo em instantes.`,
    });
    loginManual.logJob(job, `← RESPONSE 202 → ${cliente} | login ainda em andamento (cliente deve pedir de novo)`);
    return;
  }

  const motivo = job.motivo || "login não concluído";
  res.status(503).json({
    ok:      false,
    id:      data.id,
    nome:    data.nome,
    status:  "login_manual_falhou",
    modo:    job.modo || null,
    job_id:  job.id,
    message: `Não foi possível obter a session de '${data.nome}': ${motivo}`,
  });
  loginManual.logJob(job, `← RESPONSE 503 → ${cliente} | ${motivo}`);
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
      ...identificacao(data),
      titular_cnpj:     data.titular_cnpj || null,
      status:           data.status,
      logged_in_at:     data.logged_in_at,
      last_verified_at: data.last_verified_at,
      last_used_at:     data.last_used_at,
      last_keepalive_at: data.last_keepalive_at || null,
      total_cookies:    data.total_cookies || 0,
      error_message:    data.error_message,
      indisponivel:     indisponibilidade(data),
      login_manual:     loginManual.statusJob(data.id),
    };
  }).filter(Boolean);

  return res.json({ ok: true, total: sessions.length, modo_login_agora: loginManual.modoLogin(), sessions });
}

async function obterSession(req, res) {
  const idOuNome = req.params.id;
  const sessao   = _procurarSession(idOuNome);

  if (!sessao) {
    return res.status(404).json({ ok: false, error: `Session '${idOuNome}' não encontrada` });
  }

  const { caminho: filePath, data } = sessao;

  // 1. Tem session disponível → devolve o cookie na hora
  if (_sessionDisponivel(data)) {
    return _enviarSession(res, filePath, data);
  }

  // 2. Sem session → fila de login (automático ou manual, pelo horário)
  return _aguardarLogin(req, res, data.id, filePath, data);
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

    if (_sessionDisponivel(data)) {
      return _enviarSession(res, filePath, data);
    }
  }

  // Sem certificado definido não dá para saber qual login abrir: o cliente
  // deve pedir GET /api/sessions/:id, que inicia o login daquele certificado.
  const inativas = arquivos
    .map(_lerSession)
    .filter((d) => d && d.status !== "active");

  return res.status(409).json({
    ok:       false,
    status:   "inactive",
    message:  "Nenhuma session ativa disponível. Peça o certificado desejado em " +
              "GET /api/sessions/:id para iniciar o login dele.",
    inativas: inativas.map((d) => ({ id: d.id, nome: d.nome })),
  });
}

function forcarRenovacao(req, res) {
  const sessao = _procurarSession(req.params.id);
  if (!sessao) {
    return res.status(404).json({ ok: false, error: `Session '${req.params.id}' não encontrada` });
  }
  const { caminho, data } = sessao;
  const certId = data.id;

  // A session atual NÃO é invalidada — continua servindo até os cookies novos
  // chegarem. Renovação pedida explicitamente = liberar e tentar de novo mesmo se lotado.
  if (liberar(caminho, data)) {
    console.log(`[Controller] Session ${certId} liberada da indisponibilidade (renovação forçada por ${req.ip})`);
  }
  const { job } = loginManual.obterOuCriarJob(certId, data.nome || `Session ${certId}`);
  loginManual.logJob(job, `→ REQUEST  ${req.method} ${req.originalUrl} | cliente ${req.ip} | renovação forçada`);
  loginManual.logJob(job, `← RESPONSE 202 → ${req.ip} | login iniciado (job ${job.id})`);
  return res.status(202).json({
    ok:           true,
    status:       "login_manual_em_andamento",
    modo:         job.modo || loginManual.modoLogin(),
    job_id:       job.id,
    posicao_fila: loginManual.posicaoNaFila(job),
    message:      `Login iniciado para session ${certId}. ` +
                  `Peça GET /api/sessions/${certId} para receber o cookie quando concluir.`,
  });
}

function verificarTodasSessions(req, res) {
  _dispararChecker();

  return res.status(202).json({
    ok:      true,
    message: "Verificação de todas as sessions iniciada em background.",
  });
}

/** F5 agora em todas as sessions ativas (o mesmo do ciclo de 5 min) e devolve o resultado. */
async function keepaliveAgora(req, res) {
  const resumo = await keepalive.rodada();
  if (resumo === null) {
    return res.status(409).json({ ok: false, ocupado: true, message: "Já há uma verificação em andamento." });
  }
  return res.json({ ok: true, verificadas: resumo.length, resultado: resumo.map((s) => ({
    id: s.id, nome: s.nome, resultado: s.resultado, via: s.via || null, detalhe: s.detalhe || null,
  })) });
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
  const logPath   = [
    `login_manual_${jobId}.log`,
    `login_manual_${jobId}_api.log`,
    `session_renewer_${jobId}.log`,
  ].map((f) => path.join(PYTHON_LOGS, f)).find((p) => fs.existsSync(p));

  if (!logPath) {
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
  keepaliveAgora,
  obterLogs,
  obterLogJob,
};
