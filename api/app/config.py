"""
config.py
=========
Configuração da API via variáveis de ambiente (veja .env.example na raiz).
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _int(nome: str, padrao: int) -> int:
    try:
        return int(os.getenv(nome, str(padrao)))
    except ValueError:
        return padrao


def _bool(nome: str, padrao: bool) -> bool:
    return os.getenv(nome, "1" if padrao else "0").strip().lower() in ("1", "true", "sim", "yes")


# ── Segurança ────────────────────────────────────────────────────────────────
# Header x-api-secret. Obrigatório: a API não sobe sem ele.
API_SECRET = os.getenv("API_SECRET", "").strip()

# ── Arquivos ─────────────────────────────────────────────────────────────────
DATA_DIR         = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
SESSIONS_DIR     = DATA_DIR / "sessions"
HTML_DIR         = DATA_DIR / "html"
CERTIFICADOS_JSON = Path(os.getenv("CERTIFICADOS_JSON", str(BASE_DIR / "certificados.json")))
# Pasta com o app desktop (receita_app.exe) que a web oferece no botão "Download". O build_exe.bat
# gera em desktop/entrega; no Docker essa pasta entra montada (docker-compose.yml). Sem o .exe lá,
# o botão aparece desligado.
APP_DESKTOP_DIR     = Path(os.getenv("APP_DESKTOP_DIR", str(BASE_DIR.parent / "desktop" / "entrega")))
APP_DESKTOP_ARQUIVO = "receita_app.exe"

# ── Receita Federal ──────────────────────────────────────────────────────────
# Portal principal: é o endereço que as automações recebem junto com a sessão reservada.
URL_PORTAL = os.getenv("URL_PORTAL", "https://servicos.receitafederal.gov.br/")
# Página usada para conferir se a sessão está viva (login, Verificar e session renewer).
URL_AUTORIZACOES = os.getenv(
    "URL_AUTORIZACOES",
    "https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes",
)

# ── Navegador (Playwright / Chromium headless) ───────────────────────────────
HEADLESS          = _bool("HEADLESS", True)
CHROMIUM_PATH     = os.getenv("CHROMIUM_PATH") or None   # vazio = Chromium do Playwright
NAV_TIMEOUT_S     = _int("NAV_TIMEOUT_S", 45)            # tempo máx. para a página montar a tabela
# A verificação insiste por esse tempo (desde que abre a página) antes de dar a sessão como
# inativa: caiu no login ou a tabela veio vazia só conta se continuar assim depois disso.
ESPERA_INATIVA_S  = max(0, _int("ESPERA_INATIVA_S", 40))
MAX_PAGINAS       = _int("MAX_PAGINAS", 1)               # páginas da tabela "Recebidas" lidas na verificação
MAX_PARALELO      = _int("MAX_PARALELO", 3)              # sessões verificadas ao mesmo tempo
USER_AGENT_PADRAO = os.getenv(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
)

# ── Sessões ──────────────────────────────────────────────────────────────────
# Quantas sessões cada certificado tem (sessão 1..N). Um certificado pode ter um número próprio
# com o campo "sessoes" no certificados.json.
SESSOES_POR_CERTIFICADO = max(1, min(_int("SESSOES_POR_CERTIFICADO", 5), 50))
# Session renewer: a cada N segundos abre a página com cada sessão ativa e livre (mantém viva
# e marca como inativa a que caiu). As ocupadas ficam de fora. 0 = desligado.
KEEPALIVE_INTERVALO_S = _int("KEEPALIVE_INTERVALO_S", 600)

# ── Reservas (fila de sessões) ───────────────────────────────────────────────
# Quanto tempo uma reserva dura se a automação não pedir outro valor nem renovar.
RESERVA_DURACAO_S   = max(30, _int("RESERVA_DURACAO_S", 1800))
# Maior duração que uma automação pode pedir (por pedido ou renovação).
RESERVA_MAX_S       = max(RESERVA_DURACAO_S, _int("RESERVA_MAX_S", 4 * 3600))
# Maior espera na fila que uma automação pode pedir quando não há sessão livre.
RESERVA_ESPERA_MAX_S = max(0, _int("RESERVA_ESPERA_MAX_S", 600))

# ── Sessões Google (sessão do navegador, sem login) ──────────────────────────
# Lista livre de sessões do Google Chrome capturadas pelo app desktop na página URL_SESSOES_GOOGLE,
# sem certificado e sem login. As automações reservam em /api/google/reservas, como as de certificado.
# Usam o mesmo session renewer (KEEPALIVE_INTERVALO_S) e os mesmos limites de reserva (RESERVA_*).
GOOGLE_DIR          = DATA_DIR / "google"
GOOGLE_MAX_SESSOES  = max(1, min(_int("GOOGLE_MAX_SESSOES", 30), 200))
URL_SESSOES_GOOGLE  = os.getenv("URL_SESSOES_GOOGLE", "https://servicos.receitafederal.gov.br/")

# ── aplogs (central de logs e monitoramento) ─────────────────────────────────
# Com APLOGS_URL e APLOGS_KEY, a API manda heartbeat, logs, problemas e a fila de reservas para a aplogs.
# Sem eles, não manda nada (e nada muda no funcionamento).
APLOGS_URL         = os.getenv("APLOGS_URL", "").strip().rstrip("/")
APLOGS_KEY         = os.getenv("APLOGS_KEY", "").strip()                     # = APLOGS_INGEST_KEY da aplogs
APLOGS_SERVICO     = os.getenv("APLOGS_SERVICO", "aplogin-sessoes-receita").strip()
APLOGS_NOME        = os.getenv("APLOGS_NOME", "Sessões Receita (aplogin)").strip()
APLOGS_GRUPO       = os.getenv("APLOGS_GRUPO", "Receita").strip() or None
APLOGS_INTERVALO_S = max(5, _int("APLOGS_INTERVALO_S", 30))                  # heartbeat
APLOGS_NIVEL_LOG   = os.getenv("APLOGS_NIVEL_LOG", "INFO").strip().upper()   # nível mínimo dos logs enviados
# Chave da instância no heartbeat: IP da VPS onde o serviço roda + repositório do GitHub.
# Dentro do Docker o container não enxerga o IP da VPS (192.168.1.xxx): defina APLOGS_IP no .env.
# Sem ele, usa o IP pelo qual o app/web/automações chamaram a API (cabeçalho Host) e, por último, o IP local.
APLOGS_IP          = (os.getenv("APLOGS_IP") or os.getenv("HOST_IP") or "").strip()
APLOGS_REPOSITORIO = os.getenv("APLOGS_REPOSITORIO", "Grupo-Studio/aplogin").strip()
APLOGS_AMBIENTE    = os.getenv("APLOGS_AMBIENTE", "producao").strip() or None
GIT_BRANCH         = os.getenv("GIT_BRANCH", "").strip() or None             # build arg (Dockerfile)
GIT_COMMIT         = os.getenv("GIT_COMMIT", "").strip() or None             # build arg (Dockerfile)

# ── Login central (apusers) ──────────────────────────────────────────────────
# Quem usa a web e o app desktop entra com o e-mail e a senha do apusers (login central do grupo).
# A chave do serviço fica SÓ aqui no servidor: o app desktop não carrega chave nenhuma.
# Sem as duas, ninguém entra pela web nem pelo app (as automações, com x-api-secret, seguem funcionando).
APUSERS_URL = os.getenv("APUSERS_URL", "").strip().rstrip("/")
APUSERS_KEY = os.getenv("APUSERS_KEY", "").strip()
# Papel de quem tem acesso ao serviço sem papel definido no apusers (o mínimo: só ver).
PAPEL_PADRAO = os.getenv("PAPEL_PADRAO", "visualizador").strip() or "visualizador"

# ── Interface web (http://<IP>:<porta>/) ─────────────────────────────────────
WEB_SESSAO_HORAS    = max(1, _int("WEB_SESSAO_HORAS", 12))      # depois disso pede o login de novo
