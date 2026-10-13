/**
 * log.middleware.js
 * =================
 * Loga toda REQUEST que chega e a RESPONSE devolvida (status, tempo e um
 * resumo do corpo). Valores de cookie nunca vão para o log — só a contagem.
 */

let _seq = 0;

function _resumirCorpo(body) {
  if (!body || typeof body !== "object") return body;
  const copia = { ...body };
  if (Array.isArray(copia.cookies)) copia.cookies = `[${copia.cookies.length} cookies]`;
  if (copia.cookie_header) copia.cookie_header = `[${copia.cookie_header.length} caracteres]`;
  if (copia.dados && typeof copia.dados === "object") copia.dados = _resumirCorpo(copia.dados);
  return copia;
}

function logMiddleware(req, res, next) {
  const n      = ++_seq;
  const inicio = Date.now();
  console.log(`[HTTP #${n}] → REQUEST  ${req.method} ${req.originalUrl} | cliente ${req.ip}`);

  let corpo;
  const jsonOriginal = res.json.bind(res);
  res.json = (body) => {
    corpo = body;
    return jsonOriginal(body);
  };

  res.on("finish", () => {
    console.log(
      `[HTTP #${n}] ← RESPONSE ${res.statusCode} ${req.method} ${req.originalUrl} | ` +
      `${Date.now() - inicio}ms | ${JSON.stringify(_resumirCorpo(corpo)) ?? ""}`
    );
  });
  res.on("close", () => {
    if (!res.writableFinished) {
      console.log(`[HTTP #${n}] ✗ Cliente ${req.ip} fechou a conexão após ${Date.now() - inicio}ms (sem resposta)`);
    }
  });

  next();
}

module.exports = logMiddleware;
