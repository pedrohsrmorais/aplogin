"""
banco.py
========
Tabela cnpj_certificados (Supabase), com as mesmas credenciais e o mesmo upsert do
RPA Proc Eletrônica:
  - Postgres direto (DB_USER, DB_PASSWORD, DB_HOST, DB_DATABASE|DB_NAME, DB_PORT)  — preferido
  - Supabase REST (NEXT_PUBLIC_SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY)           — alternativa
  - memória (RPA_PROC_BANCO=memoria) — só para testes

Chave: (cnpj, certificado_sessao, validade). data_procuracao e certificados_id usam
COALESCE (um valor vazio na extração nova não apaga o que já está gravado).
Funções síncronas: chame via asyncio.to_thread.

Desfazer (diario.py): restaurar() devolve a linha ao que era antes e apagar() remove uma linha
inserida. Os dois só mexem se a linha ainda estiver como o aplogin deixou (mesma_linha): se outro
processo mudou a linha depois, voltam "conflito" e não tocam nela.
"""

import json
import os
import urllib.parse
import urllib.request

CAMPOS = ["cnpj", "certificado_sessao", "nome_empresa", "status_procuracao", "validade", "todos_servicos",
          "servicos", "servicos_faltantes", "dados_cancelamento", "data_procuracao", "certificados_id",
          "atualizado_em", "origem"]
# Campos comparados para dizer se a linha mudou (atualizado_em/origem sempre mudam)
CAMPOS_COMPARADOS = ["nome_empresa", "status_procuracao", "todos_servicos", "servicos", "servicos_faltantes",
                     "dados_cancelamento", "data_procuracao", "certificados_id"]

SQL_UPSERT = """
    INSERT INTO cnpj_certificados
        (cnpj, certificado_sessao, nome_empresa, status_procuracao,
         validade, todos_servicos, servicos, servicos_faltantes,
         dados_cancelamento, data_procuracao, certificados_id,
         atualizado_em, origem)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (cnpj, certificado_sessao, validade) DO UPDATE SET
        nome_empresa = EXCLUDED.nome_empresa,
        status_procuracao = EXCLUDED.status_procuracao,
        todos_servicos = EXCLUDED.todos_servicos,
        servicos = EXCLUDED.servicos,
        servicos_faltantes = EXCLUDED.servicos_faltantes,
        dados_cancelamento = EXCLUDED.dados_cancelamento,
        data_procuracao = COALESCE(EXCLUDED.data_procuracao, cnpj_certificados.data_procuracao),
        certificados_id = COALESCE(EXCLUDED.certificados_id, cnpj_certificados.certificados_id),
        atualizado_em = EXCLUDED.atualizado_em,
        origem = EXCLUDED.origem
"""


def _normalizar(valor):
    """Valores do banco no mesmo formato da linha montada (datas em ISO, JSON em lista)."""
    if hasattr(valor, "isoformat"):
        return valor.isoformat()[:10] if not hasattr(valor, "hour") else valor.isoformat()
    if isinstance(valor, str) and valor[:1] in "[{":
        try:
            return json.loads(valor)
        except ValueError:
            return valor
    return valor


CHAVE = ("cnpj", "certificado_sessao", "validade")
CAMPOS_RESTAURADOS = [c for c in CAMPOS if c not in CHAVE]
CAMPOS_JSON = ("servicos", "servicos_faltantes")


def _comparavel(valor):
    """Valor normalizado para comparar duas leituras: vazio = None, data/hora = instante UTC."""
    valor = _normalizar(valor)
    if valor in ("", [], {}):
        return None
    if isinstance(valor, str) and len(valor) >= 19 and valor[4] == "-" and valor[10] in "T ":
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
        except ValueError:
            return valor
    return valor


def mesma_linha(a: dict | None, b: dict | None) -> bool:
    """As duas leituras são a mesma linha (todos os CAMPOS)? None = a linha não existe."""
    if a is None or b is None:
        return a is None and b is None
    return all(_comparavel(a.get(c)) == _comparavel(b.get(c)) for c in CAMPOS)


def mesma_assinatura(atual: dict | None, enviado: dict | None) -> bool:
    """A linha ainda tem o atualizado_em e a origem que o aplogin gravou? (quando não deu para
    ler a linha de volta depois de gravar)."""
    if atual is None or not enviado:
        return False
    return all(_comparavel(atual.get(c)) == _comparavel(enviado.get(c)) for c in ("atualizado_em", "origem"))


def diferencas_completas(antes: dict | None, depois: dict | None) -> set:
    """Campos (fora da chave) com valor diferente entre duas leituras da linha."""
    antes, depois = antes or {}, depois or {}
    return {c for c in CAMPOS_RESTAURADOS if c in depois and _comparavel(antes.get(c)) != _comparavel(depois.get(c))}


def diferencas(nova: dict, atual: dict | None) -> dict:
    """{campo: [antes, depois]} do que o upsert mudaria (respeitando os COALESCE)."""
    if atual is None:
        return {}
    dif = {}
    for campo in CAMPOS_COMPARADOS:
        antes, depois = _normalizar(atual.get(campo)), nova.get(campo)
        if campo in ("data_procuracao", "certificados_id") and depois is None:
            continue   # COALESCE: não apaga
        if isinstance(antes, list) and isinstance(depois, list) and sorted(map(str, antes)) == sorted(map(str, depois)):
            continue   # mesma lista em outra ordem não é mudança
        if (antes or None) != (depois or None) and antes != depois:
            dif[campo] = [antes, depois]
    return dif


class BancoPostgres:
    tipo = "postgres"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def _conn(self):
        import psycopg2
        return psycopg2.connect(**self.cfg, connect_timeout=15)

    def ler(self, cnpj, sessao, validade) -> dict | None:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {', '.join(CAMPOS)} FROM cnpj_certificados "
                        "WHERE cnpj = %s AND certificado_sessao = %s AND validade = %s",
                        (cnpj, sessao, validade))
            linha = cur.fetchone()
            return {k: _normalizar(v) for k, v in zip(CAMPOS, linha)} if linha else None

    def upsert(self, linhas: list[dict]):
        from psycopg2.extras import Json
        params = [tuple(Json(r[c]) if c in ("servicos", "servicos_faltantes") else r[c] for c in CAMPOS)
                  for r in linhas]
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.executemany(SQL_UPSERT, params)
            conn.commit()
        finally:
            conn.close()

    def atualizar_status(self, cnpj, sessao, validade, status, certificados_id, agora_iso, origem):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""UPDATE cnpj_certificados
                                  SET status_procuracao = %s, atualizado_em = %s,
                                      certificados_id = COALESCE(%s, certificados_id), origem = %s
                                WHERE cnpj = %s AND certificado_sessao = %s AND validade = %s""",
                            (status, agora_iso, certificados_id, origem, cnpj, sessao, validade))
            conn.commit()
        finally:
            conn.close()


    def existe_cnpj(self, cnpj, sessao) -> bool:
        """O CNPJ já tem alguma linha neste certificado (qualquer validade)?"""
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM cnpj_certificados WHERE cnpj = %s AND certificado_sessao = %s LIMIT 1",
                        (cnpj, sessao))
            return cur.fetchone() is not None

    def restaurar(self, chave: tuple, antes: dict | None, esperado: dict | None) -> str:
        """Volta a linha para `antes` (None = apaga) se ela ainda for igual a `esperado`.
        Retorna "ok", "conflito" (mudou depois) ou "sumiu" (não existe mais)."""
        from psycopg2.extras import Json
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT {', '.join(CAMPOS)} FROM cnpj_certificados "
                            "WHERE cnpj = %s AND certificado_sessao = %s AND validade = %s FOR UPDATE", chave)
                linha = cur.fetchone()
                atual = {k: _normalizar(v) for k, v in zip(CAMPOS, linha)} if linha else None
                if atual is None:
                    conn.rollback()
                    return "sumiu"
                if esperado is not None and not mesma_linha(atual, esperado):
                    conn.rollback()
                    return "conflito"
                if antes is None:
                    cur.execute("DELETE FROM cnpj_certificados "
                                "WHERE cnpj = %s AND certificado_sessao = %s AND validade = %s", chave)
                else:
                    sets = ", ".join(f"{c} = %s" for c in CAMPOS_RESTAURADOS)
                    valores = [Json(antes.get(c)) if c in CAMPOS_JSON and antes.get(c) is not None else antes.get(c)
                               for c in CAMPOS_RESTAURADOS]
                    cur.execute(f"UPDATE cnpj_certificados SET {sets} "
                                "WHERE cnpj = %s AND certificado_sessao = %s AND validade = %s", (*valores, *chave))
            conn.commit()
            return "ok"
        finally:
            conn.close()


class BancoRest:
    """Supabase via PostgREST (sem dependência extra: urllib da biblioteca padrão)."""
    tipo = "supabase_rest"

    def __init__(self, url: str, chave: str):
        self.base = url.rstrip("/") + "/rest/v1/cnpj_certificados"
        self.chave = chave

    def _req(self, metodo, query: str = "", corpo=None, prefer: str | None = None):
        cab = {"apikey": self.chave, "Authorization": f"Bearer {self.chave}", "Content-Type": "application/json"}
        if prefer:
            cab["Prefer"] = prefer
        dados = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(self.base + query, data=dados, method=metodo, headers=cab)
        with urllib.request.urlopen(req, timeout=30) as r:
            texto = r.read().decode() or "null"
        return json.loads(texto)

    def _filtro(self, cnpj, sessao, validade) -> str:
        q = urllib.parse.quote
        return f"cnpj=eq.{q(cnpj)}&certificado_sessao=eq.{q(sessao)}&validade=eq.{q(validade)}"

    def ler(self, cnpj, sessao, validade) -> dict | None:
        linhas = self._req("GET", f"?select={','.join(CAMPOS)}&{self._filtro(cnpj, sessao, validade)}")
        return {k: _normalizar(v) for k, v in linhas[0].items()} if linhas else None

    def upsert(self, linhas: list[dict]):
        # COALESCE do Postgres não existe no upsert REST: não envia campos vazios que não devem apagar
        corpo = [{k: v for k, v in r.items() if not (k in ("data_procuracao", "certificados_id") and v is None)}
                 for r in linhas]
        for grupo in ({tuple(sorted(c)) for c in corpo}):
            lote = [c for c in corpo if tuple(sorted(c)) == grupo]
            self._req("POST", "?on_conflict=cnpj,certificado_sessao,validade", lote,
                      prefer="resolution=merge-duplicates,return=minimal")

    def atualizar_status(self, cnpj, sessao, validade, status, certificados_id, agora_iso, origem):
        campos = {"status_procuracao": status, "atualizado_em": agora_iso, "origem": origem}
        if certificados_id is not None:
            campos["certificados_id"] = certificados_id
        self._req("PATCH", "?" + self._filtro(cnpj, sessao, validade), campos, prefer="return=minimal")


    def existe_cnpj(self, cnpj, sessao) -> bool:
        q = urllib.parse.quote
        linhas = self._req("GET", f"?select=cnpj&cnpj=eq.{q(cnpj)}&certificado_sessao=eq.{q(sessao)}&limit=1")
        return bool(linhas)

    def restaurar(self, chave: tuple, antes: dict | None, esperado: dict | None) -> str:
        """Igual ao do Postgres, mas lê e escreve em dois pedidos (o REST não tem transação)."""
        atual = self.ler(*chave)
        if atual is None:
            return "sumiu"
        if esperado is not None and not mesma_linha(atual, esperado):
            return "conflito"
        if antes is None:
            self._req("DELETE", "?" + self._filtro(*chave), prefer="return=minimal")
        else:
            self._req("PATCH", "?" + self._filtro(*chave), {c: antes.get(c) for c in CAMPOS_RESTAURADOS},
                      prefer="return=minimal")
        return "ok"


class BancoMemoria:
    """Só para testes (RPA_PROC_BANCO=memoria)."""
    tipo = "memoria"
    linhas: dict = {}

    def ler(self, cnpj, sessao, validade):
        r = self.linhas.get((cnpj, sessao, validade))
        return dict(r) if r else None

    def upsert(self, linhas):
        for r in linhas:
            chave = (r["cnpj"], r["certificado_sessao"], r["validade"])
            antiga = self.linhas.get(chave, {})
            nova = dict(r)
            for c in ("data_procuracao", "certificados_id"):
                if nova.get(c) is None:
                    nova[c] = antiga.get(c)
            self.linhas[chave] = nova

    def atualizar_status(self, cnpj, sessao, validade, status, certificados_id, agora_iso, origem):
        r = self.linhas.get((cnpj, sessao, validade))
        if r:
            r.update({"status_procuracao": status, "atualizado_em": agora_iso, "origem": origem})
            if certificados_id is not None:
                r["certificados_id"] = certificados_id

    def existe_cnpj(self, cnpj, sessao) -> bool:
        return any(k[0] == cnpj and k[1] == sessao for k in self.linhas)

    def restaurar(self, chave: tuple, antes: dict | None, esperado: dict | None) -> str:
        atual = self.ler(*chave)
        if atual is None:
            return "sumiu"
        if esperado is not None and not mesma_linha(atual, esperado):
            return "conflito"
        if antes is None:
            self.linhas.pop(tuple(chave), None)
        else:
            self.linhas[tuple(chave)] = dict(antes)
        return "ok"


def conectar():
    """Banco configurado no ambiente, ou None (sem banco: só simulação sem comparação)."""
    if os.getenv("RPA_PROC_BANCO") == "memoria":
        return BancoMemoria()
    pg = {
        "user": os.getenv("DB_USER"), "password": os.getenv("DB_PASSWORD"), "host": os.getenv("DB_HOST"),
        "dbname": os.getenv("DB_DATABASE") or os.getenv("DB_NAME"), "port": int(os.getenv("DB_PORT") or 5432),
    }
    if pg["user"] and pg["password"] and pg["host"] and pg["dbname"]:
        return BancoPostgres(pg)
    url, chave = os.getenv("NEXT_PUBLIC_SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if url and chave:
        return BancoRest(url, chave)
    return None
