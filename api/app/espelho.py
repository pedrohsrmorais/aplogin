"""
espelho.py
==========
Espelho dos CNPJs/CPFs de todos os certificados (GET /api/cnpjs).

Montado na hora a partir de:
  - a última lista "Recebidas" lida de cada certificado (cada leitura atualiza o espelho:
    "Verificar", keepalive, buscas da fila);
  - o registro das buscas (jobs.registro): quando cada documento foi procurado e, se não
    está em nenhum certificado, a busca que confirmou isso.
"""

import unicodedata

from . import certificados, jobs, store
from .certificados import so_digitos

_ORDEM_SITUACAO = {"ativa": 0, "pendente": 1}


def _norm(t) -> str:
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
    return " ".join(t.lower().split())


def montar(q: str | None = None) -> list[dict]:
    linhas: dict[str, dict] = {}
    for cert in certificados.listar():
        s = store.ler(cert["id"])
        ident = certificados.identificacao(cert)
        for r in s.get("recebidas") or []:
            d = r.get("documento_digitos")
            if not d:
                continue
            e = linhas.setdefault(d, {"documento": r["documento"], "digitos": d, "tipo": r.get("tipo"),
                                      "nome": r.get("nome"), "certificados": []})
            e["certificados"].append({
                "certificado":  ident,
                "empresa":      r.get("nome"),
                "validade":     r.get("validade"),
                "validade_iso": r.get("validade_iso"),
                "situacao":     r.get("situacao"),
                "lido_em":      s.get("last_check_at"),
                "sessao_ativa": s.get("status") == "active",
            })

    for d, c in jobs.registro().items():
        e = linhas.get(d)
        if e is None:
            e = linhas[d] = {"documento": c["documento"], "digitos": d, "tipo": "CNPJ" if len(d) == 14 else "CPF",
                             "nome": c.get("nome"), "certificados": []}
        e["consultado_em"]       = c.get("consultado_em")
        e["consulta_completa"]   = c.get("completo")
        e["sessoes_inativas"]    = c.get("sessoes_inativas") or []

    for e in linhas.values():
        e["certificados"].sort(key=lambda x: (_ORDEM_SITUACAO.get(_norm(x["situacao"]), 9),
                                              x["certificado"]["id"]))
        e["encontrado"] = bool(e["certificados"])
        lidos = [x["lido_em"] for x in e["certificados"] if x.get("lido_em")]
        e["lido_em"] = max(lidos) if lidos else None
        e["atualizado_em"] = max(filter(None, (e["lido_em"], e.get("consultado_em"))), default=None)

    resultado = list(linhas.values())
    if q and q.strip():
        digitos, texto = so_digitos(q), _norm(q)
        if len(digitos) >= 3 and len(digitos) >= len(q.replace(" ", "")) * 0.6:
            resultado = [e for e in resultado if digitos in e["digitos"]]
        else:
            resultado = [e for e in resultado if texto in _norm(e.get("nome")) or
                         any(texto in _norm(x["empresa"]) or texto in _norm(x["certificado"]["nome"])
                             for x in e["certificados"])]
    resultado.sort(key=lambda e: _norm(e.get("nome")))
    resultado.sort(key=lambda e: e.get("atualizado_em") or "", reverse=True)
    return resultado
