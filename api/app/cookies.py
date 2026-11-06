"""
cookies.py
==========
Normaliza os cookies recebidos para o formato do Playwright.

Aceita:
  - formato CDP/Playwright: name, value, domain, path, expires, httpOnly, secure, sameSite
  - formato antigo da API:  nome, valor, dominio, path, expira (ISO), http_only, secure, samesite
"""

from datetime import datetime

_SAMESITE = {"strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None"}


def _expires(c: dict) -> float:
    if isinstance(c.get("expires"), (int, float)):
        return float(c["expires"]) if c["expires"] > 0 else -1
    expira = c.get("expira")
    if expira:
        try:
            return datetime.fromisoformat(str(expira).replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return -1


def normalizar(cookies: list[dict]) -> list[dict]:
    saida = []
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        nome    = c.get("name", c.get("nome"))
        valor   = c.get("value", c.get("valor"))
        dominio = c.get("domain", c.get("dominio"))
        if not nome or valor is None or not dominio:
            continue
        secure   = bool(c.get("secure", False))
        samesite = _SAMESITE.get(str(c.get("sameSite", c.get("samesite")) or "").lower(), "Lax")
        if samesite == "None" and not secure:
            samesite = "Lax"   # o Chrome recusa SameSite=None sem Secure
        saida.append({
            "name":     str(nome),
            "value":    str(valor),
            "domain":   str(dominio),
            "path":     c.get("path") or "/",
            "expires":  _expires(c),
            "httpOnly": bool(c.get("httpOnly", c.get("http_only", False))),
            "secure":   secure,
            "sameSite": samesite,
        })
    return saida
