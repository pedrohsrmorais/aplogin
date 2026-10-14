"""
login_manual_job.py
===================
Job de login disparado pela API quando um cliente pede um certificado que não
tem session ativa. Roda numa janela de cmd própria, onde dá para acompanhar:

  - os logs do login (Chrome aberto, URL atual, captura dos cookies)
  - a troca de mensagens da API: cada REQUEST que chegou esperando este
    certificado e a RESPONSE que a API devolveu ao cliente

Modos (a API escolhe pelo horário):
    manual      Um humano resolve o captcha e seleciona o certificado.
    automatico  standalone_login.executar_login() faz tudo (captcha pelo serviço,
                certificado pela posição na lista) — para quando não há operador.

Fluxo:
    1. Login (manual ou automático) até cav.receita.fazenda.gov.br/ecac
    2. Confere lotação (93003) e o CNPJ do titular
    3. Salva em sessions/<id>.json (status active) — a API devolve ao cliente

Comunicação com a API (arquivos em python/logs/):
    login_manual_<job>_api.log      ← API escreve REQUEST/RESPONSE (esta janela mostra)
    login_manual_<job>.status.json  → este job escreve rodando/ok/falhou (a API lê)

Uso (normalmente chamado pela API):
    python login_manual_job.py --session-id 3 --job-id a1b2c3d4
"""

import argparse
import ctypes
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import captura_manual as captura
import chrome_perfis

LOGS_DIR = Path(__file__).parent / "logs"

parser = argparse.ArgumentParser(description="Login manual de uma session eCAC")
parser.add_argument("--session-id", type=int, required=True)
parser.add_argument("--job-id", required=True)
parser.add_argument("--timeout", type=int, default=900,
                    help="Tempo máx. (s) para concluir o login (no automático: para de iniciar tentativas)")
parser.add_argument("--modo", choices=("manual", "automatico"), default="manual")
args = parser.parse_args()

AUTO_TENTATIVAS = int(os.getenv("LOGIN_AUTO_TENTATIVAS", "5"))
AUTO_TEMPO_MIN_TENTATIVA_S = 240   # não inicia tentativa nova com menos que isso de prazo

API_LOG     = LOGS_DIR / f"login_manual_{args.job_id}_api.log"
STATUS_FILE = LOGS_DIR / f"login_manual_{args.job_id}.status.json"

# ── Logger: arquivo do job + console ─────────────────────────────────────────

logger = logging.getLogger("login_manual_job")
logger.setLevel(logging.INFO)
logger.propagate = False
_fmt = logging.Formatter("%(asctime)s | %(message)s", "%H:%M:%S")
for _h in (logging.StreamHandler(sys.stdout),
           logging.FileHandler(LOGS_DIR / f"login_manual_{args.job_id}.log", encoding="utf-8")):
    _h.setFormatter(_fmt)
    logger.addHandler(_h)
captura.logger = logger   # logs de abrir_chrome/extrair_cookies vão para cá também


def escrever_status(status: str, motivo: str | None = None,
                    etapa: str | None = None, url: str | None = None):
    """status: rodando | ok | falhou | lotado.
    etapa (só em 'rodando'): abrindo_chrome | aguardando_humano | login_automatico | capturando_cookies."""
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "status": status, "motivo": motivo, "etapa": etapa, "url": url,
        "atualizado_em": datetime.now(tz=timezone.utc).isoformat(),
    }, ensure_ascii=False), encoding="utf-8")
    # replace atômico: a API nunca lê o arquivo pela metade
    for tentativa in range(10):
        try:
            os.replace(tmp, STATUS_FILE)
            return
        except PermissionError:
            time.sleep(0.1)
    logger.warning("Não foi possível atualizar o status do job (arquivo em uso)")


def registrar_erro_session(motivo: str):
    """Grava o motivo na session sem mexer no status/cookies atuais."""
    path = captura.SESSIONS_DIR / f"{args.session_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["error_message"] = f"Login manual não concluído: {motivo}"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Não foi possível registrar o erro na session: {e}")


# ── Espelho do log da API (REQUEST / RESPONSE) ────────────────────────────────

_viu_response = threading.Event()


def espelhar_api_log(parar: threading.Event):
    """Mostra nesta janela, em tempo real, o que a API registra para este job."""
    pos = 0
    while not parar.is_set():
        try:
            with open(API_LOG, encoding="utf-8") as f:
                f.seek(pos)
                for linha in f:
                    print(f"   [API] {linha.rstrip()}", flush=True)
                    if "RESPONSE" in linha:
                        _viu_response.set()
                pos = f.tell()
        except FileNotFoundError:
            pass
        time.sleep(0.5)


# ── Login ─────────────────────────────────────────────────────────────────────

class CertificadoLotado(RuntimeError):
    pass


def checar_lotado(url: str | None = None):
    if captura.certificado_lotado(url=url) or \
            captura.certificado_lotado(captura.texto_paginas_chrome()):
        raise CertificadoLotado(captura.MSG_LOTADO)


def aguardar_login() -> str:
    """Espera o Chrome chegar em /ecac. Retorna a URL; levanta RuntimeError em falha."""
    fim        = time.time() + args.timeout
    ultima_url = None
    sem_chrome = 0
    while time.time() < fim:
        url = captura.url_atual_chrome()
        if url is None:
            sem_chrome += 1
            if sem_chrome >= 5:
                raise RuntimeError("o Chrome foi fechado antes de concluir o login")
        else:
            sem_chrome = 0
            if url != ultima_url:
                logger.info(f"[CHROME] URL: {url}")
                ultima_url = url
                escrever_status("rodando", etapa="aguardando_humano", url=url)
            # Antes do /ecac: a tela de lotado pode estar sob /ecac e não é login válido
            checar_lotado(url)
            if captura.login_concluido(url):
                return url
        time.sleep(2)
    raise RuntimeError(f"login não concluído em {args.timeout // 60} min")


def login_automatico(posicao: int) -> str:
    """Login sem operador via standalone_login, uma tentativa por vez até o prazo.
    Retorna a URL do portal; levanta RuntimeError se nenhuma tentativa concluir."""
    import standalone_login as login_mod
    login_mod.logger = logger
    login_mod.configurar_session(args.session_id)

    fim  = time.time() + args.timeout
    erro = None
    for tentativa in range(1, AUTO_TENTATIVAS + 1):
        if tentativa > 1 and time.time() + AUTO_TEMPO_MIN_TENTATIVA_S > fim:
            logger.warning(f"[AUTO] Prazo de {args.timeout // 60} min quase esgotado — sem nova tentativa")
            break
        escrever_status("rodando", etapa="login_automatico")
        logger.info(f"[AUTO] Tentativa {tentativa}/{AUTO_TENTATIVAS} | certificado na posição {posicao} da lista")
        try:
            # max_tentativas=1: o laço fica aqui para respeitar o prazo do job
            login_mod.executar_login(cnpj="", certificado_id=posicao, max_tentativas=1)
            return captura.url_atual_chrome() or ""
        except Exception as e:
            erro = e
            logger.warning(f"[AUTO] Tentativa {tentativa} falhou: {e}")
    raise RuntimeError(f"login automático não concluído ({erro})")


def main() -> int:
    path = captura.SESSIONS_DIR / f"{args.session_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    nome    = data.get("nome") or captura.MAPA_CERTIFICADOS.get(args.session_id, f"Session {args.session_id}")
    razao   = data.get("razao_social") or nome
    cnpj    = captura.formatar_cnpj(data.get("cnpj")) if data.get("cnpj") else "(CNPJ não cadastrado)"
    auto    = args.modo == "automatico"
    # Posição na lista do Chrome calculada agora pelo CNPJ (muda ao instalar/renovar certificados)
    posicao = captura.posicao_na_lista(data.get("cnpj")) or int(data.get("posicao_windows") or args.session_id)
    if posicao != data.get("posicao_windows"):
        captura.atualizar_session(args.session_id, posicao_windows=posicao)

    ctypes.windll.kernel32.SetConsoleTitleW(
        f"eCAC - login {'AUTOMATICO' if auto else 'manual'}: {nome} (job {args.job_id})")
    print("=" * 70)
    print(f"  LOGIN {'AUTOMÁTICO (standalone)' if auto else 'MANUAL'}  |  {nome}  "
          f"(session {args.session_id})  |  job {args.job_id}")
    print(f"  perfil '{data.get('profile_key', '-')}'  |  id banco {data.get('id_banco', '-')}")
    print()
    print(f"  CERTIFICADO{' ' if auto else ' A ESCOLHER:'}  {razao}")
    print(f"  {'':12}  CNPJ {cnpj}  |  posição {posicao} na lista do Chrome")
    print()
    if auto:
        print("  Fora do horário com operador: o standalone resolve os captchas e")
        print("  escolhe o certificado sozinho. NÃO mexa no mouse/teclado.")
    else:
        print("  1. Resolva o captcha no Chrome")
        print("  2. Na lista do Windows, escolha o certificado com o NOME e CNPJ acima")
    print("  Ao chegar no portal (/ecac) o titular é conferido; se for outro")
    print("  certificado, NADA é salvo para este pedido")
    print("=" * 70, flush=True)

    parar = threading.Event()
    threading.Thread(target=espelhar_api_log, args=(parar,), daemon=True).start()
    captura.usar_session(args.session_id)
    logger.info(f"[CHROME] Chrome deste certificado: porta {captura.CDP_PORT} "
                f"(os Chromes dos outros certificados ficam abertos)")

    manter_chrome = False
    try:
        captura.exigir_dependencias()
        if auto:
            url = login_automatico(posicao)
        else:
            escrever_status("rodando", etapa="abrindo_chrome")
            captura.abrir_chrome(args.session_id)
            escrever_status("rodando", etapa="aguardando_humano")
            url = aguardar_login()
        escrever_status("rodando", etapa="capturando_cookies", url=url)
        logger.info(f"[LOGIN] Portal eCAC alcançado: {url} — capturando cookies...")
        time.sleep(captura.ESPERA_POS_LOGIN_S)
        checar_lotado(captura.url_atual_chrome())
        cookies = captura.extrair_cookies()
        if not cookies:
            raise RuntimeError("nenhum cookie capturado")
        captura.salvar_conferido(args.session_id, cookies)
        logger.info(f"[LOGIN] [OK] Certificado conferido, session salva | {len(cookies)} cookies")
        logger.info(f"[CHROME] Chrome fica ABERTO no portal (porta {captura.CDP_PORT}) — a API dá F5 a cada 5 min")
        escrever_status("ok")
        codigo = 0
    except CertificadoLotado as e:
        logger.error(f"[LOGIN] [X] {e}")
        captura.marcar_lotado(args.session_id, f"login {args.modo} pela API (job {args.job_id})")
        escrever_status("lotado", str(e))
        codigo = 2
    except Exception as e:
        logger.error(f"[LOGIN] [X] FALHOU: {e}")
        registrar_erro_session(str(e))
        escrever_status("falhou", str(e))
        codigo = 1
        manter_chrome = isinstance(e, captura.TitularNaoConfirmado)
    if codigo != 0 and not manter_chrome:
        # Login não serviu: libera a memória desse Chrome (os outros seguem abertos).
        # Se foi só o titular que não deu para conferir, o Chrome fica aberto para você ver a página.
        chrome_perfis.fechar(args.session_id)

    # Espera a API responder aos clientes para mostrar a RESPONSE aqui
    _viu_response.wait(timeout=20)
    time.sleep(1)

    fechar = threading.Event()
    threading.Thread(target=lambda: (input(), fechar.set()), daemon=True).start()
    espera = 30 if auto else 120
    print("\n" + "-" * 70)
    print(f"  Concluído. A janela fecha sozinha em {espera}s (ENTER fecha agora).", flush=True)
    fechar.wait(timeout=espera)
    parar.set()
    return codigo


if __name__ == "__main__":
    sys.exit(main())
