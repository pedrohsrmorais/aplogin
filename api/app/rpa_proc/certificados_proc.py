"""
certificados_proc.py
====================
Nome de sessão de cada certificado na tabela cnpj_certificados, como o RPA Proc
Eletrônica já grava (src/core/certificados.py de lá). Faz parte da chave primária
(cnpj, certificado_sessao, validade): NÃO renomeie sem migrar os dados, ou as linhas duplicam.

A ligação com os certificados do aplogin é pelo id do banco (certificados.json → id_banco
= cnpj_certificados.certificados_id).
"""

# certificados_id (id_banco) → certificado_sessao
SESSAO_POR_ID_BANCO = {
    7:  "Studio Operacional",
    10: "Studio Agro",
    8:  "Studio Varejo",
    19: "Braga e Monteiro",
    11: "Space W",
    17: "Studio Bank",
    13: "Aliança",
    18: "Audit",
    9:  "Studio Store",
}


def sessao_do_certificado(cert: dict) -> tuple[str | None, int | None]:
    """(certificado_sessao, certificados_id) de um certificado do aplogin."""
    id_banco = cert.get("id_banco")
    return SESSAO_POR_ID_BANCO.get(id_banco), id_banco
