/* Interface web do aplogin (Receita): acompanha e administra as sessões pelas rotas /api/...
   A sessão é um cookie (HttpOnly) criado em /web/entrar com o SECRET_LOGIN. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const INTERVALO = 3000;

const E = { usuario: null, pagina: "sessoes", sessoes: null, reservas: null, logs: [], logSeq: 0, ocupado: false };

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

// ── Entrada ──────────────────────────────────────────────────────────────────
function saudacao(nome) {
  const h = new Date().getHours();
  return `${h < 12 ? "Bom dia" : h < 18 ? "Boa tarde" : "Boa noite"}, ${nome}!`;
}
function mostrarEntrada(msg) {
  E.usuario = null;
  $("#entrada").classList.remove("escondido");
  $("#entrar-erro").textContent = msg || "";
  try { $("#entrar-nome").value = localStorage.getItem("receita_nome") || ""; } catch { /* sem storage */ }
  ($("#entrar-nome").value ? $("#entrar-secret") : $("#entrar-nome")).focus();
}
async function entrou(nome) {
  E.usuario = nome;
  try { localStorage.setItem("receita_nome", nome); } catch { /* sem storage */ }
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
    const a = r.aplogs || {};
    const aplogs = !a.ativo ? "aplogs: desligada" : a.conectado === false ? "aplogs: SEM CONEXÃO" : "aplogs: conectada";
    $("#api-info").textContent = `API ${location.host}\n✓ versão ${r.versao}\n${r.sessoes_por_certificado} sessões por certificado\n${aplogs}`;
  } catch { $("#api-info").textContent = "API fora do ar"; }
}

// ── Navegação ────────────────────────────────────────────────────────────────
function mostrar(pagina) {
  E.pagina = pagina;
  $$(".lateral a").forEach((a) => a.classList.toggle("ativo", a.dataset.pagina === pagina));
  $$(".pagina").forEach((p) => p.classList.toggle("ativa", p.id === "pg-" + pagina));
  if (!E.usuario) return;
  tick();
}
$$(".lateral a").forEach((a) => a.addEventListener("click", () => mostrar(a.dataset.pagina)));

async function tick() {
  if (!E.usuario || document.hidden) return;
  try {
    if (E.pagina === "sessoes") await carregarSessoes(true);
    if (E.pagina === "reservas") await carregarReservas();
    if (E.pagina === "logs") await carregarLogs();
    if (E.pagina !== "reservas") {
      const r = await api("GET", "/reservas");
      atualizarBadge(r.totais);
    }
  } catch (e) { if (e.message !== "não autenticado") status(`Erro ao falar com a API: ${e.message}`); }
}
function atualizarBadge(t) { $("#badge-reservas").textContent = t && (t.ocupadas || t.esperando) ? `${t.ocupadas}${t.esperando ? "+" + t.esperando : ""}` : ""; }

// ── Sessões ──────────────────────────────────────────────────────────────────
const ROTULO = { active: "Livre", busy: "Ocupada", inactive: "Inativa", sem_login: "Sem login" };
async function carregarSessoes(silencioso) {
  if (E.ocupado) return;
  const r = await api("GET", "/sessions");
  E.sessoes = r;
  renderSessoes();
  if (!silencioso) status(`Atualizado ${fmtData(new Date().toISOString(), true)}`);
}
function textoContagem(k) {
  const partes = [`${k.livres} livre(s)`, `${k.ocupadas} ocupada(s)`];
  if (k.verificando) partes.push(`${k.verificando} verificando`);
  if (k.inativas) partes.push(`${k.inativas} inativa(s)`);
  if (k.sem_login) partes.push(`${k.sem_login} sem login`);
  if (k.esperando) partes.push(`${k.esperando} esperando`);
  return partes.join(" · ");
}
function renderSessoes() {
  const r = E.sessoes;
  if (!r) return;
  $("#totais").textContent = `${r.totais.total} sessões: ${textoContagem(r.totais)}`;
  $("#lista-sessoes").innerHTML = r.certificados.map((b) => {
    const c = b.certificado, k = b.contagem;
    const saude = k.livres + k.ocupadas + k.verificando === 0 ? "t-ruim" : (k.inativas + k.sem_login ? "t-aviso" : "t-ok");
    return `<div class="cert">
      <div class="cert-topo">
        <div><b>${esc(c.id)}. ${esc(c.nome)}</b> <span class="fraco">${esc(c.razao_social)} · ${esc(c.cnpj)}</span></div>
        <span class="${saude}">${esc(textoContagem(k))}</span>
        <button class="btn" data-verificar-cert="${esc(c.id)}">Verificar certificado</button>
      </div>
      <div class="slots">${b.sessoes.map((s) => slot(c, s)).join("")}</div>
    </div>`;
  }).join("");
}
function slot(c, s) {
  const st = s.verificando && s.status === "active" ? "verificando" : s.status;
  const rotulo = st === "verificando" ? "Verificando…" : (ROTULO[s.status] || s.status);
  let detalhe = "";
  if (s.status === "busy" && s.reserva) {
    detalhe = `<div>por <b>${esc(s.reserva.cliente)}</b></div><div class="fraco">desde ${esc(fmtData(s.reserva.inicio, true))} · vence ${esc(fmtData(s.reserva.expira_em, true))}</div>`;
  } else if (s.status !== "sem_login") {
    detalhe = `<div class="fraco">login ${esc(fmtData(s.logged_in_at) || "—")}</div><div class="fraco">verificada ${esc(fmtData(s.last_check_at) || "—")}</div>`;
  }
  const motivo = (s.status === "inactive" || s.status === "sem_login") && s.motivo
    ? `<div class="motivo" title="${esc(s.motivo)}">${esc(s.motivo)}</div>` : "";
  const botao = s.status === "busy"
    ? `<button class="btn vermelho mini" data-liberar="${esc(c.id)}/${esc(s.sessao)}">Liberar</button>`
    : `<button class="btn mini" data-verificar="${esc(c.id)}/${esc(s.sessao)}" ${s.status === "sem_login" || s.verificando ? "disabled" : ""}>Verificar</button>`;
  return `<div class="slot st-${esc(st)}">
    <div class="slot-topo"><b>Sessão ${esc(s.sessao)}</b><span class="rotulo">${esc(rotulo)}</span></div>
    ${detalhe}${motivo}
    <div class="slot-rodape"><span class="fraco">${esc(s.usos)} uso(s)</span>${botao}</div>
  </div>`;
}
$("#lista-sessoes").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button");
  if (!b) return;
  if (b.dataset.verificar) await acao(b, "POST", `/sessions/${b.dataset.verificar}/status`, "A API está abrindo a página com a sessão...",
    (r) => `${r.certificado.nome} · sessão ${r.sessao}: ${r.ativa ? "ATIVA" : `INATIVA — ${r.motivo}`}`);
  if (b.dataset.verificarCert) await acao(b, "POST", `/sessions/${b.dataset.verificarCert}/status`, "A API está verificando as sessões do certificado...",
    (r) => `${r.certificado.nome}: ${textoContagem(r.contagem)}`);
  if (b.dataset.liberar) await liberar(b, b.dataset.liberar);
});
async function acao(botao, metodo, caminho, msg, fim) {
  botao.disabled = true; E.ocupado = true;
  status(msg);
  try { status(fim(await api(metodo, caminho))); } catch (e) { status(`Erro: ${e.message}`); }
  E.ocupado = false;
  tick();
}
async function liberar(botao, chave) {
  const [cert, n] = chave.split("/");
  if (!confirm(`Liberar a sessão ${n} do certificado ${cert}?\n\nA automação que está com ela perde a reserva. Use só se ela travou.`)) return;
  await acao(botao, "POST", `/sessions/${cert}/${n}/liberar`, "Liberando...", (r) => `Sessão ${r.sessao} de ${r.certificado.nome} liberada: verificando antes de voltar.`);
}
$("#btn-sessoes-atualizar").addEventListener("click", () => carregarSessoes().catch((e) => status(`Erro: ${e.message}`)));
$("#btn-verificar-todas").addEventListener("click", async (ev) => {
  await acao(ev.target, "POST", "/sessions/status", "A API está verificando todas as sessões (pode levar alguns minutos)...",
    (r) => `Verificação concluída: ${textoContagem(r.totais)}`);
  ev.target.disabled = false;
});

// ── Reservas ─────────────────────────────────────────────────────────────────
async function carregarReservas() {
  const r = await api("GET", "/reservas");
  E.reservas = r;
  atualizarBadge(r.totais);
  $("#reservas-info").textContent = `${r.totais.ocupadas} em uso · ${r.totais.livres} livre(s) · ${r.totais.esperando} esperando`;
  const reservas = r.certificados.flatMap((c) => c.reservas.map((x) => ({ c: c.certificado, ...x })));
  $("#tab-reservas tbody").innerHTML = reservas.length ? reservas.map((x) => {
    const vencida = new Date(x.expira_em) < new Date();
    return `<tr><td>${esc(x.c.id)}. ${esc(x.c.nome)}</td><td>${esc(x.sessao)}</td><td><b>${esc(x.cliente)}</b></td>
      <td>${esc(fmtData(x.inicio))}</td><td>${esc(duracao(x.inicio))}</td>
      <td class="${vencida ? "t-ruim" : ""}">${esc(fmtData(x.expira_em))}${x.renovada_em ? " (renovada)" : ""}</td>
      <td><button class="btn vermelho mini" data-liberar="${esc(x.c.id)}/${esc(x.sessao)}">Liberar</button></td></tr>`;
  }).join("") : `<tr><td colspan="7" class="fraco">Nenhuma sessão em uso agora.</td></tr>`;
  const espera = r.certificados.flatMap((c) => c.esperando.map((x) => ({ c: c.certificado, ...x })));
  $("#tab-espera tbody").innerHTML = espera.length ? espera.map((x) => `<tr><td>${esc(x.c.id)}. ${esc(x.c.nome)}</td>
    <td>${esc(x.posicao)}</td><td>${esc(x.cliente)}</td><td>${esc(fmtData(x.desde))} (${esc(duracao(x.desde))})</td></tr>`).join("")
    : `<tr><td colspan="4" class="fraco">Ninguém esperando.</td></tr>`;
}
$("#tab-reservas").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-liberar]");
  if (b) liberar(b, b.dataset.liberar);
});
$("#btn-reservas-atualizar").addEventListener("click", () => carregarReservas().catch((e) => status(`Erro: ${e.message}`)));

// ── Logs ─────────────────────────────────────────────────────────────────────
const ORDEM = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };
async function carregarLogs() {
  const lg = await api("GET", "/logs", undefined, { desde: E.logSeq, limite: 3000 });
  atualizarModulos(lg.modulos);
  if (lg.logs.length) { E.logs = E.logs.concat(lg.logs).slice(-10000); E.logSeq = lg.logs.at(-1).seq; renderLogs(); }
  else if (lg.ultimo < E.logSeq) E.logSeq = 0;
}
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
    <td>${esc(r.nivel)}</td><td>${esc(r.modulo)}</td><td>${r.exc ? "⚠ " : ""}${esc(r.mensagem)}</td></tr>`).join("");
  $("#log-info").textContent = `${lista.length} de ${E.logs.length} linhas`;
  if ($("#log-seguir").checked) $("#wrap-log").scrollTop = $("#wrap-log").scrollHeight;
}
["#log-nivel", "#log-modulo"].forEach((s) => $(s).addEventListener("change", renderLogs));
$("#log-busca").addEventListener("input", renderLogs);
$("#btn-log-limpar").addEventListener("click", () => { E.logs = []; renderLogs(); });
$("#tab-log").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr[data-seq]");
  if (!tr) return;
  const r = E.logs.find((x) => String(x.seq) === tr.dataset.seq);
  if (!r) return;
  abrirModal(`Log ${r.seq} — ${r.nivel} — ${r.modulo}`,
    `<pre class="detalhe">${esc(fmtData(r.ts))}  ${esc(r.nivel)}  ${esc(r.logger)}\n\n${esc(r.mensagem)}${r.exc ? "\n\n── Erro completo ──\n" + esc(r.exc) : ""}</pre>`);
});

// ── Modal ────────────────────────────────────────────────────────────────────
function abrirModal(titulo, html) { $("#modal-titulo").textContent = titulo; $("#modal-corpo").innerHTML = html; $("#modal").classList.remove("escondido"); }
function fecharModal() { $("#modal").classList.add("escondido"); $("#modal-corpo").innerHTML = ""; }
$("#modal-fechar").addEventListener("click", fecharModal);
$("#modal").addEventListener("click", (ev) => { if (ev.target.id === "modal") fecharModal(); });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") fecharModal(); });

// ── Início ───────────────────────────────────────────────────────────────────
setInterval(tick, INTERVALO);
setInterval(() => { if (E.usuario) $("#saudacao").textContent = saudacao(E.usuario); }, 600000);
(async () => {
  mostrar("sessoes");
  try {
    const r = await fetch("/web/eu", { credentials: "same-origin" });
    if (r.ok) return entrou((await r.json()).nome);
  } catch { /* fora do ar */ }
  mostrarEntrada();
})();
