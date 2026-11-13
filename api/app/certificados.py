"""
certificados.py
===============
Os certificados digitais do grupo (certificados.json). Cada certificado tem VÁRIAS sessões na
API (sessão 1..N, padrão SESSOES_POR_CERTIFICADO = 5). Uma sessão é identificada pelo par
(id do certificado, número da sessão), ex.: certificado 8, sessão 3.
"""

import json
import re
from functools import lru_cache

from . import config


def so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def formatar_documento(valor) -> str:
    d = so_digitos(valor)
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return str(valor or "")


@lru_cache(maxsize=1)
def listar() -> list[dict]:
    with open(config.CERTIFICADOS_JSON, encoding="utf-8") as f:
        certs = json.load(f)
    return sorted(certs, key=lambda c: c["id"])


def obter(chave) -> dict | None:
    """Aceita id (1–9), CNPJ (com ou sem pontuação), profile_key, empresa ou nome."""
    texto = str(chave or "").strip()
    if not texto:
        return None
    digitos = so_digitos(texto)
    if texto.isdigit() and len(digitos) != 14:
        return next((c for c in listar() if c["id"] == int(texto)), None)
    if len(digitos) == 14 and re.fullmatch(r"[\d./-]+", texto):
        return next((c for c in listar() if so_digitos(c.get("cnpj")) == digitos), None)
    alvo = texto.lower()
    for c in listar():
        nomes = [c.get("profile_key"), c.get("empresa"), c.get("nome"), c.get("razao_social")]
        if any(n and str(n).lower() == alvo for n in nomes):
            return c
    return None


def total_sessoes(cert: dict) -> int:
    """Quantas sessões o certificado tem: o campo "sessoes" do certificados.json ou o padrão."""
    try:
        n = int(cert.get("sessoes") or config.SESSOES_POR_CERTIFICADO)
    except (TypeError, ValueError):
        n = config.SESSOES_POR_CERTIFICADO
    return max(1, min(n, 50))


def numeros_sessoes(cert: dict) -> list[int]:
    return list(range(1, total_sessoes(cert) + 1))


def todas_sessoes() -> list[tuple[dict, int]]:
    """(certificado, sessão) de todas as sessões, na ordem: certificado 1 sessões 1..N, certificado 2..."""
    return [(c, n) for c in listar() for n in numeros_sessoes(c)]


def identificacao(cert: dict) -> dict:
    """Resumo do certificado para as respostas da API."""
    return {
        "id":           cert["id"],
        "nome":         cert.get("nome"),
        "razao_social": cert.get("razao_social"),
        "cnpj":         formatar_documento(cert.get("cnpj")),
        "profile_key":  cert.get("profile_key"),
        "sessoes":      total_sessoes(cert),
        # id do certificado no banco do grupo (cnpj_certificados.certificados_id): o aprap usa
        "id_banco":     cert.get("id_banco"),
    }
