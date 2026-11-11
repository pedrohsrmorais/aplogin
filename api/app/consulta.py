"""
consulta.py
===========
"O CNPJ X existe em alguma base?"

1. Verifica todas as sessões (cada verificação já lê a aba "Recebidas").
2. Procura o CNPJ/CPF nas listas das sessões ativas.
3. Responde em qual certificado ele está, com a empresa, a validade e a situação.

Se alguma sessão estiver inativa, a busca é feita nas ativas e a resposta avisa que
o resultado pode estar incompleto (campo "completo": false).
"""

from . import certificados, config, session_status
from .certificados import formatar_documento, so_digitos

# Situação "melhor" primeiro quando o CNPJ aparece em mais de um certificado
_ORDEM_SITUACAO = {"ativa": 0, "pendente": 1}


def _ordem(r: dict):
    return (_ORDEM_SITUACAO.get((r.get("situacao") or "").lower(), 9), r.get("validade_iso") or "")


def _frase(r: dict) -> str:
    cert = r["certificado"]
    return (f"Está no certificado {cert['nome']} ({cert['cnpj']}): a empresa se chama "
            f"{r['empresa'] or '(sem nome)'}, a validade é {r['validade'] or '(sem validade)'} "
            f"e a situação atual é {r['situacao'] or '(sem situação)'}.")


async def consultar(documento: str, forcar: bool = False, desde_ts: float | None = None,
                    ao_concluir=None) -> dict:
    """forcar sem desde_ts = lê tudo agora; desde_ts = aceita leituras iniciadas depois dele
    (jobs da mesma leva compartilham a leitura); sem forcar = cache de CONSULTA_CACHE_S."""
    alvo = so_digitos(documento)
    max_idade = 0 if forcar else config.CONSULTA_CACHE_S
    sessoes = await session_status.verificar_todas(
        max_idade_s=max_idade, desde_ts=desde_ts if forcar else None, ao_concluir=ao_concluir)

    ativas, inativas, resultados = [], [], []
    for cert in certificados.listar():
        s = sessoes[cert["id"]]
        ident = certificados.identificacao(cert)
        if s.get("status") != "active":
            inativas.append({**ident, "status": s.get("status"), "motivo": s.get("motivo")})
            continue
        ativas.append(ident)
        for r in s.get("recebidas") or []:
            if r.get("documento_digitos") == alvo:
                resultados.append({
                    "certificado":   ident,
                    "empresa":       r.get("nome"),
                    "documento":     r.get("documento"),
                    "validade":      r.get("validade"),
                    "validade_iso":  r.get("validade_iso"),
                    "situacao":      r.get("situacao"),
                    "verificado_em": s.get("last_check_at"),
                })

    resultados.sort(key=_ordem)
    completo = not inativas
    doc_fmt  = formatar_documento(alvo)
    if resultados:
        mensagem = " ".join(_frase(r) for r in resultados)
    else:
        mensagem = f"O {'CNPJ' if len(alvo) == 14 else 'CPF'} {doc_fmt} não está em nenhuma das sessões ativas."
    if not completo:
        nomes = ", ".join(i["nome"] for i in inativas)
        mensagem += f" Atenção: {len(inativas)} sessão(ões) inativa(s) não foram consultadas ({nomes})."

    return {
        "ok":         True,
        "documento":  doc_fmt,
        "encontrado": bool(resultados),
        "completo":   completo,
        "mensagem":   mensagem,
        "resultados": resultados,
        "sessoes":    {"total": len(sessoes), "ativas": ativas, "inativas": inativas},
    }
