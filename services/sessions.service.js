/**
 * sessions.service.js
 * ===================
 * Leitura dos arquivos sessions/<id>.json — compartilhado pelos controllers.
 */

const fs   = require("fs");
const path = require("path");

const SESSIONS_DIR = path.resolve(__dirname, "../sessions");
const HOST_ECAC    = "cav.receita.fazenda.gov.br";

// Certificado lotado (eCAC 93003): por este tempo os pedidos recebem "indisponível"
// sem nova tentativa de login. Depois disso, o próximo pedido tenta logar de novo
// (sucesso libera; lotado de novo renova o prazo).
const LOTADO_ESPERA_S = parseInt(process.env.LOTADO_ESPERA_S || "1800", 10);

function lerSession(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf-8"));
  } catch (e) {
    console.error(`[Sessions] Erro ao ler session '${filePath}':`, e.message);
    return null;
  }
}

function listarArquivosSessions() {
  if (!fs.existsSync(SESSIONS_DIR)) {
    console.warn("[Sessions] Diretório sessions/ não encontrado:", SESSIONS_DIR);
    return [];
  }
  return fs
    .readdirSync(SESSIONS_DIR)
    .filter((f) => f.endsWith(".json"))
    .sort()
    .map((f) => path.join(SESSIONS_DIR, f));
}

const soDigitos = (v) => String(v ?? "").replace(/\D/g, "");

/**
 * Procura a session do certificado. Aceita:
 *   id da session (1–9) · CNPJ (com ou sem pontuação) · profile_key · empresa · nome · alias
 * Retorna { caminho, data } ou null.
 */
function procurarSession(chave) {
  const texto = String(chave ?? "").trim();
  if (!texto) return null;

  const cnpj = /^[\d./-]+$/.test(texto) ? soDigitos(texto) : "";
  if (cnpj.length !== 14 && /^\d+$/.test(texto)) {
    const caminho = path.join(SESSIONS_DIR, `${parseInt(texto, 10)}.json`);
    const data    = fs.existsSync(caminho) ? lerSession(caminho) : null;
    return data ? { caminho, data } : null;
  }

  const alvo = texto.toLowerCase();
  for (const caminho of listarArquivosSessions()) {
    const data = lerSession(caminho);
    if (!data) continue;
    if (cnpj.length === 14) {
      if (soDigitos(data.cnpj) === cnpj) return { caminho, data };
      continue;
    }
    const nomes = [data.profile_key, data.empresa, data.nome, ...(Array.isArray(data.aliases) ? data.aliases : [])];
    if (nomes.some((n) => n && String(n).toLowerCase() === alvo)) return { caminho, data };
  }
  return null;
}

/** Identificação do certificado para as respostas da API. */
function identificacao(data) {
  return {
    id:          data.id,
    nome:        data.nome,
    profile_key: data.profile_key || null,
    empresa:     data.empresa || null,
    cnpj:        data.cnpj || null,
    id_banco:    data.id_banco ?? null,
  };
}

function sessionDisponivel(data) {
  return !!(data && data.status === "active" && Array.isArray(data.cookies) && data.cookies.length > 0);
}

/** Cookies do eCAC no formato do header HTTP "Cookie" (nome=valor; ...). */
function cookieHeader(cookies) {
  return (cookies || [])
    .filter((c) => HOST_ECAC.endsWith(String(c.dominio || "").replace(/^\./, "")))
    .map((c) => `${c.nome}=${c.valor}`)
    .join("; ");
}

/**
 * Indisponibilidade gravada na session (campo "indisponivel", escrito pelo painel,
 * pela janela de login ou pela captura manual ao ver a tela 93003). null se livre.
 */
function indisponibilidade(data) {
  const ind = data?.indisponivel;
  if (!ind) return null;
  const desde = Date.parse(ind.desde) || Date.now();
  const novaTentativa = desde + LOTADO_ESPERA_S * 1000;
  return {
    motivo:            ind.motivo || "certificado_lotado",
    codigo_ecac:       ind.codigo_ecac || "93003",
    mensagem:          ind.mensagem || "certificado lotado (eCAC 93003)",
    desde:             ind.desde || null,
    origem:            ind.origem || null,
    nova_tentativa_em: new Date(novaTentativa).toISOString(),
    restante_s:        Math.max(0, Math.ceil((novaTentativa - Date.now()) / 1000)),
  };
}

/** Indisponível e ainda dentro do prazo sem nova tentativa de login. */
function bloqueio(data) {
  const ind = indisponibilidade(data);
  return ind && ind.restante_s > 0 ? ind : null;
}

// Escreve em .tmp e troca: o painel e o Python nunca leem o JSON pela metade
function _gravar(filePath, data) {
  const tmp = `${filePath}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(data, null, 2), "utf-8");
  fs.renameSync(tmp, filePath);
}

function marcarIndisponivel(filePath, data, mensagem, origem) {
  data.indisponivel = {
    motivo: "certificado_lotado", codigo_ecac: "93003", mensagem,
    desde: new Date().toISOString(), origem,
  };
  data.error_message = `Certificado lotado no eCAC (93003) — detectado em: ${origem}`;
  _gravar(filePath, data);
}

function liberar(filePath, data) {
  if (!data.indisponivel) return false;
  data.indisponivel = null;
  _gravar(filePath, data);
  return true;
}

function marcarUso(filePath, data) {
  try {
    data.last_used_at = new Date().toISOString();
    fs.writeFileSync(filePath, JSON.stringify(data, null, 2), "utf-8");
  } catch (e) {
    console.warn("[Sessions] Não foi possível atualizar last_used_at:", e.message);
  }
}

module.exports = {
  SESSIONS_DIR,
  lerSession,
  listarArquivosSessions,
  procurarSession,
  identificacao,
  sessionDisponivel,
  cookieHeader,
  marcarUso,
  indisponibilidade,
  bloqueio,
  marcarIndisponivel,
  liberar,
  gravar: _gravar,
  LOTADO_ESPERA_S,
};
