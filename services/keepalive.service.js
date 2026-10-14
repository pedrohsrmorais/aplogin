/**
 * keepalive.service.js
 * ====================
 * F5 periódico nas sessions ativas para o eCAC não derrubá-las por inatividade.
 *
 * A cada KEEPALIVE_INTERVALO_S (padrão 5 min), para cada session ativa:
 *   1. Chrome do certificado aberto (porta 9222 + id) → F5 na aba do portal via CDP,
 *      lê o titular na página e grava os cookies atuais do navegador.
 *   2. Sem Chrome aberto → GET https://cav.receita.fazenda.gov.br/ecac/ com os
 *      cookies da session (o mesmo pedido do F5) e grava os Set-Cookie.
 * Resultado:
 *     portal + "Titular" → viva (confere o CNPJ do titular)
 *     tela de login      → expirada: marca inactive (o próximo pedido abre login novo)
 *     outro / erro       → só registra no log, não mexe na session
 */

const https       = require("https");
const tls         = require("tls");
const sessions    = require("./sessions.service");
const loginManual = require("./login_manual.service");

const ATIVO       = process.env.KEEPALIVE !== "0";
const INTERVALO_S = parseInt(process.env.KEEPALIVE_INTERVALO_S || "300", 10);
const HOST        = "cav.receita.fazenda.gov.br";
const URL_PORTAL  = `https://${HOST}/ecac/`;
const UA          = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
                    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36";
const RE_TITULAR  = /Titular[^:<]*:\s*(\d{2}\.?\d{3}\.?\d{3}\/?\d{4}-?\d{2})\s*-\s*([^<\n]+)/;

// O servidor da Receita não envia a cadeia intermediária completa: o Windows a
// completa sozinho, o Node não. Somar os CAs do Windows resolve.
const agente = new https.Agent({ ca: [...tls.rootCertificates, ...tls.getCACertificates("system")] });

let _emRodada = false;

const _soDigitos = (v) => String(v ?? "").replace(/\D/g, "");

function _get(cookieHeader, url = URL_PORTAL) {
  return new Promise((resolve, reject) => {
    const req = https.request(url, {
      method:  "GET",
      agent:   agente,
      timeout: 30_000,
      headers: {
        "User-Agent":      UA,
        "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9",
        "Cookie":          cookieHeader,
      },
    }, (res) => {
      const partes = [];
      res.on("data", (c) => partes.push(c));
      res.on("end", () => resolve({
        status:     res.statusCode,
        location:   res.headers.location || null,
        setCookies: res.headers["set-cookie"] || [],
        body:       Buffer.concat(partes).toString("utf-8"),
      }));
    });
    req.on("timeout", () => req.destroy(new Error("timeout de 30s")));
    req.on("error", reject);
    req.end();
  });
}

/** Aplica os Set-Cookie da resposta na lista de cookies da session. Retorna quantos mudaram. */
function _aplicarSetCookie(cookies, setCookies) {
  let mudou = 0;
  for (const linha of setCookies) {
    const [par, ...attrs] = linha.split(";").map((s) => s.trim());
    const i = par.indexOf("=");
    if (i <= 0) continue;
    const nome  = par.slice(0, i);
    const valor = par.slice(i + 1);
    const attr  = Object.fromEntries(attrs.map((a) => {
      const j = a.indexOf("=");
      return j < 0 ? [a.toLowerCase(), true] : [a.slice(0, j).toLowerCase(), a.slice(j + 1)];
    }));
    const path = attr.path || "/";
    const existente = cookies.find((c) => c.nome === nome && (c.path || "/") === path &&
                                          HOST.endsWith(String(c.dominio || "").replace(/^\./, "")));
    if (existente) {
      if (existente.valor !== valor) { existente.valor = valor; mudou++; }
    } else {
      cookies.push({
        nome, valor, dominio: attr.domain || HOST, path,
        http_only: !!attr.httponly, secure: !!attr.secure,
        samesite: attr.samesite || null, expira: null,
      });
      mudou++;
    }
  }
  return mudou;
}

// ── F5 no Chrome do certificado (CDP) ─────────────────────────────────────────

const PORTA_BASE = 9222;
const _dormir    = (ms) => new Promise((ok) => setTimeout(ok, ms));

function _ehPortal(url) {
  try {
    const u = new URL(url);
    return u.hostname === HOST && u.pathname.toLowerCase().startsWith("/ecac");
  } catch (_) {
    return false;
  }
}

function _conectarCdp(wsUrl) {
  return new Promise((resolve, reject) => {
    const ws  = new WebSocket(wsUrl);
    const pend = new Map();
    let seq = 0;
    const t = setTimeout(() => { ws.close(); reject(new Error("CDP: timeout ao conectar")); }, 10_000);
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      const p = m.id && pend.get(m.id);
      if (!p) return;
      pend.delete(m.id);
      m.error ? p.erro(new Error(`CDP: ${m.error.message}`)) : p.ok(m.result);
    };
    ws.onerror = () => { clearTimeout(t); reject(new Error("CDP: erro no websocket")); };
    ws.onopen  = () => {
      clearTimeout(t);
      resolve({
        enviar: (method, params = {}) => new Promise((ok, erro) => {
          const id = ++seq;
          pend.set(id, { ok, erro });
          ws.send(JSON.stringify({ id, method, params }));
          setTimeout(() => { if (pend.delete(id)) erro(new Error(`CDP: ${method} sem resposta`)); }, 30_000);
        }),
        fechar: () => ws.close(),
      });
    };
  });
}

/** F5 no Chrome do certificado. null = não há Chrome dele aberto (usa o GET direto). */
async function _f5Navegador(sessionId) {
  const porta = PORTA_BASE + sessionId;
  let abas;
  try {
    const r = await fetch(`http://127.0.0.1:${porta}/json`, { signal: AbortSignal.timeout(3000) });
    abas = await r.json();
  } catch (_) {
    return null;
  }
  // Só dá F5 numa aba que está no portal. Fora dele (ex.: alguém logando pelo painel)
  // não mexe no navegador — usa o GET direto.
  const aba = abas.find((a) => a.type === "page" && _ehPortal(a.url));
  if (!aba?.webSocketDebuggerUrl) return null;

  const cdp = await _conectarCdp(aba.webSocketDebuggerUrl);
  try {
    await cdp.enviar("Page.reload", { ignoreCache: false });
    await _dormir(6000);

    const { result } = await cdp.enviar("Runtime.evaluate", {
      expression: "location.href + '\\n' + (document.body ? document.body.innerText : '')",
      returnByValue: true,
    });
    const [url, ...linhas] = String(result?.value || "").split("\n");
    if (!_ehPortal(url)) return { via: `navegador:${porta}`, resultado: "expirada", detalhe: `F5 caiu em ${url}` };

    const m = RE_TITULAR.exec(linhas.join("\n"));
    const { cookies } = await cdp.enviar("Network.getAllCookies");
    return {
      via:       `navegador:${porta}`,
      resultado: m ? "viva" : "indefinido",
      detalhe:   m ? `titular ${m[1]}` : "portal sem 'Titular' na página",
      titular:   m && { cnpj: _soDigitos(m[1]), texto: `${m[1]} - ${m[2].trim()}` },
      cookies:   cookies.map((c) => ({
        nome: c.name, valor: c.value, dominio: c.domain, path: c.path || "/",
        http_only: !!c.httpOnly, secure: !!c.secure, samesite: c.sameSite || null,
        expira: c.expires > 0 ? new Date(c.expires * 1000).toISOString() : null,
      })),
    };
  } finally {
    cdp.fechar();
  }
}

/** Sem Chrome do certificado: o mesmo pedido do F5 direto, com os cookies da session. */
async function _f5Http(data) {
  const r = await _get(sessions.cookieHeader(data.cookies));
  if (r.status >= 300 && r.status < 400 && /autenticacao|login|logout/i.test(r.location || "")) {
    return { via: "http", resultado: "expirada", detalhe: `redirecionou para ${r.location}` };
  }
  const m = r.status === 200 ? RE_TITULAR.exec(r.body) : null;
  return {
    via:        "http",
    resultado:  m ? "viva" : "indefinido",
    detalhe:    m ? `titular ${m[1]}` : `HTTP ${r.status}, titular não encontrado na página`,
    titular:    m && { cnpj: _soDigitos(m[1]), texto: `${m[1]} - ${m[2].trim()}` },
    setCookies: r.setCookies,
  };
}

/** Um F5 numa session. resultado: "viva" | "expirada" | "titular_diferente" | "indefinido". */
async function _manter(caminho, data, gravar) {
  const r = (await _f5Navegador(data.id)) || (await _f5Http(data));
  const agora = new Date().toISOString();

  // Relê o arquivo antes de gravar: um login pode ter salvo cookies novos no meio
  const atual = sessions.lerSession(caminho);
  const mesmoLogin = atual && atual.logged_in_at === data.logged_in_at && atual.status === "active";
  const podeGravar = gravar && mesmoLogin;

  if (r.resultado === "expirada") {
    if (podeGravar) {
      atual.status           = "inactive";
      atual.last_verified_at = agora;
      atual.error_message    = `Sessão expirada no eCAC (detectada pelo keepalive em ${agora})`;
      sessions.gravar(caminho, atual);
    }
    return r;
  }
  if (r.resultado !== "viva") return r;

  const esperado = _soDigitos(data.cnpj);
  if (esperado && r.titular.cnpj !== esperado) {
    if (podeGravar) {
      atual.status        = "inactive";
      atual.error_message = `Keepalive: titular logado é ${r.titular.texto}, não o CNPJ ${data.cnpj} desta session`;
      sessions.gravar(caminho, atual);
    }
    return { ...r, resultado: "titular_diferente", detalhe: r.titular.texto };
  }

  if (podeGravar) {
    if (r.cookies) {
      r.renovados   = r.cookies.filter((c) => !atual.cookies.some((o) => o.nome === c.nome && o.valor === c.valor)).length;
      atual.cookies = r.cookies;
    } else {
      r.renovados = _aplicarSetCookie(atual.cookies, r.setCookies);
    }
    atual.total_cookies     = atual.cookies.length;
    atual.last_keepalive_at = agora;
    atual.last_verified_at  = agora;
    // Sessão viva prova que o certificado não está bloqueado: some a marca de lotado
    atual.indisponivel      = null;
    sessions.gravar(caminho, atual);
  }
  return r;
}

/** Uma volta por todas as sessions ativas (uma de cada vez). null = já há uma rodando. */
async function rodada({ gravar = true } = {}) {
  if (_emRodada) return null;
  _emRodada = true;
  const resumo = [];
  try {
    for (const caminho of sessions.listarArquivosSessions()) {
      const data = sessions.lerSession(caminho);
      if (!sessions.sessionDisponivel(data)) continue;
      if (loginManual.statusJob(data.id)) continue;   // login em andamento: não disputa o arquivo
      try {
        const r = await _manter(caminho, data, gravar);
        resumo.push({ id: data.id, nome: data.nome, ...r });
      } catch (e) {
        resumo.push({ id: data.id, nome: data.nome, resultado: "erro", detalhe: e.message });
      }
      await new Promise((ok) => setTimeout(ok, 2000));
    }
  } finally {
    _emRodada = false;
  }
  if (resumo.length) {
    console.log(`[Keepalive] ${resumo.map((s) =>
      `${s.nome}: ${s.resultado} [${s.via || "?"}]${s.renovados ? ` (+${s.renovados} cookies)` : ""}` +
      (s.resultado === "viva" ? "" : ` — ${s.detalhe}`)).join(" | ")}`);
  }
  return resumo;
}

/**
 * "Sair com Segurança" no eCAC com os cookies da session: encerra a sessão no servidor
 * e libera a vaga do certificado (sessão velha ocupando vaga = 93003 no login novo).
 * Melhor esforço: nunca lança, desiste em 10s.
 */
async function sairComSeguranca(data) {
  if (!data?.cookies?.length) return "sem cookies";
  const pedido = _get(sessions.cookieHeader(data.cookies), `https://${HOST}/autenticacao/Login/Logout`)
    .then((r) => `HTTP ${r.status}`)
    .catch((e) => `erro: ${e.message}`);
  const limite = new Promise((ok) => setTimeout(() => ok("sem resposta em 10s"), 10_000));
  return Promise.race([pedido, limite]);
}

function iniciar() {
  if (!ATIVO) {
    console.log("[Keepalive] Desligado (KEEPALIVE=0)");
    return;
  }
  console.log(`[Keepalive] F5 nas sessions ativas a cada ${INTERVALO_S}s`);
  setTimeout(() => rodada().catch((e) => console.error("[Keepalive] Falha:", e.message)), 30_000).unref();
  setInterval(() => rodada().catch((e) => console.error("[Keepalive] Falha:", e.message)), INTERVALO_S * 1000).unref();
}

module.exports = { iniciar, rodada, sairComSeguranca };
