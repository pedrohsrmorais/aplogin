/**
 * login_manual.service.js
 * =======================
 * Fila de logins MANUAIS do eCAC.
 *
 * Quando um cliente pede um certificado sem session ativa, a API cria um job:
 *   - abre uma janela de cmd (python/login_manual_job.py) que abre o Chrome;
 *   - um humano resolve o captcha e escolhe o certificado;
 *   - ao chegar em /ecac o job salva os cookies em sessions/<id>.json;
 *   - a API devolve o cookie a todos os clientes que estavam esperando.
 *
 * Só UM login roda por vez (uma porta CDP, um humano). Pedidos de outros
 * certificados entram na fila; pedidos do MESMO certificado aproveitam o job.
 *
 * Arquivos de troca com o job (python/logs/):
 *   login_manual_<job>_api.log      → a API escreve REQUEST/RESPONSE (a janela mostra)
 *   login_manual_<job>.status.json  ← o job escreve rodando/ok/falhou
 */

const fs             = require("fs");
const path           = require("path");
const { spawn }      = require("child_process");
const { randomUUID } = require("crypto");
const sessions       = require("./sessions.service");

const PYTHON_DIR   = path.resolve(__dirname, "../python");
const PYTHON_LOGS  = path.join(PYTHON_DIR, "logs");
const JOB_SCRIPT   = process.env.LOGIN_MANUAL_SCRIPT || path.join(PYTHON_DIR, "login_manual_job.py");
const PYTHON_BIN   = process.env.PYTHON_BIN || "python";

const JOB_TIMEOUT_S  = parseInt(process.env.LOGIN_MANUAL_TIMEOUT_S || "900", 10); // humano tem 15 min
const POLL_STATUS_MS = 2000;

// Login automático (standalone) fora do horário com operador: das 19h às 9h.
// AUTO_LOGIN=1 força sempre automático; AUTO_LOGIN=0 força sempre manual.
const AUTO_INICIO_H  = parseInt(process.env.AUTO_LOGIN_INICIO || "19", 10);
const AUTO_FIM_H     = parseInt(process.env.AUTO_LOGIN_FIM || "9", 10);
const AUTO_TIMEOUT_S = parseInt(process.env.LOGIN_AUTO_TIMEOUT_S || "900", 10);
// Margem para a última tentativa do standalone terminar depois do prazo
const AUTO_MARGEM_S  = 600;

/** "automatico" (standalone, sem operador) ou "manual" (operador resolve o captcha). */
function modoLogin(agora = new Date()) {
  if (process.env.AUTO_LOGIN === "1") return "automatico";
  if (process.env.AUTO_LOGIN === "0") return "manual";
  const h = agora.getHours();
  const auto = AUTO_INICIO_H > AUTO_FIM_H
    ? h >= AUTO_INICIO_H || h < AUTO_FIM_H
    : h >= AUTO_INICIO_H && h < AUTO_FIM_H;
  return auto ? "automatico" : "manual";
}

function descricaoHorario() {
  if (process.env.AUTO_LOGIN === "1") return "sempre automático (AUTO_LOGIN=1)";
  if (process.env.AUTO_LOGIN === "0") return "sempre manual (AUTO_LOGIN=0)";
  return `automático (standalone) das ${AUTO_INICIO_H}h às ${AUTO_FIM_H}h; manual (operador) no restante`;
}

fs.mkdirSync(PYTHON_LOGS, { recursive: true });

// certId → job (em fila ou rodando)
const _jobs = new Map();
const _fila = [];
let _rodando = null;

function _hora() {
  return new Date().toLocaleTimeString("pt-BR", { hour12: false });
}

/** Registra uma linha no log do job (aparece na janela do cmd) e no log da API. */
function logJob(job, linha) {
  const texto = `${_hora()} ${linha}`;
  console.log(`[LoginManual] [job=${job.id} session=${job.certId}] ${linha}`);
  try {
    fs.appendFileSync(job.apiLog, texto + "\n", "utf-8");
  } catch (e) {
    console.error("[LoginManual] Falha ao escrever log do job:", e.message);
  }
}

function _resolver(job, resultado, motivo = null) {
  job.status    = resultado;   // "ok" | "falhou" | "lotado"
  job.motivo    = motivo;
  job.fim       = Date.now();
  if (resultado === "lotado") {
    // O job já grava "indisponivel" na session; garante caso ele tenha caído antes
    const sessao = sessions.procurarSession(job.certId);
    const ind    = sessao && sessions.indisponibilidade(sessao.data);
    if (sessao && !(ind && Date.parse(ind.desde) >= job.inicio)) {
      sessions.marcarIndisponivel(sessao.caminho, sessao.data, motivo, `login ${job.modo} pela API (job ${job.id})`);
    }
    logJob(job, `[X] Certificado LOTADO — '${job.nome}' marcado como INDISPONÍVEL: ` +
                `clientes recebem "use outro certificado" por ${Math.round(sessions.LOTADO_ESPERA_S / 60)} min`);
  }
  _jobs.delete(job.certId);
  for (const aviso of job.aguardando) aviso(job);
  job.aguardando.clear();
  if (_rodando === job) _rodando = null;
  _processarFila();
}

function _iniciar(job) {
  _rodando   = job;
  job.status = "rodando";
  job.inicio = Date.now();
  job.modo   = modoLogin();
  const auto    = job.modo === "automatico";
  const timeout = auto ? AUTO_TIMEOUT_S : JOB_TIMEOUT_S;
  logJob(job, auto
    ? `» Iniciando login AUTOMÁTICO (standalone) para '${job.nome}' — fora do horário com operador`
    : `» Abrindo janela de login manual (Chrome) para '${job.nome}'`);

  let child;
  try {
    // "start" abre o job numa janela de cmd NOVA e visível (detached:true do Node
    // usa DETACHED_PROCESS no Windows = processo sem console, invisível).
    // No automático a janela abre minimizada: o standalone procura imagens na tela
    // e um cmd na frente do Chrome atrapalharia.
    const titulo  = `eCAC login ${auto ? "automatico" : "manual"} - ${job.nome} (job ${job.id})`.replace(/"/g, "'");
    const comando = `start "${titulo}" ${auto ? "/min " : ""}"${PYTHON_BIN}" "${JOB_SCRIPT}" ` +
      `--session-id ${job.certId} --job-id ${job.id} --timeout ${timeout} --modo ${job.modo}`;
    child = spawn("cmd.exe", ["/d", "/s", "/c", `"${comando}"`], {
      cwd: PYTHON_DIR, windowsHide: false, windowsVerbatimArguments: true, stdio: "ignore",
    });
  } catch (e) {
    logJob(job, `[X] Não foi possível iniciar o job: ${e.message}`);
    return _resolver(job, "falhou", `falha ao iniciar o job: ${e.message}`);
  }

  child.on("error", (e) => {
    if (job.status !== "rodando") return;
    logJob(job, `[X] Erro no processo do job: ${e.message}`);
    _resolver(job, "falhou", e.message);
  });
  child.unref();

  // O job sinaliza o resultado no status.json (a janela continua aberta depois).
  // Se em 30s nem o "rodando" apareceu, o Python não subiu.
  const semPartida = Date.now() + 30_000;
  const limite     = Date.now() + (timeout + (auto ? AUTO_MARGEM_S : 120)) * 1000;
  const timer = setInterval(() => {
    if (job.status !== "rodando") return clearInterval(timer);
    let st = null;
    try {
      st = JSON.parse(fs.readFileSync(job.statusFile, "utf-8"));
    } catch (_) { /* ainda não criado */ }

    if (st) job.statusVisto = true;
    if (st && st.status === "rodando") {
      job.etapa = st.etapa || null;
      job.url   = st.url || null;
    }

    if (st && st.status === "ok") {
      clearInterval(timer);
      _resolver(job, "ok");
    } else if (st && st.status === "lotado") {
      clearInterval(timer);
      _resolver(job, "lotado", st.motivo || "certificado lotado (eCAC 93003)");
    } else if (st && st.status === "falhou") {
      clearInterval(timer);
      _resolver(job, "falhou", st.motivo || "login não concluído");
    } else if (!job.statusVisto && Date.now() > semPartida) {
      clearInterval(timer);
      logJob(job, `[X] A janela do job não iniciou em 30s (PYTHON_BIN='${PYTHON_BIN}')`);
      _resolver(job, "falhou", "a janela de login manual não iniciou");
    } else if (Date.now() > limite) {
      clearInterval(timer);
      logJob(job, "[X] Tempo esgotado sem resposta do job");
      _resolver(job, "falhou", "tempo esgotado aguardando o login manual");
    }
  }, POLL_STATUS_MS);
}

function _processarFila() {
  if (_rodando || _fila.length === 0) return;
  _iniciar(_fila.shift());
}

/**
 * Retorna o job de login manual do certificado — cria e enfileira se não houver.
 * @returns {{job: object, novo: boolean}}
 */
function obterOuCriarJob(certId, nome) {
  const existente = _jobs.get(certId);
  if (existente) return { job: existente, novo: false };

  const id  = randomUUID().split("-")[0];
  const job = {
    id, certId, nome,
    status:     "fila",
    criado:     Date.now(),
    aguardando: new Set(),
    apiLog:     path.join(PYTHON_LOGS, `login_manual_${id}_api.log`),
    statusFile: path.join(PYTHON_LOGS, `login_manual_${id}.status.json`),
  };
  _jobs.set(certId, job);
  _fila.push(job);
  logJob(job, `+ Job criado — sem session ativa para '${nome}'`);
  if (_rodando) {
    logJob(job, `… Na fila (posição ${_fila.length}) — login de '${_rodando.nome}' em andamento`);
  }
  _processarFila();
  return { job, novo: true };
}

/**
 * Espera o job terminar por até `timeoutMs`.
 * Resolve com "ok" | "falhou" | "timeout" | "desconectou".
 */
function aguardarJob(job, timeoutMs, res) {
  return new Promise((resolve) => {
    let feito = false;
    const fim = (r) => {
      if (feito) return;
      feito = true;
      clearTimeout(t);
      job.aguardando.delete(aviso);
      res.off("close", aoFechar);
      resolve(r);
    };
    const aviso    = (j) => fim(j.status);
    // "close" da resposta antes de enviarmos = o cliente desistiu da conexão
    const aoFechar = () => { if (!res.writableFinished) fim("desconectou"); };
    const t = setTimeout(() => fim("timeout"), timeoutMs);
    job.aguardando.add(aviso);
    res.on("close", aoFechar);
  });
}

function posicaoNaFila(job) {
  if (job.status === "rodando") return 0;
  return _fila.indexOf(job) + 1;
}

function statusJob(certId) {
  const job = _jobs.get(certId);
  if (!job) return null;
  return {
    job_id: job.id, status: job.status, modo: job.modo || null,
    etapa: job.etapa || null, posicao_fila: posicaoNaFila(job),
  };
}

module.exports = {
  obterOuCriarJob, aguardarJob, logJob, posicaoNaFila, statusJob,
  modoLogin, descricaoHorario,
};
