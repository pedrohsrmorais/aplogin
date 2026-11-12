"""
regras.py
=========
Regras de negócio do RPA Proc Eletrônica, PORTADAS SEM ALTERAÇÃO de
rpa_proc_eletronica (src/core/data_processor.py e src/workflow/workflow_proc.py):
auditoria de serviços autorizados, "todos os serviços", dados do cancelamento,
início da vigência e data do rodapé do documento.

Funções puras (sem navegador nem banco). Única diferença do original: auditar_servicos
não altera a lista recebida (copia antes) — o resultado é o mesmo.
NÃO edite as regras aqui sem alinhar com o negócio: elas definem o que vai para o banco.
"""

import difflib
import logging
import re
import unicodedata
from datetime import datetime
from functools import lru_cache

logger = logging.getLogger("rpa_proc.regras")

LIMIAR_FUZZY = 0.82


TEXTO_TODOS_SERVICOS = "Todos os serviços existentes e os que vierem a permitir autorização de acesso, para todos os fins de representação legal, inclusive confissão de débitos, durante o período de validade da autorização."


TEXTOS_TODOS_SERVICOS_VARIANTES = [
    TEXTO_TODOS_SERVICOS,
    "Todos os serviços existentes e os que vierem a ser disponibilizados no sistema de Procurações Eletrônicas (destinados ao tipo do Outorgante - PF ou PJ), para todos os fins, inclusive confissão de débitos, durante o período de validade da procuração.",
]


def texto_indica_todos_servicos(texto):
    """Retorna True se o texto contém qualquer uma das variantes de 'todos os serviços'."""
    alvo = normalizar_texto(texto)
    if not alvo:
        return False
    for variante in TEXTOS_TODOS_SERVICOS_VARIANTES:
        if normalizar_texto(variante) in alvo:
            return True
    # Fallback tolerante: redações novas/variações que ainda não estão na lista.
    # Exige "todos os servicos" + um marcador de cláusula para evitar falso-positivo.
    if re.search(r"todos os servicos", alvo) and re.search(
        r"todos os fins|confissao de debitos|periodo de validade", alvo
    ):
        return True
    return False


SERVICOS_MESTRE = [
    "eSocial - Download",
    "eSocial - Download Doméstico",
    "eSocial - Grupo Acesso WEB",
    "eSocial - Grupo Desligamento",
    "eSocial - Grupo Especial",
    "eSocial - Grupo Preliminar",
    "eSocial - Grupo Rotinas",
    "eSocial - Grupo SST",
    "Acessar o sistema DCTFWeb",
    "Acessar o Programa Especial de Regularização Tributária - PERT",
    "Acessar Programa Especial de Regularização Tributária - PERT - Débito Previdenciário",
    "Acessar PER/DCOMP WEB",
    "Consulta Pendências - Inclusão no Cadin/Sisbacen pela RFB",
    "Contribuinte Diferenciado - Consulta Participação no Acompanhamento Diferenciado",
    "CHATRFB - Todos os serviços disponíveis no canal de atendimento",
    "Cópia de Declaração",
    "Declarações - DCTF (Acesso ao conteúdo da declaração, extrato e 2a via do recibo)",
    "Declarações - DIPJ/PJ Simplificada (Acesso ao conteúdo da declaração, extrato e 2a via do recibo)",
    "Declarações - DIRF (Acesso ao conteúdo da declaração, extrato e 2a via do recibo)",
    "Desistência de Parcelamentos Anteriores",
    "Download da Escrituração Contábil Digital (SPED-ECD) utilizando o Receitanet Bx",
    "Download da Escrituração Fiscal Digital (SPED-EFD) utilizando o Receitanet Bx",
    "Download de EFD-PIS/Cofins através do ReceitaNetBX",
    "Download do Controle Fiscal Contábil de Transição (SPED-FCONT) utilizando o Receitanet Bx",
    "Extrato Malha Fiscal Pessoa Jurídica",
    "EFD - Reinf - Geral",
    "EFD-REINF RH-Perfil Recursos Humanos",
    "Fontes Pagadoras",
    "Intimação DCTF",
    "Isenções e Regimes Especiais",
    "Notificações e Autos relativos à entrega de declarações",
    "Notificações em Auditoria de Compensação em GFIP",
    "Pagamento e Parcelamento Lei nº 12.996/2014",
    "Pagamentos - Comprovante de Arrecadação",
    "Pagamentos - Retificação de Documento de Arrecadação - Redarf Net",
    "Processos Digitais",
    "Programa de Regularização Tributária-Débitos Previdenciários",
    "Programa de Regularização Tributária-Demais Débitos",
    "PER/DCOMP - Consulta Análise Preliminar/Autorregularização",
    "PER/DCOMP - Consulta Despacho Decisório",
    "PER/DCOMP - Consulta Intimação",
    "PER/DCOMP - Consulta Processamento",
    "PGF - Consulta Débitos inscritos a partir de 01/11/2012",
    "PGFN - Consulta Débitos inscritos a partir de 01/11/2012",
    "Recuperação de Ajustes/Saldos do Controle Fiscal Contábil de Transição (FCONT)",
    "Situação Fiscal do Contribuinte",
    "SPED-ECF-Download - Download via ReceitanetBX da Escrituração Contábil Fiscal",
]


def normalizar_texto(texto):
    """Remove acentos, converte para minúsculas e limpa espaços."""
    if not texto:
        return ""
    # Normaliza para decompor caracteres acentuados
    texto = unicodedata.normalize("NFKD", texto)
    # Remove os acentos e converte para minúsculas
    texto = "".join([c for c in texto if not unicodedata.combining(c)]).lower()
    # Remove espaços extras e pontuação básica
    return re.sub(r"\s+", " ", texto).strip()


def normalizar_para_match(texto):
    """
    Normalização agressiva para casar serviços em texto de PDF: sem acento,
    minúsculo e mantém APENAS [a-z0-9] (descarta TODO whitespace e pontuação).
    Isso neutraliza quebras de linha, hifenização e espaços perdidos que o PDF
    introduz — onde o `in` por substring exata falhava.
    """
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]", "", texto)


def _cobertura_fuzzy(s_norm, texto_norm):
    """
    Fração do nome do serviço (s_norm) coberta pelo maior bloco contíguo casado
    dentro de texto_norm. Usa difflib (stdlib). Medir a cobertura do nome INTEIRO
    — e não o ratio diluído do documento — mantém o falso-positivo baixo.
    """
    if not s_norm or not texto_norm:
        return 0.0
    sm = difflib.SequenceMatcher(None, s_norm, texto_norm, autojunk=False)
    bloco = sm.find_longest_match(0, len(s_norm), 0, len(texto_norm))
    return bloco.size / len(s_norm)



@lru_cache(maxsize=8)
def _servicos_ambiguos(servicos):
    """
    Conjunto de serviços "quase idênticos" a outro da lista (ex.: 'PGF …' vs
    'PGFN …', que diferem por 1 char e compartilham um sufixo longo). Para esses,
    o fuzzy não consegue discriminar, então exigimos substring EXATA. `servicos`
    deve ser uma tupla (hashable) para o cache funcionar.
    """
    norms = [(s, normalizar_para_match(s)) for s in servicos]
    amb = set()
    for i, (sa, na) in enumerate(norms):
        for j, (sb, nb) in enumerate(norms):
            if i == j or not na or not nb:
                continue
            if na in nb or _cobertura_fuzzy(na, nb) >= 0.90:
                amb.add(sa)
                amb.add(sb)
    return amb



@lru_cache(maxsize=8)
def _mapa_supersets(servicos):
    """
    Mapa {serviço: (irmãos cujo nome CONTÉM este como substring)}. Ex.: 'eSocial -
    Download' está contido em 'eSocial - Download Doméstico'. Usado para não marcar
    o nome curto quando só o longo aparece no texto (contagem de ocorrências).
    """
    norms = [(s, normalizar_para_match(s)) for s in servicos]
    mapa = {}
    for sa, na in norms:
        if not na:
            continue
        sup = tuple(sb for sb, nb in norms if sb != sa and nb and na in nb and na != nb)
        if sup:
            mapa[sa] = sup
    return mapa


def _servico_presente(s_original, texto_norm, ambiguos=frozenset(), supersets=None):
    """
    True se o serviço está no texto. Substring exata agressiva (já resolve quebras
    de linha, pois a normalização remove whitespace). Para nomes contidos em um
    irmão mais longo, exige ocorrências além das explicadas pelo irmão. Fuzzy só
    entra para nomes NÃO ambíguos (tolerância a OCR sem confundir 'PGF'/'PGFN').
    """
    s_norm = normalizar_para_match(s_original)
    if not s_norm:
        return False
    if s_norm in texto_norm:
        sup = (supersets or {}).get(s_original)
        if not sup:
            return True
        # Só conta como presente se aparecer mais vezes que a soma dos irmãos
        # que o contêm (senão, todas as ocorrências são "explicadas" pelo longo).
        ocorr = texto_norm.count(s_norm)
        ocorr_sup = sum(texto_norm.count(normalizar_para_match(x)) for x in sup)
        return ocorr > ocorr_sup
    if s_original in ambiguos:
        return False
    return _cobertura_fuzzy(s_norm, texto_norm) >= LIMIAR_FUZZY


def auditar_servicos(lista_extraida, texto_completo_modal, servicos_referencia):
    """
    Compara os serviços extraídos com a referência.
    lista_extraida: lista de strings (itens do <ol>)
    texto_completo_modal: string completa do modal para checar "Todos os serviços"
    Retorna (situacao_servicos, servicos_faltantes)
    """
    lista_extraida = list(lista_extraida or [])   # aplogin: não altera a lista de quem chamou
    # 1. Checa se são todos os serviços (suporta múltiplas redações)
    if texto_indica_todos_servicos(texto_completo_modal):
        return "Todos os serviços", "Nenhum"

    # 2. Se não forem todos, processamos a lista detalhada
    faltantes = []

    # Guarda: texto muito curto indica falha na extração do clipboard — não marcar tudo como faltante
    if not lista_extraida and len(texto_completo_modal) < 200:
        logger.warning(
            f"Texto extraído muito curto ({len(texto_completo_modal)} chars). "
            "Impossível auditar serviços — marcando como extração incompleta."
        )
        return "Extração incompleta", "Indisponível"

    if not lista_extraida:
        # Fallback para "Ativa" (texto do documento aberto em nova aba).
        # Normalização AGRESSIVA (só [a-z0-9]) + match exato/fuzzy por serviço:
        # resiste a quebra de linha, hifenização e ruído de OCR.
        txt_norm = normalizar_para_match(texto_completo_modal)

        # Otimização opcional: fatiar a partir de "Serviços Autorizados" reduz
        # falso-positivo. Mas NÃO depende disso — se o cabeçalho não casar (OCR
        # ruim/quebra), varre o texto inteiro (a cobertura do nome inteiro segura).
        idx_autorizados = txt_norm.find(normalizar_para_match("Serviços Autorizados"))
        texto_busca = txt_norm[idx_autorizados:] if idx_autorizados != -1 else txt_norm

        chave = tuple(servicos_referencia)
        ambiguos = _servicos_ambiguos(chave)
        supersets = _mapa_supersets(chave)
        for s_original in servicos_referencia:
            if _servico_presente(s_original, texto_busca, ambiguos, supersets):
                lista_extraida.append(s_original)
            else:
                faltantes.append(s_original)
    else:
        # Lógica original para a lista extraída do modal (<ol>)
        ext_norm = [normalizar_texto(s) for s in lista_extraida]
        for s_original in servicos_referencia:
            s_norm = normalizar_texto(s_original)
            encontrado = False
            for s_ext in ext_norm:
                if s_norm in s_ext or s_ext in s_norm:
                    encontrado = True
                    break
            if not encontrado:
                faltantes.append(s_original)

    situacao = (
        "\n".join(lista_extraida) if lista_extraida else "Extração parcial via texto"
    )
    faltas = "\n".join(faltantes) if faltantes else "Nenhum"

    return situacao, faltas


def _texto_pdf_suficiente(texto):
    """Heurística: o texto extraído é bom o bastante para auditar serviços?"""
    if not texto or len(texto) < 200:
        return False
    norm = texto.lower()
    return ("servic" in norm or "serviço" in norm or "autoriza" in norm)


def _extrair_secao_cancelamento(texto_modal):
    """
    Extrai a seção 'Dados do Cancelamento' do texto do popup (Cancelada/Expirada).
    Retorna o texto da seção (até o próximo cabeçalho conhecido ou fim) ou "".
    """
    import re as _re

    if not texto_modal:
        return ""

    # Padrão tolerante: aceita "Dados do Cancelamento", "Dados de Cancelamento" etc.
    # Captura até o próximo cabeçalho conhecido OU fim do texto.
    match = _re.search(
        r"Dados\s+d[eo]\s+Cancelamento\s*[:\-]?\s*(.+?)(?:\n\s*(?:Vig[eê]ncia|Termos|Servi[cç]os|Fechar)|$)",
        texto_modal,
        flags=_re.IGNORECASE | _re.DOTALL,
    )
    if not match:
        # Fallback: pega tudo da palavra "Cancelamento" até o fim
        match = _re.search(
            r"Cancelamento\s*[:\-]?\s*(.+)$",
            texto_modal,
            flags=_re.IGNORECASE | _re.DOTALL,
        )
    if match:
        trecho = match.group(1).strip()
        # Limpa quebras de linha repetidas e espaços
        trecho = _re.sub(r"\s+", " ", trecho).strip()
        # Trunca em tamanho razoável (evita capturar lixo)
        return trecho[:500]
    return ""


def _extrair_inicio_vigencia(texto_modal):
    """
    Extrai a data de início da Vigência do modal de Autorização.
    Ex.: 'Vigência 08/07/2026 a 30/10/2026' -> date(2026, 7, 8).

    A Vigência é o único campo do modal no formato 'DD/MM/AAAA a DD/MM/AAAA';
    a primeira data é quando a procuração passa a valer (foi liberada).
    Retorna datetime.date ou None se não encontrar/parsear.
    """
    if not texto_modal:
        return None
    import re as _re
    from datetime import datetime as _dt

    # Preferência: ancorado em "Vigência"; fallback: qualquer intervalo de datas.
    m = _re.search(
        r"vig[eê]ncia\D*?(\d{2}/\d{2}/\d{4})\s*a\s*(\d{2}/\d{2}/\d{4})",
        texto_modal,
        flags=_re.IGNORECASE,
    ) or _re.search(
        r"(\d{2}/\d{2}/\d{4})\s*a\s*(\d{2}/\d{2}/\d{4})", texto_modal
    )
    if not m:
        return None
    try:
        return _dt.strptime(m.group(1), "%d/%m/%Y").date()
    except ValueError:
        return None


_MESES_PT = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11,
    "dezembro": 12,
}


def _extrair_data_rodape(texto):
    """
    Extrai a data por extenso do rodapé do documento de autorização.
    Ex.: 'JABOATAO DOS GUARARAPES, 8 de Julho de 2026.' -> date(2026, 7, 8).

    O rodapé tem o formato 'CIDADE, <dia> de <mês> de <ano>'. É CRÍTICO não
    confundir com datas de referências legais no corpo do documento — sobretudo
    'Medida Provisória nº 2.200-2, de 24 de agosto de 2001' (assinatura digital
    ICP-Brasil), que aparece DEPOIS do rodapé no PDF. Por isso a data válida é a
    que vem logo após um nome de cidade em MAIÚSCULAS seguido de vírgula (a data
    da MP vem após 'nº 2.200-2, de', que não é uma cidade).
    Retorna datetime.date ou None.
    """
    if not texto:
        return None
    import re as _re
    import unicodedata as _ud
    from datetime import date as _date

    def _mk(dia, mes_txt, ano):
        mes_norm = "".join(
            c for c in _ud.normalize("NFKD", mes_txt) if not _ud.combining(c)
        ).lower()
        mes = _MESES_PT.get(mes_norm)
        if not mes:
            return None
        try:
            return _date(int(ano), mes, int(dia))
        except ValueError:
            return None

    # 1) Preferência: 'CIDADE EM MAIÚSCULAS, <dia> de <mês> de <ano>'.
    #    A cidade é um trecho de letras maiúsculas/espaços; descarta a data da MP
    #    (precedida por 'nº 2.200-2, de', cujo token antes da vírgula tem dígitos).
    achados = _re.findall(
        r"[A-ZÀ-Þ][A-ZÀ-Þ.\s]*,\s*(\d{1,2})\s+de\s+([A-Za-zÀ-ÿ]+)\s+de\s+(\d{4})",
        texto,
    )
    if achados:
        d = _mk(*achados[-1])
        if d:
            return d

    # 2) Fallback: qualquer '<dia> de <mês> de <ano>' que NÃO venha logo após
    #    'de ' (evita 'MP nº 2.200-2, de 24 de agosto de 2001').
    achados = _re.findall(
        r"(?<!de )(\d{1,2})\s+de\s+([A-Za-zÀ-ÿ]+)\s+de\s+(\d{4})",
        texto,
        flags=_re.IGNORECASE,
    )
    if achados:
        return _mk(*achados[-1])
    return None


def _eh_cnpj(documento):
    """True se o documento (com ou sem máscara) tem 14 dígitos (CNPJ). CPF = 11."""
    return len(re.sub(r"\D", "", documento or "")) == 14


# ── Linha da tabela cnpj_certificados ────────────────────────────────────────
# Mesma transformação de salvar_resultado_supabase() do rpa_proc_eletronica.

SITUACOES_INCOMPLETAS = {"Extração incompleta", "Extração parcial via texto"}


def montar_linha(registro: dict, certificado_sessao: str, certificados_id, agora_iso: str, origem: str) -> dict | None:
    """registro: Status_Procuracao, De_Quem, CNPJ_CPF_Origem, Validade, Situacao_Servicos,
    Servicos_Faltantes, Dados_Cancelamento, Data_Procuracao (mesmos nomes do Excel do RPA)."""
    cnpj_raw = re.sub(r"\D", "", registro.get("CNPJ_CPF_Origem", "") or "")
    if not cnpj_raw:
        return None

    situacao = registro.get("Situacao_Servicos", "") or ""
    situacao_strip = situacao.strip()
    todos = situacao_strip == "Todos os serviços"
    if todos:
        servicos = ["TODOS"]
    elif situacao_strip in SITUACOES_INCOMPLETAS:
        servicos = []
    else:
        servicos = [s.strip() for s in situacao.split("\n") if s.strip()]

    faltantes_raw = registro.get("Servicos_Faltantes", "") or ""
    faltantes = [] if faltantes_raw.strip() == "Nenhum" else [s.strip() for s in faltantes_raw.split("\n") if s.strip()]

    dados_cancel = registro.get("Dados_Cancelamento", "")
    dados_cancel = dados_cancel.strip() if isinstance(dados_cancel, str) else ""
    if dados_cancel in ("", "N/A"):
        dados_cancel = None

    data_proc = registro.get("Data_Procuracao", "")
    data_proc = data_proc.strip() if isinstance(data_proc, str) else ""
    if data_proc in ("", "N/A", "NaT"):
        data_proc = None

    return {
        "cnpj":               cnpj_raw,
        "certificado_sessao": certificado_sessao,
        "certificados_id":    certificados_id,
        "nome_empresa":       registro.get("De_Quem", ""),
        "status_procuracao":  registro.get("Status_Procuracao", ""),
        "validade":           registro.get("Validade", ""),
        "todos_servicos":     todos,
        "servicos":           servicos,
        "servicos_faltantes": faltantes,
        "dados_cancelamento": dados_cancel,
        "data_procuracao":    data_proc,
        "atualizado_em":      agora_iso,
        "origem":             origem,
    }


def extracao_completa(situacao_servicos: str) -> bool:
    """Regra do cache do RPA (cnpj_ja_processado): extração vazia/parcial é re-tentada."""
    s = (situacao_servicos or "").strip()
    return bool(s) and s != "N/A" and s not in SITUACOES_INCOMPLETAS


# ── aplogin: serviços lidos do PDF pelo "Cód." ────────────────────────────────
# No PDF da procuração cada serviço autorizado vem como "Nome do serviço Cód.00146". Ler essa
# lista como está no PDF traz os nomes do portal (iguais aos do modal) e também os serviços que
# não estão na lista-mestre (ex.: "PGDAS-D - a partir de 01/2018"), que o casamento com a
# lista-mestre perdia.

RE_COD_SERVICO = re.compile(r"C[óo]d\.?\s*\d{3,6}", re.I)
_LIXO_PDF = [
    r"Consulte a p[áa]gina de autentica[çc][ãa]o[^.]*\.",
    r"\b[A-Z0-9]{4}\.[A-Z0-9]{4}\.[A-Z0-9]{4,6}\.[A-Z0-9]{4}\b(\s+no endere[çc]o\s+\S+)?",
    r"Documento de \d+ p[áa]gina\(s\) assinado digitalmente\.?",
    r"Pode ser consultado pelo c[óo]digo[^.]*\.?",
    r"https?://\S+",
]


def servicos_do_pdf(texto: str) -> list[str]:
    """Serviços da seção "Serviços Autorizados" do PDF, na ordem e com o nome do PDF.
    Lista vazia = o PDF não tem a lista com "Cód." (use a regra da lista-mestre)."""
    if not texto or not RE_COD_SERVICO.search(texto):
        return []
    t = re.sub(r"\s+", " ", texto)
    m = re.search(r"Servi[çc]os Autorizados:?", t, re.I)
    if m:
        t = t[m.end():]
    for padrao in _LIXO_PDF:
        t = re.sub(padrao, " ", t, flags=re.I)
    servicos = []
    for nome in re.findall(r"(.+?)\s*C[óo]d\.?\s*\d{3,6}", t, flags=re.I):
        nome = re.sub(r"^(\d+\.\s*)+", "", nome.strip(" -–;,.")).strip(" -–;,.")
        nome = re.sub(r"\s+", " ", nome)
        if nome and nome not in servicos:
            servicos.append(nome)
    return servicos


# Nomes da lista-mestre que o portal/PDF escreve de outro jeito
APELIDOS_SERVICOS = {
    "CHATRFB - Todos os serviços disponíveis no canal de atendimento": ["CHAT RFB e Receita Atende"],
}


def faltantes_da_lista(lista: list[str], servicos_referencia=SERVICOS_MESTRE) -> list[str]:
    """Serviços da lista-mestre que não estão na lista: mesmo casamento do modal (um nome contém o
    outro) e, se não casar, o casamento tolerante do PDF (nomes com redação um pouco diferente)."""
    ext_norm = [normalizar_texto(s) for s in lista]
    texto_norm = normalizar_para_match(" ".join(lista))
    chave = tuple(servicos_referencia)
    ambiguos, supersets = _servicos_ambiguos(chave), _mapa_supersets(chave)
    faltantes = []
    for s in servicos_referencia:
        s_norm = normalizar_texto(s)
        if any(s_norm in e or e in s_norm for e in ext_norm):
            continue
        if any(normalizar_texto(a) in e for a in APELIDOS_SERVICOS.get(s, []) for e in ext_norm):
            continue
        if _servico_presente(s, texto_norm, ambiguos, supersets):
            continue
        faltantes.append(s)
    return faltantes


def auditar_pdf(texto: str) -> tuple[str, str]:
    """Auditoria da fase Ativa no aplogin: "todos os serviços" → lista com "Cód." → lista-mestre."""
    if texto_indica_todos_servicos(texto):
        return "Todos os serviços", "Nenhum"
    lista = servicos_do_pdf(texto)
    if lista:
        faltantes = faltantes_da_lista(lista)
        return "\n".join(lista), ("\n".join(faltantes) if faltantes else "Nenhum")
    return auditar_servicos([], texto, SERVICOS_MESTRE)


# ── aplogin: uma linha por CNPJ + certificado com todas as Ativas ─────────────

def _data_validade(validade: str):
    try:
        return datetime.strptime((validade or "").strip(), "%d/%m/%Y")
    except ValueError:
        return datetime.min


def consolidar_ativas(linhas: list[dict], nomes: list[str], certificado_sessao: str, certificados_id,
                      agora_iso: str, origem: str) -> tuple[dict, int]:
    """Junta as Ativas de um CNPJ numa linha só:
        validade          a mais longa (chave da linha)
        serviços          de todas as Ativas, sem repetir ("todos os serviços" em qualquer uma = todos)
        faltantes         lista-mestre menos os serviços juntados
        data_procuracao   a mais recente
        nome_empresa      o da Ativa de validade mais longa
    Retorna (linha, índice da Ativa de validade mais longa)."""
    idx = max(range(len(linhas)), key=lambda i: (_data_validade(linhas[i]["validade"]),
                                                 linhas[i].get("data_procuracao") or ""))
    base = linhas[idx]
    todos = any(l.get("todos_servicos") for l in linhas)
    servicos: list[str] = []
    if not todos:
        for l in linhas:
            for s in l.get("servicos") or []:
                if s not in servicos:
                    servicos.append(s)
    datas = [l.get("data_procuracao") for l in linhas if l.get("data_procuracao")]
    linha = {
        **base,
        "certificado_sessao": certificado_sessao,
        "certificados_id": certificados_id if certificados_id is not None else base.get("certificados_id"),
        "nome_empresa": nomes[idx] if idx < len(nomes) and nomes[idx] else base.get("nome_empresa"),
        "status_procuracao": "Ativa",
        "todos_servicos": todos,
        "servicos": ["TODOS"] if todos else servicos,
        "servicos_faltantes": [] if todos else faltantes_da_lista(servicos),
        "dados_cancelamento": None,
        "data_procuracao": max(datas) if datas else None,
        "atualizado_em": agora_iso,
        "origem": origem,
    }
    return linha, idx
