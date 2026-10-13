/**
 * sessions_ops.service.js
 * =======================
 * Versão read-only do sessions.service.js apontando para sessions_operations/.
 *
 * Funções de escrita (marcarUso, marcarIndisponivel, liberar, gravar) NÃO são
 * exportadas — o diretório operations é alimentado externamente (cópia / symlink
 * dos JSONs de sessions/) e esta API só lê e entrega cookies.
 */

const fs   = require("fs");
const path = require("path");

const SESSIONS_OPS_DIR = path.resolve(__dirname, "../sessions_operations");
const HOST_ECAC        = "cav.receita.fazenda.gov.br";

function lerSession(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf-8"));
  } catch (e) {
    console.error(`[SessionsOps] Erro ao ler '${filePath}':`, e.message);
    return null;
  }
}

function listarArquivosSessions() {
  if (!fs.existsSync(SESSIONS_OPS_DIR)) {
    console.warn("[SessionsOps] Diretório sessions_operations/ não encontrado:", SESSIONS_OPS_DIR);
    return [];
  }
  return fs
    .readdirSync(SESSIONS_OPS_DIR)
    .filter((f) => f.endsWith(".json"))
    .sort()
    .map((f) => path.join(SESSIONS_OPS_DIR, f));
}

const soDigitos = (v) => String(v ?? "").replace(/\D/g, "");

function procurarSession(chave) {
  const texto = String(chave ?? "").trim();
  if (!texto) return null;

  const cnpj = /^[\d./-]+$/.test(texto) ? soDigitos(texto) : "";
  if (cnpj.length !== 14 && /^\d+$/.test(texto)) {
    const caminho = path.join(SESSIONS_OPS_DIR, `${parseInt(texto, 10)}.json`);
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

function identificacao(data) {
  return {
    id:          data.id,
    nome:        data.nome,
    profile_key: data.profile_key || null,
    empresa:     data.empresa     || null,
    cnpj:        data.cnpj        || null,
    id_banco:    data.id_banco    ?? null,
  };
}

function sessionDisponivel(data) {
  return !!(data && data.status === "active" && Array.isArray(data.cookies) && data.cookies.length > 0);
}

function cookieHeader(cookies) {
  return (cookies || [])
    .filter((c) => HOST_ECAC.endsWith(String(c.dominio || "").replace(/^\./, "")))
    .map((c) => `${c.nome}=${c.valor}`)
    .join("; ");
}

module.exports = {
  SESSIONS_OPS_DIR,
  lerSession,
  listarArquivosSessions,
  procurarSession,
  identificacao,
  sessionDisponivel,
  cookieHeader,
};