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

# ── Receita Federal ──────────────────────────────────────────────────────────
URL_AUTORIZACOES = os.getenv(
    "URL_AUTORIZACOES",
    "https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes",
)

# ── Navegador (Playwright / Chromium headless) ───────────────────────────────
HEADLESS          = _bool("HEADLESS", True)
CHROMIUM_PATH     = os.getenv("CHROMIUM_PATH") or None   # vazio = Chromium do Playwright
NAV_TIMEOUT_S     = _int("NAV_TIMEOUT_S", 45)            # tempo máx. para a página montar a tabela
MAX_PAGINAS       = _int("MAX_PAGINAS", 100)             # páginas da tabela "Recebidas" lidas no máximo (por situação)
# Sem filtro o portal só mostra "as últimas 100 autorizações". Com LEITURA_COMPLETA=1 a leitura
# filtra a aba Recebidas por cada Situação (100 por página, todas as páginas) e junta tudo.
LEITURA_COMPLETA  = _bool("LEITURA_COMPLETA", True)
MAX_PARALELO      = _int("MAX_PARALELO", 3)              # sessões verificadas ao mesmo tempo
USER_AGENT_PADRAO = os.getenv(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
)

# ── Regras ───────────────────────────────────────────────────────────────────
# Consulta de CNPJ reaproveita a lista "Recebidas" lida há menos que isso (0 = sempre lê de novo).
CONSULTA_CACHE_S      = _int("CONSULTA_CACHE_S", 120)
# Buscas de CNPJ processadas ao mesmo tempo pela fila (POST /api/cnpj/jobs).
CONSULTA_WORKERS      = _int("CONSULTA_WORKERS", 4)
# Verificação periódica das sessões ativas (mantém a sessão viva). 0 = desligado.
KEEPALIVE_INTERVALO_S = _int("KEEPALIVE_INTERVALO_S", 600)

# ── aplogs (central de logs e monitoramento) ─────────────────────────────────
# Com APLOGS_URL e APLOGS_KEY, a API manda heartbeat, logs, problemas, jobs e filas para a aplogs.
# Sem eles, não manda nada (e nada muda no funcionamento).
APLOGS_URL         = os.getenv("APLOGS_URL", "").strip().rstrip("/")
APLOGS_KEY         = os.getenv("APLOGS_KEY", "").strip()                     # = APLOGS_INGEST_KEY da aplogs
APLOGS_SERVICO     = os.getenv("APLOGS_SERVICO", "rpa-procuracoes-eletronicas").strip()
APLOGS_NOME        = os.getenv("APLOGS_NOME", "RPA Procurações Eletrônicas").strip()
APLOGS_GRUPO       = os.getenv("APLOGS_GRUPO", "Receita").strip() or None
APLOGS_INTERVALO_S = max(5, _int("APLOGS_INTERVALO_S", 30))                  # heartbeat
APLOGS_NIVEL_LOG   = os.getenv("APLOGS_NIVEL_LOG", "INFO").strip().upper()   # nível mínimo dos logs enviados
# Identificação no heartbeat (chave): IP da VPS onde o serviço roda e o repositório do GitHub.
# Dentro do Docker o container não enxerga o IP da VPS (192.168.1.xxx): defina APLOGS_IP no .env.
# Sem ele, usa o IP pelo qual o app/web acessou a API (cabeçalho Host) e, por último, o IP local.
APLOGS_IP          = (os.getenv("APLOGS_IP") or os.getenv("HOST_IP") or "").strip()
APLOGS_REPOSITORIO = os.getenv("APLOGS_REPOSITORIO", "Grupo-Studio/aplogin").strip()
APLOGS_AMBIENTE    = os.getenv("APLOGS_AMBIENTE", "producao").strip() or None
GIT_BRANCH         = os.getenv("GIT_BRANCH", "").strip() or None             # build arg (Dockerfile)
GIT_COMMIT         = os.getenv("GIT_COMMIT", "").strip() or None             # build arg (Dockerfile)

# ── Interface web (http://<IP>:<porta>/) ─────────────────────────────────────
# Mesma senha de entrada do app desktop. Pode ser o texto (SECRET_LOGIN) ou o hash SHA-256 dele.
SECRET_LOGIN        = os.getenv("SECRET_LOGIN", "").strip()
SECRET_LOGIN_SHA256 = os.getenv("SECRET_LOGIN_SHA256", "").strip().lower()
WEB_SESSAO_HORAS    = max(1, _int("WEB_SESSAO_HORAS", 12))      # depois disso pede o secret de novo
