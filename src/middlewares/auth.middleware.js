/**
 * auth.middleware.js
 * ==================
 * Valida o secret enviado no header "x-api-secret" de cada requisição.
 * Rejeita com 401 caso o secret esteja ausente ou incorreto.
 */

const SECRET = process.env.API_SECRET || "naruto_ep_48_e_49";

/**
 * @param {import('express').Request}  req
 * @param {import('express').Response} res
 * @param {import('express').NextFunction} next
 */
function authMiddleware(req, res, next) {
  const secret = req.headers["x-api-secret"];

  if (!secret) {
    return res.status(401).json({
      ok: false,
      error: "Header 'x-api-secret' ausente",
    });
  }

  if (secret !== SECRET) {
    return res.status(401).json({
      ok: false,
      error: "Secret inválido",
    });
  }

  next();
}

module.exports = authMiddleware;