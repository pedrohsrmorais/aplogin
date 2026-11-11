"""
diario.py
=========
Diário de "desfazer" de tudo que o aplogin grava em cnpj_certificados.

Cada gravação no banco passa por aqui ANTES e DEPOIS:
  antes   a linha completa como estava no banco (ou "não existia") — gravada no disco antes
          do UPSERT/UPDATE (se a API cair no meio, o "antes" já está salvo)
  depois  a linha como ficou (lida de volta do banco logo depois de gravar), ou o erro

Um diário por execução em PRODUÇÃO (id = id da execução) e um por "gravar selecionados"
de uma simulação (id = apl-AAAAMMDD-HHMMSS-xxxx). Arquivos em DATA_DIR/rpa_proc/desfazer/:
  indice.json        resumo de cada diário (tipo, quando, quem, de qual simulação, contagens)
  <id>.jsonl         as entradas (antes / depois / desfeito), só acrescentadas, nunca reescritas

Desfazer (do fim para o começo):
  a linha foi INSERIDA pelo aplogin   → apaga
  a linha foi ATUALIZADA              → volta todos os campos ao "antes"
  a linha mudou depois do aplogin (outro processo, ex.: o RPA antigo) → CONFLITO: não mexe
O mesmo diário vira um script SQL de desfazer (sql()), para rodar no Supabase sem o aplogin.
"""

import json
import logging
import os
import threading
from datetime import datetime
from uuid import uuid4

from . import banco as banco_mod
from . import registro

logger = logging.getLogger("rpa_proc")
_lock = threading.Lock()
_contador: dict[str, int] = {}          # último número de entrada de cada diário

OPS = {"upsert": "upsert", "status": "status Ativa (Validar Em Análise)"}


def pasta():
    p = registro.pasta() / "desfazer"
    p.mkdir(parents=True, exist_ok=True)
    return p


def novo_id_aplicacao() -> str:
    return "apl-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:4]


def _indice() -> dict:
    try:
        return json.loads((pasta() / "indice.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _gravar_indice(ind: dict):
    caminho = pasta() / "indice.json"
    tmp = caminho.with_suffix(".tmp")
    tmp.write_text(json.dumps(ind, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, caminho)


def _anexar(diario_id: str, dados: dict):
    """Acrescenta uma linha ao diário e força a ida ao disco (é o que permite desfazer)."""
    with open(pasta() / f"{diario_id}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": registro.agora_iso(), **dados}, ensure_ascii=False, default=str) + "\n")
        f.flush()
        os.fsync(f.fileno())


def abrir(diario_id: str, tipo: str, por: str | None = None, simulacao: str | None = None,
          descricao: str | None = None):
    """Registra o diário no índice (uma vez). tipo: "execucao" (produção) ou "aplicacao"."""
    with _lock:
        ind = _indice()
        if diario_id not in ind:
            ind[diario_id] = {"id": diario_id, "tipo": tipo, "criado_em": registro.agora_iso(), "por": por,
                              "simulacao": simulacao, "descricao": descricao}
            _gravar_indice(ind)


def antes(diario_id: str, op: str, chave: tuple, linha_antes: dict | None, linha_nova: dict | None = None,
          documento: str | None = None, nome: str | None = None) -> int:
    """Salva o "antes" de uma gravação. Retorna o número da entrada (para o depois())."""
    with _lock:
        if diario_id not in _contador:
            _contador[diario_id] = sum(1 for e in _ler(diario_id) if e.get("tipo") == "antes")
        _contador[diario_id] += 1
        n = _contador[diario_id]
        _anexar(diario_id, {"tipo": "antes", "n": n, "op": op,
                            "chave": dict(zip(banco_mod.CHAVE, chave)), "antes": linha_antes,
                            "enviado": linha_nova, "documento": documento, "nome": nome})
    return n


def depois(diario_id: str, n: int, ok: bool, linha_depois: dict | None = None, erro: str | None = None):
    with _lock:
        _anexar(diario_id, {"tipo": "depois", "n": n, "ok": ok, "depois": linha_depois, "erro": erro})


def _ler(diario_id: str) -> list[dict]:
    try:
        with open(pasta() / f"{diario_id}.jsonl", encoding="utf-8") as f:
            return [json.loads(linha) for linha in f if linha.strip()]
    except FileNotFoundError:
        return []


def entradas(diario_id: str) -> list[dict]:
    """As gravações do diário (uma por "antes"), com o depois e se já foi desfeita."""
    por_n: dict[int, dict] = {}
    for e in _ler(diario_id):
        if e["tipo"] == "antes":
            por_n[e["n"]] = {**e, "gravado": None, "depois": None, "erro": None, "desfeito": None}
        elif e["n"] in por_n and e["tipo"] == "depois":
            por_n[e["n"]].update({"gravado": e["ok"], "depois": e.get("depois"), "erro": e.get("erro")})
        elif e["n"] in por_n and e["tipo"] == "desfeito":
            por_n[e["n"]]["desfeito"] = {k: e.get(k) for k in ("ts", "por", "resultado", "motivo")}
    lista = sorted(por_n.values(), key=lambda x: x["n"])
    for e in lista:
        e.pop("tipo", None)
        e["acao"] = ("inseriu" if e["antes"] is None else
                     "status" if e["op"] == "status" else
                     "atualizou")
        e["campos"] = (sorted(banco_mod.diferencas_completas(e["antes"], e["depois"] or e.get("enviado") or {}))
                       if e["antes"] is not None else [])
    return lista


def _resumo(diario_id: str, info: dict) -> dict:
    lista = entradas(diario_id)
    gravadas = [e for e in lista if e["gravado"]]
    desfeitas = [e for e in gravadas if e["desfeito"] and e["desfeito"]["resultado"] == "ok"]
    return {**info, "gravacoes": len(gravadas), "falhas": sum(1 for e in lista if e["gravado"] is False),
            "sem_confirmacao": sum(1 for e in lista if e["gravado"] is None),
            "inseridas": sum(1 for e in gravadas if e["acao"] == "inseriu"),
            "atualizadas": sum(1 for e in gravadas if e["acao"] != "inseriu"),
            "desfeitas": len(desfeitas),
            "sem_mudanca_pendentes": sum(1 for e in gravadas if sem_mudanca(e) and e not in desfeitas),
            "pendentes_desfazer": len(gravadas) - len(desfeitas)}


def listar(limite: int = 200) -> list[dict]:
    ind = _indice()
    return [_resumo(i, info) for i, info in sorted(ind.items(), key=lambda kv: kv[1]["criado_em"], reverse=True)][:limite]


def obter(diario_id: str) -> dict | None:
    info = _indice().get(diario_id)
    return _resumo(diario_id, info) if info else None


# ── Desfazer ──────────────────────────────────────────────────────────────────

SO_MARCACAO = {"atualizado_em", "origem"}


def sem_mudanca(e: dict) -> bool:
    """Gravação que não mudou nenhum dado: só trocou atualizado_em/origem (linha já existia)."""
    return e["antes"] is not None and set(e.get("campos") or []) <= SO_MARCACAO


def _desfaziveis(diario_id: str, itens: list[int] | None, so_sem_mudanca: bool = False) -> list[dict]:
    """Gravações que podem ser desfeitas, da última para a primeira. Inclui as sem confirmação
    (a API caiu entre gravar e ler de volta): o banco diz se a gravação aconteceu."""
    lista = [e for e in entradas(diario_id) if e["gravado"] is not False and not (
        e["desfeito"] and e["desfeito"]["resultado"] == "ok")]
    if itens:
        lista = [e for e in lista if e["n"] in set(itens)]
    if so_sem_mudanca:
        lista = [e for e in lista if sem_mudanca(e)]
    return list(reversed(lista))


def desfazer(diario_id: str, banco, itens: list[int] | None = None, aplicar: bool = False,
             por: str | None = None, so_sem_mudanca: bool = False) -> list[dict]:
    """Prévia (aplicar=False) ou execução do desfazer. Uma linha por gravação:
        restaurar / apagar     o que será (ou foi) feito
        conflito               a linha mudou depois do aplogin: não mexe
        sumiu                  a linha não existe mais no banco
        nao_gravou             gravação sem confirmação que não chegou ao banco (nada a desfazer)
    Síncrono (chame via asyncio.to_thread)."""
    estado: dict[tuple, dict | None] = {}          # linha "virtual" de cada chave, conforme desfaz
    saida = []
    for e in _desfaziveis(diario_id, itens, so_sem_mudanca):
        chave = tuple(e["chave"][c] for c in banco_mod.CHAVE)
        if chave not in estado:
            estado[chave] = banco.ler(*chave)
        atual = estado[chave]
        esperado = e["depois"]
        acao = "apagar" if e["antes"] is None else "restaurar"
        if esperado is None and not e["gravado"]:
            # Sem confirmação: só desfaz se o banco mostrar que a gravação aconteceu
            if e["antes"] is not None and banco_mod.mesma_linha(atual, e["antes"]):
                resultado = "nao_gravou"
            elif e["antes"] is None and atual is None:
                resultado = "nao_gravou"
            else:
                resultado = acao if atual is not None else "sumiu"
                esperado = atual
        elif atual is None:
            resultado = "sumiu"
        elif esperado is not None and not banco_mod.mesma_linha(atual, esperado):
            resultado = "conflito"
        elif esperado is None and not banco_mod.mesma_assinatura(atual, e.get("enviado")):
            resultado = "conflito"              # não deu para ler de volta: confere atualizado_em/origem
        else:
            resultado = acao
            esperado = esperado or atual
        item = {"n": e["n"], "op": e["op"], "documento": e.get("documento"), "nome": e.get("nome"),
                "chave": e["chave"], "acao_original": e["acao"], "resultado": resultado,
                "antes": e["antes"], "atual": atual}
        if resultado in ("apagar", "restaurar"):
            if aplicar:
                r = banco.restaurar(chave, e["antes"], esperado)
                item["resultado"] = r                     # ok (desfeito) / conflito / sumiu
                if r == "ok":
                    estado[chave] = e["antes"]
                with _lock:
                    _anexar(diario_id, {"tipo": "desfeito", "n": e["n"], "por": por,
                                        "resultado": "ok" if r == "ok" else r,
                                        "motivo": f"{resultado} ({e['acao']})"})
            else:
                estado[chave] = e["antes"]
        saida.append(item)
    return saida


# ── SQL de desfazer ───────────────────────────────────────────────────────────

def _literal(campo: str, valor) -> str:
    if valor is None:
        return "NULL"
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (int, float)):
        return str(valor)
    if campo in banco_mod.CAMPOS_JSON or isinstance(valor, (list, dict)):
        texto = json.dumps(valor, ensure_ascii=False).replace("'", "''")
        return f"'{texto}'::jsonb"
    return "'" + str(valor).replace("'", "''") + "'"


def sql(diario_id: str, so_sem_mudanca: bool = False) -> str:
    """Script SQL que desfaz o diário direto no Supabase (SQL Editor), sem o aplogin.
    Cada comando só mexe na linha se ela ainda estiver como o aplogin deixou."""
    info = _indice().get(diario_id) or {}
    linhas = [f"-- Desfazer {diario_id} ({info.get('tipo', '?')}, {info.get('criado_em', '?')}"
              + (f", por {info['por']}" if info.get("por") else "") + ")",
              f"-- Gerado pelo aplogin em {registro.agora_iso()}.",
              "-- Cada comando só mexe na linha se ela ainda estiver como o aplogin deixou (atualizado_em e origem).",
              "-- Se outro processo mudou a linha depois, o comando não afeta nada (0 linhas).",
              "BEGIN;", ""]
    total = 0
    for e in _desfaziveis(diario_id, None, so_sem_mudanca):
        depois = e["depois"] or e.get("enviado") or {}
        chave = e["chave"]
        onde = " AND ".join(f"{c} = {_literal(c, chave[c])}" for c in banco_mod.CHAVE)
        guarda = "".join(f" AND {c} = {_literal(c, depois.get(c))}" if depois.get(c) is not None else f" AND {c} IS NULL"
                         for c in ("atualizado_em", "origem") if c in depois)
        linhas.append(f"-- #{e['n']} {e.get('documento') or chave['cnpj']} {e.get('nome') or ''} · {e['acao']}")
        if e["antes"] is None:
            linhas.append(f"DELETE FROM cnpj_certificados WHERE {onde}{guarda};")
        else:
            sets = ", ".join(f"{c} = {_literal(c, e['antes'].get(c))}" for c in banco_mod.CAMPOS_RESTAURADOS)
            linhas.append(f"UPDATE cnpj_certificados SET {sets} WHERE {onde}{guarda};")
        linhas.append("")
        total += 1
    linhas += [f"-- {total} comando(s).", "COMMIT;", ""]
    return "\n".join(linhas)
