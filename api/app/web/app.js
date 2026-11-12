/* Interface web do aplogin (Receita). Mesmas operações do app desktop, pelas rotas /api/...
   A sessão é um cookie (HttpOnly) criado em /web/entrar com o SECRET_LOGIN. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const digitos = (v) => String(v ?? "").replace(/\D/g, "");
const INTERVALO = 2000;

const E = {                       // estado da página
  usuario: null, pagina: "sessoes", sub: "painel",
  sessions: [], espelho: [], espelhoTs: 0, espelhoSujo: true, selCnpj: new Set(),
  minhas: {}, consultandoFila: false, rpa: null, rpaCfgCarregada: false, execucoes: [],
  eventos: [], evSeq: 0, logs: [], logSeq: 0, resultados: [], consultandoRpa: false,
  selRes: new Set(), diarios: [], diario: null, entradas: [], selEnt: new Set(),
};

// ── API ──────────────────────────────────────────────────────────────────────
async function api(metodo, caminho, corpo, params) {
  const url = new URL("/api" + caminho, location.origin);
  for (const [k, v] of Object.entries(params || {})) if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
  const r = await fetch(url, {
    method: metodo, credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Web": "1" },
    body: corpo === undefined ? undefined : JSON.stringify(corpo),
  });
  if (r.status === 401) { mostrarEntrada("Sua sessão expirou. Entre de novo."); throw new Error("não autenticado"); }
  let dados = {};
  try { dados = await r.json(); } catch { /* sem corpo */ }
  if (!r.ok) {
    let erro = dados.error || dados.detail || `HTTP ${r.status}`;
    if (Array.isArray(erro)) erro = erro.map((e) => `${(e.loc || []).join(".")}: ${e.msg}`).join("; ");
    throw new Error(erro);
  }
  return dados;
}

function status(texto) { $("#status").textContent = texto; }
function fmtData(iso, soHora) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const p = (n) => String(n).padStart(2, "0");
  const h = `${p(d.getHours())}:${p(d.getMinutes())}`;
  return soHora ? h : `${p(d.getDate())}/${p(d.getMonth() + 1)} ${h}`;
}
function duracao(ini, fim) {
  if (!ini) return "";
  const s = Math.max(0, Math.round(((fim ? new Date(fim) : new Date()) - new Date(ini)) / 1000));
  return s >= 3600 ? `${Math.floor(s / 3600)}h${String(Math.floor(s % 3600 / 60)).padStart(2, "0")}m`
                   : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}
function norm(t) { return String(t ?? "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/\s+/g, " ").trim(); }

// ── Entrada ──────────────────────────────────────────────────────────────────
function saudacao(nome) {
  const h = new Date().getHours();
  return `${h < 12 ? "Bom dia" : h < 18 ? "Boa tarde" : "Boa noite"}, ${nome}!`;
}
function mostrarEntrada(msg) {
  E.usuario = null;
  $("#entrada").classList.remove("escondido");
  $("#entrar-erro").textContent = msg || "";
  $("#entrar-nome").value = localStorage.getItem("receita_nome") || "";
  ($("#entrar-nome").value ? $("#entrar-secret") : $("#entrar-nome")).focus();
}
async function entrou(nome) {
  E.usuario = nome;
  localStorage.setItem("receita_nome", nome);
  $("#entrada").classList.add("escondido");
  $("#saudacao").textContent = saudacao(nome);
  conferirApi();
  mostrar(E.pagina);
}
$("#form-entrar").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("#entrar-erro").textContent = "";
  try {
    const r = await fetch("/web/entrar", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ nome: $("#entrar-nome").value, secret: $("#entrar-secret").value }) });
    const d = await r.json().catch(() => ({}));
    $("#entrar-secret").value = "";
    if (!r.ok) { $("#entrar-erro").textContent = d.error || d.detail || `Erro ${r.status}`; return; }
    entrou(d.nome);
  } catch (e) { $("#entrar-erro").textContent = `Sem conexão com a API: ${e.message}`; }
});
$("#btn-secret").addEventListener("click", async () => {
  if (!confirm("Sair e entrar com outro nome/secret?")) return;
  await fetch("/web/sair", { method: "POST" });
  mostrarEntrada();
});
async function conferirApi() {
  try {
    const r = await (await fetch("/api/health")).json();
    $("#api-info").textContent = `API ${location.host}\n✓ versão ${r.versao}`;
  } catch { $("#api-info").textContent = "API fora do ar"; }
}

// ── Navegação ────────────────────────────────────────────────────────────────
function mostrar(pagina) {
  E.pagina = pagina;
  $$(".lateral a").forEach((a) => a.classList.toggle("ativo", a.dataset.pagina === pagina));
  $$(".pagina").forEach((p) => p.classList.toggle("ativa", p.id === "pg-" + pagina));
  if (!E.usuario) return;
  if (pagina === "sessoes") carregarSessoes();
  if (pagina === "cnpjs" && (E.espelhoSujo || Date.now() - E.espelhoTs > 60000)) carregarEspelho();
  if (pagina === "fila" || pagina === "procurar") tickFila();
  if (pagina === "rpa") { mostrarSub(E.sub); tickRpa(); carregarExecucoes(); }
}
$$(".lateral a").forEach((a) => a.addEventListener("click", () => mostrar(a.dataset.pagina)));

// ── Sessões ──────────────────────────────────────────────────────────────────
const ROTULO_SESSAO = { active: "● Ativa", inactive: "● Inativa", sem_login: "○ Sem login" };
async function carregarSessoes() {
  status("Buscando sessões...");
  try {
    E.sessions = (await api("GET", "/sessions")).sessions;
    renderSessoes();
    status(`${E.sessions.filter((s) => s.ativa).length}/${E.sessions.length} sessões ativas · atualizado ${fmtData(new Date().toISOString(), true)}`);
  } catch (e) { status(`Erro ao buscar sessões: ${e.message}`); }
}
function renderSessoes() {
  $("#lista-sessoes").innerHTML = E.sessions.map((s) => {
    const c = s.certificado;
    return `<div class="card">
      <span class="st-${esc(s.status)}">${esc(ROTULO_SESSAO[s.status] || s.status)}</span>
      <div><b>${esc(c.id)}. ${esc(c.nome)}</b><div class="fraco">${esc(c.razao_social)} · ${esc(c.cnpj)}</div></div>
      <div class="datas">Login: ${esc(fmtData(s.logged_in_at) || "—")}<br>Verificada: ${esc(fmtData(s.last_check_at) || "—")}<br>
        CNPJs recebidos: ${esc(s.total_recebidas || 0)}</div>
      <button class="btn" data-verificar="${esc(c.id)}" ${s.status === "sem_login" ? "disabled" : ""}>Verificar</button>
      ${!s.ativa && s.motivo ? `<div class="motivo ${s.status === "sem_login" ? "fraco" : "t-ruim"}">${esc(s.motivo)}</div>` : ""}
    </div>`;
  }).join("");
}
$("#lista-sessoes").addEventListener("click", async (ev) => {
  const id = ev.target.dataset.verificar;
  if (!id) return;
  ev.target.disabled = true;
  status("A API está abrindo a página com a sessão...");
  try {
    const r = await api("POST", `/sessions/${id}/status`);
    status(`'${r.certificado.nome}': ${r.ativa ? `ATIVA — ${r.total_recebidas} CNPJs em Recebidas` : `INATIVA — ${r.motivo}`}`);
  } catch (e) { status(`Erro: ${e.message}`); }
  carregarSessoes();
});
$("#btn-sessoes-atualizar").addEventListener("click", carregarSessoes);
$("#btn-verificar-todas").addEventListener("click", async (ev) => {
  ev.target.disabled = true;
  status("A API está verificando todas as sessões (pode levar um minuto)...");
  try { E.sessions = (await api("POST", "/sessions/status")).sessions; renderSessoes(); status("Verificação concluída."); }
  catch (e) { status(`Erro: ${e.message}`); }
  ev.target.disabled = false;
});

// ── CNPJs (espelho) ──────────────────────────────────────────────────────────
async function carregarEspelho() {
  $("#espelho-info").textContent = "Carregando o espelho da API...";
  try {
    E.espelho = (await api("GET", "/cnpjs")).cnpjs;
    E.espelhoTs = Date.now(); E.espelhoSujo = false;
    renderEspelho();
  } catch (e) { $("#espelho-info").textContent = `Erro: ${e.message}`; }
}
function filtrarEspelho(q) {
  q = (q || "").trim();
  if (!q) return E.espelho;
  const d = digitos(q), t = norm(q);
  if (d.length >= 3 && d.length >= q.replace(/\s/g, "").length * 0.6) return E.espelho.filter((e) => e.digitos.includes(d));
  return E.espelho.filter((e) => norm(e.nome).includes(t) ||
    e.certificados.some((x) => norm(x.empresa).includes(t) || norm(x.certificado.nome).includes(t)));
}
function renderEspelho() {
  const linhas = filtrarEspelho($("#busca-cnpj").value);
  const html = [];
  for (const e of linhas) {
    const marcado = E.selCnpj.has(e.digitos) ? "checked" : "";
    const sel = `<td><input type="checkbox" data-doc="${esc(e.digitos)}" ${marcado}></td>`;
    if (!e.certificados.length) {
      html.push(`<tr class="t-ruim">${sel}<td>${esc(e.documento)}</td><td>${esc(e.nome || "—")}</td>
        <td>não encontrado${e.sessoes_inativas?.length ? " (sessões inativas na busca)" : ""}</td><td></td><td></td><td></td>
        <td>${esc(fmtData(e.consultado_em))}</td></tr>`);
      continue;
    }
    for (const x of e.certificados) {
      const cls = x.situacao?.toLowerCase() === "ativa" && x.sessao_ativa ? "t-ok" : "t-neutro";
      html.push(`<tr class="${cls}">${sel}<td>${esc(e.documento)}</td><td>${esc(x.empresa || "—")}</td>
        <td>${esc(x.certificado.nome)}${x.sessao_ativa ? "" : " (sessão inativa)"}</td><td>${esc(x.validade)}</td>
        <td>${esc(x.situacao)}</td><td>${esc(fmtData(x.lido_em))}</td><td>${esc(fmtData(e.consultado_em))}</td></tr>`);
    }
  }
  $("#tab-cnpjs tbody").innerHTML = html.join("");
  const achados = E.espelho.filter((e) => e.encontrado).length;
  $("#espelho-info").textContent = ($("#busca-cnpj").value.trim()
    ? `${linhas.length} de ${E.espelho.length} documentos` : `${E.espelho.length} documentos · ${achados} em algum certificado`)
    + ` · espelho de ${fmtData(new Date().toISOString(), true)}` + (E.selCnpj.size ? ` · ${E.selCnpj.size} selecionado(s)` : "");
}
let filtroTimer;
$("#busca-cnpj").addEventListener("input", () => { clearTimeout(filtroTimer); filtroTimer = setTimeout(renderEspelho, 250); });
$("#btn-espelho-atualizar").addEventListener("click", carregarEspelho);
$("#tab-cnpjs").addEventListener("change", (ev) => {
  const d = ev.target.dataset.doc;
  if (!d) return;
  ev.target.checked ? E.selCnpj.add(d) : E.selCnpj.delete(d);
  $$(`#tab-cnpjs input[data-doc="${d}"]`).forEach((c) => (c.checked = ev.target.checked));
});
$("#sel-todos-cnpjs").addEventListener("change", (ev) => {
  for (const e of filtrarEspelho($("#busca-cnpj").value)) ev.target.checked ? E.selCnpj.add(e.digitos) : E.selCnpj.delete(e.digitos);
  renderEspelho();
});
$("#btn-reprocurar").addEventListener("click", () => {
  if (!E.selCnpj.size) return status("Marque uma ou mais linhas na aba CNPJs.");
  enviarJobs([...E.selCnpj], true);
  E.selCnpj.clear(); $("#sel-todos-cnpjs").checked = false;
});
$("#btn-buscar-todos").addEventListener("click", async () => {
  if (!E.sessions.length) await carregarSessoes();
  abrirModal("Buscar todos os CNPJs", `
    <p class="fraco">A API entra em cada certificado marcado e lê a aba Recebidas inteira (todos os CNPJs/CPFs,
      validade e situação). O resultado vai para a aba CNPJs. Cada certificado vira um job na Fila.</p>
    <label><input type="checkbox" id="m-todas" checked> <b>Buscar de todas as sessões</b></label>
    <div class="modal-lista">${E.sessions.map((s) => {
      const tem = s.status !== "sem_login";
      return `<label class="${tem ? "" : "fraco"}"><input type="checkbox" class="m-cert" value="${esc(s.certificado.id)}"
        ${tem ? "checked" : ""} disabled data-tem="${tem ? 1 : 0}"> ${esc(s.certificado.id)}. ${esc(s.certificado.nome)} —
        ${s.ativa ? "ativa" : tem ? "inativa" : "sem login"}</label>`; }).join("")}</div>
    <div class="erro" id="m-erro"></div>
    <div class="barra"><button class="btn verde" id="m-ok">Buscar</button></div>`);
  $("#m-todas").addEventListener("change", (ev) => $$(".m-cert").forEach((c) => {
    const tem = c.dataset.tem === "1";
    if (ev.target.checked) { c.checked = tem; c.disabled = true; } else { c.disabled = !tem; }
  }));
  $("#m-ok").addEventListener("click", async () => {
    const ids = $$(".m-cert").filter((c) => c.checked).map((c) => c.value);
    if (!ids.length) { $("#m-erro").textContent = "Marque pelo menos um certificado com login."; return; }
    try {
      const r = await api("POST", "/leituras", { sessoes: ids, cliente: `${E.usuario} (web)` });
      for (const j of [...r.criados, ...r.reaproveitados]) E.minhas[j.id] = j;
      fecharModal();
      status(`${r.criados.length} leitura(s) de certificado na fila — acompanhe na Fila; a aba CNPJs atualiza quando terminar.`);
      mostrar("fila");
    } catch (e) { $("#m-erro").textContent = e.message; }
  });
});

// ── Procurar ─────────────────────────────────────────────────────────────────
const RE_DOC = /\d{2}\.?\d{3}\.?\d{3}\/?\d{4}-?\d{2}|\d{3}\.?\d{3}\.?\d{3}-?\d{2}/g;
function extrairDocumentos(texto) {
  const vistos = new Set(), docs = [];
  for (const m of String(texto || "").match(RE_DOC) || []) {
    const d = digitos(m);
    if ((d.length === 11 || d.length === 14) && !vistos.has(d)) { vistos.add(d); docs.push(d); }
  }
  return docs;
}
function contarDocs() {
  const n = extrairDocumentos($("#texto-busca").value).length;
  $("#docs-info").textContent = n ? `${n} documento(s) reconhecido(s).` : "Nenhum documento reconhecido.";
  return n;
}
$("#texto-busca").addEventListener("input", contarDocs);
$("#arquivo-busca").addEventListener("change", async (ev) => {
  const arq = ev.target.files[0];
  if (!arq) return;
  $("#texto-busca").value += "\n" + await arq.text();
  ev.target.value = "";
  contarDocs();
});
$("#btn-enfileirar").addEventListener("click", () => {
  const docs = extrairDocumentos($("#texto-busca").value);
  if (!docs.length) return status("Nenhum CNPJ/CPF reconhecido no texto.");
  enviarJobs(docs, $("#forcar").checked, true);
});
$("#btn-limpar-minhas").addEventListener("click", () => {
  for (const [id, j] of Object.entries(E.minhas)) if (!["fila", "rodando"].includes(j.status)) delete E.minhas[id];
  renderMinhas();
});
async function enviarJobs(docs, forcar, limparTexto) {
  status(`Colocando ${docs.length} documento(s) na fila...`);
  try {
    const r = await api("POST", "/cnpj/jobs", { cnpjs: docs, forcar, cliente: `${E.usuario} (web)` });
    for (const j of [...r.criados, ...r.reaproveitados]) E.minhas[j.id] = j;
    if (limparTexto) { $("#texto-busca").value = ""; contarDocs(); }
    status(`${r.criados.length} na fila` + (r.reaproveitados.length ? `, ${r.reaproveitados.length} já estavam` : "")
      + (r.invalidos.length ? `, ${r.invalidos.length} inválido(s)` : "") + ". Resultados em Procurar; fila geral em Fila.");
    mostrar("procurar");
  } catch (e) { status(`Erro ao colocar na fila: ${e.message}`); }
}
function rotuloJob(j) {
  if (j.status === "fila") return [`Na fila (#${j.posicao || "?"})`, "t-neutro"];
  if (j.status === "rodando") return [`${j.tipo === "leitura" ? "Lendo" : "Buscando"}… ${j.etapa || ""}`, "t-rodando"];
  if (j.status === "erro") return ["Erro", "t-ruim"];
  const r = j.resultado || {};
  if (j.tipo === "leitura") return r.ativa ? [`✓ ${r.total_recebidas || 0} CNPJs lidos`, "t-ok"]
    : [`✗ ${r.status_sessao === "sem_login" ? "Sem login" : "Sessão inativa"}`, "t-ruim"];
  if (r.encontrado) return [`✓ Encontrado${r.completo ? "" : " (parcial)"}`, "t-ok"];
  return [`✗ Não encontrado${r.completo ? "" : " (parcial)"}`, "t-ruim"];
}
function renderMinhas() {
  $("#tab-minhas tbody").innerHTML = Object.values(E.minhas).filter((j) => j.tipo !== "leitura").map((j) => {
    const [st, cls] = rotuloJob(j);
    const res = j.resultado?.resultados || [];
    const p = res[0] || {};
    return `<tr class="${cls}"><td>${esc(j.documento)}</td><td>${esc(st)}</td>
      <td>${esc(res.map((x) => x.certificado.nome).join(", ") || (j.status === "ok" ? "—" : ""))}</td>
      <td>${esc(p.empresa)}</td><td>${esc(p.validade)}</td><td>${esc(p.situacao)}</td><td>${esc(fmtData(j.terminado_em))}</td></tr>`;
  }).join("");
}

// ── Fila ─────────────────────────────────────────────────────────────────────
async function tickFila() {
  if (!E.usuario || E.consultandoFila) return;
  const pendentes = Object.entries(E.minhas).filter(([, j]) => ["fila", "rodando"].includes(j.status)).map(([id]) => id);
  if (E.pagina !== "fila" && !pendentes.length) return;
  E.consultandoFila = true;
  try {
    const geral = E.pagina === "fila" ? await api("GET", "/cnpj/jobs", undefined, { limite: 500 }) : null;
    const minhas = pendentes.length ? await api("GET", "/cnpj/jobs", undefined, { ids: pendentes.slice(0, 150).join(",") }) : null;
    if (geral) renderFila(geral);
    let mudou = false;
    for (const fonte of [minhas, geral]) for (const j of fonte?.jobs || []) {
      if (!E.minhas[j.id]) continue;
      if (["fila", "rodando"].includes(E.minhas[j.id].status) && ["ok", "erro"].includes(j.status)) E.espelhoSujo = true;
      E.minhas[j.id] = j; mudou = true;
    }
    if (mudou) {
      renderMinhas();
      const restam = Object.values(E.minhas).some((j) => ["fila", "rodando"].includes(j.status));
      if (!restam && E.espelhoSujo && E.pagina === "cnpjs") carregarEspelho();
    }
  } catch (e) { $("#fila-info").textContent = `Erro ao consultar a fila: ${e.message}`; }
  E.consultandoFila = false;
}
function renderFila(d) {
  const c = d.contagem;
  $("#fila-info").textContent = `Na fila: ${c.fila} · Rodando: ${c.rodando} · Concluídos: ${c.ok} · Erros: ${c.erro} · ${d.workers} buscas ao mesmo tempo`;
  $("#badge-fila").textContent = c.fila + c.rodando || "";
  $("#tab-fila tbody").innerHTML = d.jobs.map((j) => {
    const [st, cls] = rotuloJob(j);
    const res = j.erro || (j.resultado?.mensagem || "");
    return `<tr class="${cls}"><td>${esc(j.posicao || "")}</td><td>${esc(j.documento)}</td><td>${esc(st)}</td>
      <td>${j.forcar ? "sim" : "não"}</td><td>${esc(j.cliente || "—")}</td><td>${esc(fmtData(j.criado_em, true))}</td>
      <td>${j.duracao_s != null ? esc(j.duracao_s) + "s" : ""}</td><td>${esc(res)}</td></tr>`;
  }).join("");
}
$("#btn-limpar-concluidos").addEventListener("click", async () => {
  try { const r = await api("DELETE", "/cnpj/jobs/concluidos"); status(`${r.removidos} job(s) concluído(s) removidos.`); tickFila(); }
  catch (e) { status(`Erro: ${e.message}`); }
});

// ── RPA Proc ─────────────────────────────────────────────────────────────────
const ROT_EXEC = { concluida: "concluída", interrompida: "interrompida", erro: "erro", rodando: "rodando" };
const FASES = ["Em Análise", "Expirada", "Cancelada", "Ativa"];
function resumoContagem(e) {
  const k = e.contagem || {};
  const ja = k.cnpj_ja_existe ? ` · CNPJ já existia ${k.cnpj_ja_existe}` : "";
  return e.modo === "producao" ? `gravados ${k.gravados || 0} · iguais ${k.igual || 0} · validados ${k.validados || 0}` + ja
    : `inseriria ${k.inseriria || 0} · atualizaria ${k.atualizaria || 0} · igual ${k.igual || 0}` + (k.sem_comparacao ? ` · sem comparação ${k.sem_comparacao}` : "") + ja;
}
function mostrarSub(nome) {
  E.sub = nome;
  $$("#rpa-subabas button").forEach((b) => b.classList.toggle("ativo", b.dataset.sub === nome));
  $$("#pg-rpa .sub").forEach((s) => s.classList.toggle("ativa", s.id === "sub-" + nome));
  if (nome === "execucoes") carregarExecucoes();
  if (nome === "resultados" && !$("#res-exec").value && E.execucoes[0]) carregarResultados(E.execucoes[0].id);
  if (nome === "desfazer") carregarDiarios();
  if (nome === "logs") tickRpa();
}
$$("#rpa-subabas button").forEach((b) => b.addEventListener("click", () => mostrarSub(b.dataset.sub)));

async function tickRpa() {
  if (!E.usuario || E.pagina !== "rpa" || E.consultandoRpa) return;
  E.consultandoRpa = true;
  try {
    const st = await api("GET", "/rpa-proc/status");
    const antes = E.rpa;
    E.rpa = st;
    renderRpaStatus(st);
    if (!E.rpaCfgCarregada) preencherConfig();
    const ev = await api("GET", "/rpa-proc/eventos", undefined, { desde: E.evSeq, limite: 2000 });
    if (ev.eventos.length) { E.eventos = E.eventos.concat(ev.eventos).slice(-5000); E.evSeq = ev.eventos.at(-1).seq; renderEventos(); }
    if (E.sub === "logs") {
      const lg = await api("GET", "/logs", undefined, { desde: E.logSeq, limite: 3000 });
      atualizarModulos(lg.modulos || []);
      if (lg.logs.length) { E.logs = E.logs.concat(lg.logs).slice(-10000); E.logSeq = lg.logs.at(-1).seq; renderLogs(); }
      else if (lg.ultimo < E.logSeq) E.logSeq = 0;
    }
    const rodando = st.rodando;
    if (!!rodando !== !!antes?.rodando || (rodando && Date.now() - (E.ultimaLista || 0) > 6000)) {
      E.ultimaLista = Date.now();
      carregarExecucoes();
      if (rodando && $("#res-exec").value === rodando.id && E.sub === "resultados") carregarResultados(rodando.id);
    }
  } catch (e) { $("#rpa-estado").textContent = `Erro ao falar com a API: ${e.message}`; }
  E.consultandoRpa = false;
}

function renderRpaStatus(st) {
  const cfg = st.config, ex = st.rodando, modo = cfg.modo === "producao" ? "PRODUÇÃO" : "SIMULAÇÃO";
  const pill = $("#rpa-pill");
  pill.textContent = `${cfg.ligado ? "LIGADO" : "DESLIGADO"} · ${modo}`;
  pill.style.background = cfg.ligado ? (cfg.modo === "producao" ? "var(--verde)" : "var(--azul)") : "var(--cinza)";
  let t;
  if (ex) {
    const a = ex.atual || {}, k = ex.contagem;
    t = `▶ RODANDO execução ${ex.id} (${ex.origem}, ${ex.modo})\nCertificado: ${a.certificado || "—"}   Fase: ${a.fase || "—"}\n`
      + `Item: ${a.item || "—"}\nProcessados ${k.processados} · já em dia ${k.pulados_cache} · ${resumoContagem(ex)} · erros ${k.erros}  (${duracao(ex.inicio)})`;
  } else {
    const u = st.ultima_execucao;
    t = "Ocioso.";
    if (u) t += `\nÚltima: ${u.id} — ${ROT_EXEC[u.status] || u.status} em ${fmtData(u.fim)} (${u.contagem.processados} processados · ${resumoContagem(u)} · ${u.contagem.erros} erros)`;
    t += st.proxima_execucao ? `\nPróxima execução agendada: ${fmtData(st.proxima_execucao)}` : "\nAgendamento desligado (use 'RPA ligado' ou 'Executar agora').";
  }
  $("#rpa-estado").textContent = t;
  const banco = { postgres: "Postgres (DB_*)", supabase_rest: "Supabase REST", memoria: "memória (teste)" }[st.banco] || "NÃO configurado — só simulação sem comparar";
  $("#rpa-infra").textContent = `Banco: ${banco}\nOCR (PDF escaneado): ${st.ocr_versao || "indisponível"}\n`
    + `Janela ${cfg.janela_inicio}–${cfg.janela_fim} (${st.janela_aberta ? "aberta" : "fechada"} agora) · intervalo ${cfg.intervalo_min} min\n`
    + textoAplogs(st.aplogs);
}

function textoAplogs(a) {
  if (!a || !a.ativo) return "aplogs: desligada (APLOGS_URL e APLOGS_KEY no .env da API)";
  if (a.conectado === false) return `aplogs: SEM CONEXÃO com ${a.url} (tentando de novo)`;
  return `aplogs: ${a.conectado ? "conectada" : "conectando"} — ${a.url}`;
}

function preencherConfig() {
  const st = E.rpa;
  if (!st) return;
  const c = st.config;
  $("#cfg-ligado").checked = c.ligado;
  setModo(c.modo, false);
  $("#cfg-validar").checked = c.validar_em_analise;
  $("#cfg-validar").disabled = c.modo !== "producao";
  $("#cfg-ini").value = c.janela_inicio; $("#cfg-fim").value = c.janela_fim;
  $("#cfg-intervalo").value = c.intervalo_min; $("#cfg-origem").value = c.origem || "";
  $("#cfg-proteger").checked = c.proteger_servicos !== false;
  $("#cfg-apenas-novos").checked = !!c.apenas_novos;
  $("#cfg-fases").innerHTML = FASES.map((f) => `<label><input type="checkbox" value="${esc(f)}" ${c.fases.includes(f) ? "checked" : ""}> ${esc(f)}</label>`).join("");
  $("#cfg-certs").innerHTML = st.certificados.map((x) => `<label><input type="checkbox" value="${esc(x.id)}" ${c.certificados.includes(x.id) ? "checked" : ""}> ${esc(x.id)}. ${esc(x.nome)}</label>`).join("");
  E.rpaCfgCarregada = true;
}
function setModo(modo, confirmar) {
  if (modo === "producao" && confirmar && !confirm("Em Produção o RPA GRAVA na tabela cnpj_certificados do banco.\n\nConfirmar a troca? (só vale depois de 'Salvar configuração')")) modo = "simulacao";
  $$("#cfg-modo button").forEach((b) => b.classList.toggle("ativo", b.dataset.modo === modo));
  $("#cfg-modo").dataset.valor = modo;
  $("#cfg-validar").disabled = modo !== "producao";
  if (modo !== "producao") $("#cfg-validar").checked = false;
}
$$("#cfg-modo button").forEach((b) => b.addEventListener("click", () => setModo(b.dataset.modo, true)));
$("#btn-cfg-desfazer").addEventListener("click", preencherConfig);
$("#btn-cfg-salvar").addEventListener("click", async () => {
  const cfg = {
    ligado: $("#cfg-ligado").checked, modo: $("#cfg-modo").dataset.valor || "simulacao",
    validar_em_analise: $("#cfg-validar").checked,
    janela_inicio: $("#cfg-ini").value.trim() || "00:00", janela_fim: $("#cfg-fim").value.trim() || "08:00",
    intervalo_min: parseInt($("#cfg-intervalo").value, 10) || 60,
    fases: $$("#cfg-fases input").filter((c) => c.checked).map((c) => c.value),
    certificados: $$("#cfg-certs input").filter((c) => c.checked).map((c) => +c.value),
    proteger_servicos: $("#cfg-proteger").checked, apenas_novos: $("#cfg-apenas-novos").checked, origem: $("#cfg-origem").value.trim() || null,
    usuario: `${E.usuario} (web)`,
  };
  const avisos = [];
  if (cfg.modo === "producao" && cfg.ligado) avisos.push("o RPA vai GRAVAR no banco sozinho, dentro da janela de horário");
  if (cfg.validar_em_analise) avisos.push("vai clicar em VALIDAR no portal nas procurações 'Em Análise' (só CNPJ)");
  if (avisos.length && !confirm("Atenção:\n- " + avisos.join("\n- ") + "\n\nSalvar mesmo assim?")) return;
  try {
    const r = await api("PUT", "/rpa-proc/config", cfg);
    E.rpa.config = r.config; preencherConfig(); status("Configuração do RPA Proc salva."); tickRpa();
  } catch (e) { alert(`Configuração não salva: ${e.message}`); }
});
$("#btn-rpa-executar").addEventListener("click", async () => {
  const reproc = $("#rpa-reprocessar").checked;
  const modo = E.rpa?.config.modo === "producao" ? "PRODUÇÃO (grava no banco)" : "SIMULAÇÃO (não grava)";
  if (!confirm(`Executar o RPA Proc agora em ${modo}${reproc ? " reprocessando tudo" : ""}?\n\nUsa a configuração SALVA (fases e certificados).`)) return;
  try {
    const r = await api("POST", "/rpa-proc/executar", { reprocessar: reproc, usuario: `${E.usuario} (web)` });
    status(`Execução ${r.execucao.id} iniciada — acompanhe em Eventos.`);
    mostrarSub("eventos"); $("#ev-exec").value = ""; tickRpa();
  } catch (e) { alert(e.message); }
});
$("#btn-rpa-parar").addEventListener("click", async () => {
  if (!E.rpa?.rodando) return status("Nenhuma execução do RPA Proc rodando.");
  if (!confirm("Parar a execução atual do RPA Proc (no próximo item)?")) return;
  try { await api("POST", "/rpa-proc/parar"); status("Parada pedida."); } catch (e) { status(`Erro: ${e.message}`); }
});
$("#btn-rpa-limpar-cache").addEventListener("click", async () => {
  if (!confirm("Esquecer o que a simulação já processou? A próxima simulação processa todas as procurações de novo.")) return;
  try { const r = await api("DELETE", "/rpa-proc/cache", undefined, { modo: "simulacao" }); status(`${r.removidos} item(ns) esquecidos.`); }
  catch (e) { status(`Erro: ${e.message}`); }
});

async function carregarExecucoes() {
  try {
    E.execucoes = (await api("GET", "/rpa-proc/execucoes", undefined, { limite: 100 })).execucoes;
  } catch { return; }
  $("#tab-exec tbody").innerHTML = E.execucoes.map((e) => {
    const k = e.contagem, cls = { concluida: "t-ok", erro: "t-ruim", interrompida: "t-aviso", rodando: "t-rodando" }[e.status] || "";
    return `<tr class="${cls}" data-exec="${esc(e.id)}"><td>${esc(e.id)}</td><td>${esc(fmtData(e.inicio))}</td><td>${esc(duracao(e.inicio, e.fim))}</td>
      <td>${esc(e.origem)}</td><td>${e.modo === "producao" ? "produção" : "simulação"}</td><td>${esc(ROT_EXEC[e.status] || e.status)}</td>
      <td>${e.certificados.length}</td><td>${k.processados}</td><td>${k.pulados_cache}</td><td>${esc(resumoContagem(e))}</td>
      <td>${k.erros}</td><td>${esc(e.motivo || "")}</td></tr>`;
  }).join("");
  const opcoes = (sel, todas) => {
    const atual = sel.value;
    sel.innerHTML = (todas ? '<option value="">Todas</option>' : "") + E.execucoes.map((e) => `<option>${esc(e.id)}</option>`).join("");
    sel.value = atual;
  };
  opcoes($("#ev-exec"), true); opcoes($("#res-exec"), false);
}
$("#tab-exec").classList.add("clicavel");
$("#tab-exec").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr[data-exec]");
  if (!tr) return;
  carregarResultados(tr.dataset.exec); mostrarSub("resultados");
});

function renderEventos() {
  const ex = $("#ev-exec").value, nv = $("#ev-nivel").value, q = $("#ev-busca").value.trim().toLowerCase();
  const cls = { acao: "t-acao", simulacao: "t-simulacao", aviso: "t-aviso", erro: "t-ruim" };
  const rot = { acao: "AÇÃO", simulacao: "SIMULAÇÃO", aviso: "AVISO", erro: "ERRO", info: "info" };
  $("#tab-ev tbody").innerHTML = E.eventos.filter((e) => (!ex || e.execucao === ex) && (!nv || e.nivel === nv)
      && (!q || JSON.stringify(e).toLowerCase().includes(q)))
    .map((e) => `<tr class="${cls[e.nivel] || "t-neutro"}"><td>${esc(fmtData(e.ts))}</td><td>${esc(rot[e.nivel] || e.nivel)}</td>
      <td>${esc(e.execucao)}</td><td>${esc(e.certificado)}</td><td>${esc(e.fase)}</td><td>${esc(e.documento)}</td><td>${esc(e.mensagem)}</td></tr>`).join("");
  if ($("#ev-seguir").checked) $("#wrap-ev").scrollTop = $("#wrap-ev").scrollHeight;
}
["#ev-exec", "#ev-nivel"].forEach((s) => $(s).addEventListener("change", renderEventos));
$("#ev-busca").addEventListener("input", renderEventos);

async function carregarResultados(id) {
  if (!id) return;
  $("#res-exec").value = id;
  const outra = E.resultadosDe !== id;
  try { E.resultados = (await api("GET", `/rpa-proc/execucoes/${encodeURIComponent(id)}/resultados`)).resultados; }
  catch (e) { $("#res-info").textContent = `Erro: ${e.message}`; return; }
  if (outra) { E.selRes = new Set(); E.resultadosDe = id; }
  const simulacao = E.resultados.length > 0 && E.resultados.every((r) => r.modo === "simulacao");
  $("#btn-res-gravar").disabled = !simulacao;
  const acoes = {};
  $("#tab-res tbody").innerHTML = E.resultados.map((r, i) => {
    acoes[r.acao] = (acoes[r.acao] || 0) + 1;
    const l = r.linha || {}, inc = ["Extração incompleta", "Extração parcial via texto"].includes((r.situacao_servicos || "").trim());
    const serv = l.todos_servicos ? "Todos os serviços" : inc ? r.situacao_servicos : `${(l.servicos || []).length} serviço(s) · faltam ${(l.servicos_faltantes || []).length}`;
    let acao = r.texto_banco ? r.texto_banco : r.sem_mudanca ? "igual ao banco (nada gravado)" : r.modo === "producao"
      ? (r.gravado ? "GRAVADO" : `FALHOU: ${r.erro}`) + ({ inserir: " (linha nova)", atualizar: ` (mudou ${Object.keys(r.diferencas || {}).join(", ")})`, igual: " (já estava igual)" }[r.acao] || "")
      : ({ inserir: "inseriria (linha nova)", atualizar: `atualizaria ${Object.keys(r.diferencas || {}).join(", ")}`, igual: "igual ao banco", sem_banco: "gravaria (sem banco p/ comparar)" }[r.acao] || r.acao);
    if (r.protegido) acao += " · serviços preservados";
    if (r.aplicado?.ok) acao = `✓ GRAVADO à mão por ${r.aplicado.por || "?"} (${fmtData(r.aplicado.ts)}) · ` + acao;
    const cls = r.erro ? "t-ruim" : (r.acao === "igual" || r.gravado || r.sem_mudanca || r.aplicado?.ok) ? "t-ok" : r.acao === "atualizar" ? "t-aviso" : "t-simulacao";
    const marca = simulacao ? `<input type="checkbox" data-idx="${r.idx}" ${E.selRes.has(r.idx) ? "checked" : ""}>` : "";
    return `<tr class="${cls}" data-i="${i}"><td>${marca}</td><td>${esc(r.certificado)}</td><td>${esc(r.fase)}</td><td>${esc(r.documento)}</td><td>${esc(r.nome)}</td>
      <td>${esc(r.validade)}</td><td>${esc(serv)}</td><td>${esc(r.data_procuracao)}</td><td>${esc(acao)}</td><td>${esc(r.metodo)}</td></tr>`;
  }).join("");
  $("#res-info").textContent = `${E.resultados.length} procuração(ões) · ` + Object.entries(acoes).map(([k, v]) => `${k}: ${v}`).join(" · ")
    + (E.selRes.size ? ` · ${E.selRes.size} selecionado(s)` : "");
}
$("#tab-res").classList.add("clicavel");
$("#res-exec").addEventListener("change", (ev) => carregarResultados(ev.target.value));
$("#btn-res-atualizar").addEventListener("click", () => carregarResultados($("#res-exec").value));
$("#tab-res").addEventListener("click", (ev) => {
  if (ev.target.dataset.idx !== undefined) {
    const idx = +ev.target.dataset.idx;
    ev.target.checked ? E.selRes.add(idx) : E.selRes.delete(idx);
    $("#res-info").textContent = $("#res-info").textContent.replace(/ · \d+ selecionado\(s\)$/, "") + (E.selRes.size ? ` · ${E.selRes.size} selecionado(s)` : "");
    return;
  }
  const tr = ev.target.closest("tr[data-i]");
  if (!tr) return;
  $$("#tab-res tr.sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel");
  const r = E.resultados[+tr.dataset.i];
  $("#res-detalhe").textContent = `Diferenças para o banco: ${JSON.stringify(r.diferencas || {})}\nDados do cancelamento: ${r.dados_cancelamento || "—"}\n`
    + `Linha ${r.gravado ? "gravada" : "que seria gravada"} em cnpj_certificados:\n${JSON.stringify(r.linha, null, 1)}`
    + (r.antes !== undefined ? `\n\nComo estava no banco na hora da ${r.modo === "producao" ? "gravação" : "simulação"}:\n${r.antes ? JSON.stringify(r.antes, null, 1) : "(não existia)"}` : "");
});
$("#sel-todos-res").addEventListener("change", (ev) => {
  E.selRes = ev.target.checked ? new Set(E.resultados.filter((r) => !r.aplicado?.ok && ["inserir", "atualizar", "sem_banco", "desconhecido"].includes(r.acao)).map((r) => r.idx)) : new Set();
  carregarResultados($("#res-exec").value);
});

// ── Simulação → banco ("ok, então faça isso") ────────────────────────────────
const ROTULO_GRAVAR = { nao_existe: "não existe no banco: não insere", gravar: "VAI GRAVAR", conflito: "CONFLITO (mudou no banco)", igual: "igual ao banco: nada a fazer",
  ja_gravado: "já gravado antes", sem_linha: "sem linha", invalido: "item inválido", erro: "erro", gravado: "gravado" };
const fmtValor = (v) => JSON.stringify(v ?? null);
$("#btn-res-gravar").addEventListener("click", async () => {
  const exec = $("#res-exec").value, itens = [...E.selRes];
  if (!itens.length) return alert("Marque na primeira coluna os itens da simulação que quer gravar.");
  status("Conferindo com o banco (prévia, nada é gravado)...");
  let p;
  try { p = await api("POST", `/rpa-proc/execucoes/${encodeURIComponent(exec)}/gravar`, { itens }); }
  catch (e) { status(`Erro na prévia: ${e.message}`); return alert(e.message); }
  status("Prévia pronta: confira e confirme.");
  const k = p.contagem;
  const linhas = p.itens.map((it) => {
    let oque = it.acao === "inserir" ? "insere linha nova" : it.acao === "atualizar" ? "atualiza " + Object.keys(it.diferencas || {}).join(", ") : (it.motivo || it.acao || "");
    if (it.conflito) oque += ` · ${it.conflito}`;
    const difs = Object.entries(it.diferencas || {}).map(([c, v]) => `${c}: ${fmtValor(v[0])} → ${fmtValor(v[1])}`).join("\n");
    const cls = { gravar: "t-simulacao", conflito: "t-ruim", igual: "t-neutro", ja_gravado: "t-neutro" }[it.resultado] || "t-aviso";
    return `<tr class="${cls}" title="${esc(difs)}"><td>${esc(it.documento)}</td><td>${esc(it.nome)}</td><td>${esc(it.fase)}</td>
      <td>${esc(it.validade)}</td><td>${esc(oque)}</td><td>${esc(ROTULO_GRAVAR[it.resultado] || it.resultado)}</td></tr>`;
  }).join("");
  abrirModal(`Gravar no banco — simulação ${exec}`, `
    <p>Prévia (nada foi gravado ainda): <b>${k.gravar || 0}</b> item(ns) vão ser gravados em cnpj_certificados${k.conflito ? `, <b>${k.conflito}</b> em conflito` : ""}${k.igual ? `, ${k.igual} já iguais ao banco` : ""}${k.ja_gravado ? `, ${k.ja_gravado} já gravados antes` : ""}.
      Conflito = a linha mudou no banco depois da simulação (ex.: o RPA antigo gravou). Passe o mouse num item para ver os campos.
      Tudo o que for gravado entra num diário de desfazer.</p>
    <div class="modal-tabela"><table><thead><tr><th>Documento</th><th>Empresa</th><th>Fase</th><th>Validade</th><th>No banco agora</th><th>Resultado</th></tr></thead>
      <tbody>${linhas}</tbody></table></div>
    <div class="barra" style="margin-top:10px">${k.conflito ? `<label><input type="checkbox" id="m-forcar"> Gravar também os itens em CONFLITO (passa por cima do que mudou no banco)</label>` : ""}
      <span class="espaco"></span><button class="btn verde" id="m-gravar">Gravar no banco</button><button class="btn cinza" id="m-cancelar">Cancelar</button></div>`);
  $("#m-cancelar").onclick = fecharModal;
  $("#m-gravar").onclick = async () => {
    const forcar = !!$("#m-forcar")?.checked, n = (k.gravar || 0) + (forcar ? (k.conflito || 0) : 0);
    if (!n) return alert("Nada a gravar.");
    if (!confirm(`Gravar ${n} item(ns) em cnpj_certificados agora?`)) return;
    $("#m-gravar").disabled = true;
    try {
      const r = await api("POST", `/rpa-proc/execucoes/${encodeURIComponent(exec)}/gravar`, { itens, confirmar: true, forcar });
      const c = r.contagem;
      fecharModal();
      const msg = `Gravado(s): ${c.gravado || 0}` + (c.conflito ? ` · pulado(s) por conflito: ${c.conflito}` : "") + (c.erro ? ` · com erro: ${c.erro}` : "")
        + (r.diario ? ` · para voltar atrás: sub-aba Desfazer, diário ${r.diario}` : "");
      status(msg); alert(msg);
      E.selRes = new Set();
      carregarResultados(exec);
    } catch (e) { $("#m-gravar").disabled = false; alert(e.message); }
  };
});

// ── Desfazer ─────────────────────────────────────────────────────────────────
async function carregarDiarios() {
  try { E.diarios = (await api("GET", "/rpa-proc/desfazer")).diarios; }
  catch (e) { $("#desf-info").textContent = `Erro: ${e.message}`; return; }
  $("#tab-diarios tbody").innerHTML = E.diarios.map((d) => {
    const tipo = d.tipo === "execucao" ? "execução em produção" : `gravado à mão (simulação ${d.simulacao || "?"})`;
    const cls = !d.pendentes_desfazer ? "t-neutro" : d.desfeitas ? "t-aviso" : "";
    return `<tr class="${cls} ${E.diario === d.id ? "sel" : ""}" data-id="${esc(d.id)}"><td>${esc(d.id)}</td><td>${esc(tipo)}</td><td>${esc(fmtData(d.criado_em))}</td>
      <td>${esc(d.por)}</td><td>${d.gravacoes}</td><td>${d.inseridas}</td><td>${d.atualizadas}</td><td>${d.desfeitas}</td><td>${d.falhas}</td></tr>`;
  }).join("") || `<tr><td colspan="9" class="fraco">Nenhuma gravação no banco ainda.</td></tr>`;
  if (E.diario) carregarEntradas(E.diario);
}
async function carregarEntradas(id) {
  E.diario = id;
  $$("#tab-diarios tr").forEach((tr) => tr.classList.toggle("sel", tr.dataset.id === id));
  $("#btn-desf-sql").href = `/api/rpa-proc/desfazer/${encodeURIComponent(id)}/sql`;
  let r;
  try { r = await api("GET", `/rpa-proc/desfazer/${encodeURIComponent(id)}`); }
  catch (e) { $("#desf-info").textContent = `Erro: ${e.message}`; return; }
  E.entradas = r.entradas;
  E.selEnt = new Set([...E.selEnt].filter((n) => r.entradas.some((x) => x.n === n)));
  const d = r.diario;
  $("#desf-info").textContent = `${d.id}: ${d.gravacoes} gravação(ões), ${d.desfeitas} desfeita(s)`;
  $("#tab-entradas tbody").innerHTML = r.entradas.map((e) => {
    const des = e.desfeito || {};
    const desf = des.resultado === "ok" ? `✓ desfeita por ${des.por || "?"} (${fmtData(des.ts)})` : des.resultado ? `tentativa: ${des.resultado}`
      : e.gravado === false ? `não gravou: ${e.erro}` : "";
    const cls = des.resultado === "ok" ? "t-neutro" : e.gravado === false ? "t-ruim" : des.resultado ? "t-aviso" : "";
    const acao = { inseriu: "inseriu (nova)", atualizou: "atualizou", status: "status → Ativa" }[e.acao];
    const pode = des.resultado !== "ok" && e.gravado !== false;
    return `<tr class="${cls}" data-n="${e.n}"><td>${pode ? `<input type="checkbox" data-n="${e.n}" ${E.selEnt.has(e.n) ? "checked" : ""}>` : ""}</td>
      <td>${e.n}</td><td>${esc(acao)}</td><td>${esc(e.documento || e.chave.cnpj)}</td><td>${esc(e.nome)}</td><td>${esc(e.chave.certificado_sessao)}</td>
      <td>${esc(e.chave.validade)}</td><td>${esc((e.campos || []).join(", "))}</td><td>${esc(desf)}</td></tr>`;
  }).join("");
}
$("#btn-desf-atualizar").addEventListener("click", carregarDiarios);
$("#tab-diarios").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr[data-id]");
  if (tr) { E.selEnt = new Set(); carregarEntradas(tr.dataset.id); }
});
$("#tab-entradas").addEventListener("click", (ev) => {
  if (ev.target.dataset.n !== undefined && ev.target.tagName === "INPUT") {
    const n = +ev.target.dataset.n;
    ev.target.checked ? E.selEnt.add(n) : E.selEnt.delete(n);
    return;
  }
  const tr = ev.target.closest("tr[data-n]");
  if (!tr) return;
  $$("#tab-entradas tr.sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel");
  const e = E.entradas.find((x) => String(x.n) === tr.dataset.n);
  const depois = e.depois || e.enviado || {};
  $("#desf-detalhe").textContent = e.antes === null
    ? `A linha NÃO EXISTIA: desfazer apaga a linha.\n\nComo ficou:\n${JSON.stringify(depois, null, 1)}`
    : `Campo: como era  →  como ficou\n` + (e.campos || []).map((c) => `  ${c}: ${fmtValor(e.antes[c])}  →  ${fmtValor(depois[c])}`).join("\n")
      + `\n\nLinha completa como era (desfazer volta a isto):\n${JSON.stringify(e.antes, null, 1)}`;
});
$("#sel-todos-ent").addEventListener("change", (ev) => {
  E.selEnt = ev.target.checked ? new Set(E.entradas.filter((e) => e.desfeito?.resultado !== "ok" && e.gravado !== false).map((e) => e.n)) : new Set();
  if (E.diario) carregarEntradas(E.diario);
});
const ROTULO_DESFAZER = { restaurar: "VAI VOLTAR ao que era", apagar: "VAI APAGAR (foi inserida)", conflito: "CONFLITO: mudou depois, não mexe",
  sumiu: "não existe mais: nada a fazer", nao_gravou: "não tinha chegado ao banco" };
async function desfazer(todas, soSemMudanca) {
  const id = E.diario;
  if (!id) return alert("Escolha um diário na tabela de cima.");
  const itens = todas ? null : [...E.selEnt];
  if (!todas && !itens.length) return alert("Marque as gravações que quer desfazer.");
  const so_sem_mudanca = !!soSemMudanca;
  status("Conferindo com o banco (prévia, nada muda)...");
  let p;
  try { p = await api("POST", `/rpa-proc/desfazer/${encodeURIComponent(id)}`, { itens, so_sem_mudanca }); }
  catch (e) { status(`Erro na prévia: ${e.message}`); return alert(e.message); }
  status("Prévia pronta: confira e confirme.");
  const k = p.contagem, n = (k.restaurar || 0) + (k.apagar || 0);
  const linhas = p.itens.map((it) => `<tr class="${{ restaurar: "t-aviso", apagar: "t-ruim" }[it.resultado] || "t-neutro"}"><td>${it.n}</td>
    <td>${esc(it.documento || it.chave.cnpj)}</td><td>${esc(it.nome)}</td><td>${esc(it.chave.certificado_sessao)}</td><td>${esc(it.chave.validade)}</td>
    <td>${esc(it.acao_original)}</td><td>${esc(ROTULO_DESFAZER[it.resultado] || it.resultado)}</td></tr>`).join("");
  abrirModal(`Desfazer — ${id}`, `
    <p>Prévia (nada mudou ainda): <b>${k.restaurar || 0}</b> linha(s) voltam ao que eram, <b>${k.apagar || 0}</b> são apagadas (tinham sido inseridas)${k.conflito ? `, <b>${k.conflito}</b> em CONFLITO (mudaram depois do aplogin: ficam como estão)` : ""}${k.sumiu ? `, ${k.sumiu} não existem mais` : ""}.</p>
    <div class="modal-tabela"><table><thead><tr><th>#</th><th>Documento</th><th>Empresa</th><th>Certificado (sessão)</th><th>Validade</th><th>O que o aplogin fez</th><th>Desfazer</th></tr></thead>
      <tbody>${linhas}</tbody></table></div>
    <div class="barra" style="margin-top:10px"><span class="espaco"></span>
      <button class="btn vermelho" id="m-desfazer" ${n ? "" : "disabled"}>Desfazer ${n}</button><button class="btn cinza" id="m-cancelar">Cancelar</button></div>`);
  $("#m-cancelar").onclick = fecharModal;
  $("#m-desfazer").onclick = async () => {
    if (!confirm(`Desfazer ${n} gravação(ões) em cnpj_certificados agora?`)) return;
    $("#m-desfazer").disabled = true;
    try {
      const r = await api("POST", `/rpa-proc/desfazer/${encodeURIComponent(id)}`, { itens, so_sem_mudanca, confirmar: true });
      const c = r.contagem;
      fecharModal();
      const msg = `Desfeita(s): ${c.ok || 0}` + (c.conflito ? ` · em conflito (não mexeu): ${c.conflito}` : "") + (c.sumiu ? ` · não existe(m) mais: ${c.sumiu}` : "");
      status(msg); alert(msg);
      E.selEnt = new Set();
      carregarDiarios();
    } catch (e) { $("#m-desfazer").disabled = false; alert(e.message); }
  };
}
$("#btn-desf-sel").addEventListener("click", () => desfazer(false));
$("#btn-desf-tudo").addEventListener("click", () => desfazer(true));
$("#btn-desf-marcacao").addEventListener("click", () => desfazer(true, true));

// Logs
const ORDEM = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };
function atualizarModulos(mods) {
  const sel = $("#log-modulo"), atual = sel.value;
  const existentes = $$("option", sel).map((o) => o.value).filter(Boolean);
  if (mods.join() === existentes.join()) return;
  sel.innerHTML = '<option value="">todos</option>' + mods.map((m) => `<option>${esc(m)}</option>`).join("");
  sel.value = atual;
}
function renderLogs() {
  const min = ORDEM[$("#log-nivel").value] || 10, mod = $("#log-modulo").value, q = $("#log-busca").value.trim().toLowerCase();
  const cls = { ERROR: "t-ruim", CRITICAL: "t-ruim", WARNING: "t-aviso", DEBUG: "t-neutro" };
  const lista = E.logs.filter((r) => (ORDEM[r.nivel] || 0) >= min && (!mod || r.modulo === mod)
    && (!q || (r.mensagem + (r.exc || "")).toLowerCase().includes(q)));
  $("#tab-log tbody").innerHTML = lista.map((r) => `<tr class="${cls[r.nivel] || ""}" data-seq="${r.seq}"><td>${esc(fmtData(r.ts))}</td>
    <td>${esc(r.nivel)}</td><td>${esc(r.modulo)}</td><td>${r.anexo ? "📎 " : ""}${r.exc ? "⚠ " : ""}${esc(r.mensagem)}</td></tr>`).join("");
  $("#log-info").textContent = `${lista.length} de ${E.logs.length} linhas`;
  if ($("#log-seguir").checked) $("#wrap-log").scrollTop = $("#wrap-log").scrollHeight;
}
["#log-nivel", "#log-modulo"].forEach((s) => $(s).addEventListener("change", renderLogs));
$("#log-busca").addEventListener("input", renderLogs);
$("#btn-log-limpar").addEventListener("click", () => { E.logs = []; renderLogs(); });
$("#tab-log").classList.add("clicavel");
$("#tab-log").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr[data-seq]");
  if (!tr) return;
  const r = E.logs.find((x) => String(x.seq) === tr.dataset.seq);
  if (!r) return;
  const anexo = r.anexo ? `/api/rpa-proc/anexos/${r.anexo.split("/").map(encodeURIComponent).join("/")}` : null;
  abrirModal(`Log ${r.seq} — ${r.nivel} — ${r.modulo}`,
    `<pre class="detalhe">${esc(fmtData(r.ts))}  ${esc(r.nivel)}  ${esc(r.logger)}\n\n${esc(r.mensagem)}${r.exc ? "\n\n── Erro completo ──\n" + esc(r.exc) : ""}</pre>`
    + (anexo ? `<div class="barra"><a class="btn cinza" href="${esc(anexo.replace(/\.png$/, ".html"))}" download>Baixar HTML da página</a></div>
       <p class="fraco">Print do navegador no momento do erro:</p><img src="${esc(anexo)}" alt="print do erro">` : ""));
});

// ── Modal ────────────────────────────────────────────────────────────────────
function abrirModal(titulo, html) { $("#modal-titulo").textContent = titulo; $("#modal-corpo").innerHTML = html; $("#modal").classList.remove("escondido"); }
function fecharModal() { $("#modal").classList.add("escondido"); $("#modal-corpo").innerHTML = ""; }
$("#modal-fechar").addEventListener("click", fecharModal);
$("#modal").addEventListener("click", (ev) => { if (ev.target.id === "modal") fecharModal(); });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") fecharModal(); });

// ── Início ───────────────────────────────────────────────────────────────────
setInterval(() => { tickFila(); tickRpa(); }, INTERVALO);
setInterval(() => { if (E.usuario) $("#saudacao").textContent = saudacao(E.usuario); }, 600000);
(async () => {
  mostrar("sessoes");
  try {
    const r = await fetch("/web/eu", { credentials: "same-origin" });
    if (r.ok) return entrou((await r.json()).nome);
  } catch { /* fora do ar */ }
  mostrarEntrada();
})();
