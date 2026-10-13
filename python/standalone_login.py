"""
standalone_login.py
====================
Script standalone para login no eCAC via Google Chrome com:
  - Resolução de hCaptcha via API externa
  - Seleção de certificado digital por ID ou posição direta
  - Movimento de mouse errático (anti-bot)
  - Retry automático em caso de falha de navegação

Uso standalone:
    Edite as variáveis em "CONFIGURAÇÃO" logo abaixo e rode:
        python standalone_login.py

Uso como módulo (session_renewer):
    import standalone_login as login_mod
    login_mod.logger = meu_logger          # redireciona logs
    login_mod.executar_login(
        cnpj="",
        certificado_id=posicao_windows,    # posição direta OU id do mapa
        max_tentativas=login_mod.TENTATIVAS,
    )
"""

import json
import logging
import math
import os
import random
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
import urllib3

import pyautogui
import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# =============================================================================
# CONFIGURAÇÃO — edite as variáveis abaixo antes de rodar o script
# =============================================================================

CNPJ          = "12345678000100"   # CNPJ do procurado (não utilizado nesta versão)
CERTIFICADO_ID = 9                 # ID do certificado — ver MAPA_CERTIFICADOS abaixo
TENTATIVAS     = 10                 # Número máximo de tentativas de login
LOG_ID         = "ecac_login"      # Nome do log gerado em logs/log_<LOG_ID>.txt

# ── Configuração de diretórios ────────────────────────────────────────────────

BASE_DIR        = os.path.dirname(os.path.abspath(__file__))
IMG_DIR         = os.path.join(BASE_DIR, "images")
LOGS_DIR        = os.path.join(BASE_DIR, "logs")
SCREENSHOTS_DIR = os.path.join(BASE_DIR, "screenshots")

os.makedirs(LOGS_DIR, exist_ok=True)
os.makedirs(SCREENSHOTS_DIR, exist_ok=True)

# ── Configuração do Chrome ────────────────────────────────────────────────────

URL_LOGIN  = "https://cav.receita.fazenda.gov.br/autenticacao/login"
CDP_PORT   = 9222
CDP_URL    = f"http://localhost:{CDP_PORT}"

CHROME_USER_DATA_DIR = os.path.join(BASE_DIR, "_chrome_profile_ecac")

CHROME_FLAGS = [
    f"--remote-debugging-port={CDP_PORT}",
    f"--user-data-dir={CHROME_USER_DATA_DIR}",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-popup-blocking",
    "--start-maximized",
    "--remote-allow-origins=*",
]

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    # Linux
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    # macOS
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

# ── Configuração da API de Captcha ────────────────────────────────────────────

CAPTCHA_API_URL = os.getenv(
    "CAPTCHA_API_URL",
    "http://cs4wwkcksg40ww0g0oosg08s.72.62.104.140.sslip.io/api/captcha",
)
CAPTCHA_API_KEY        = os.getenv("CAPTCHA_API_KEY", "apt_b44e49e9ed16f5e9bf2cc57f92fd2157")
CAPTCHA_POLL_INTERVAL_S = 5
CAPTCHA_TIMEOUT_S       = 120

# ── Tempos de espera do fluxo de login ────────────────────────────────────────

CDP_WS_TIMEOUT_S       = 30    # timeout de cada chamada Runtime.evaluate via CDP
CDP_SITEKEY_TENTATIVAS = 6     # retries da extração de sitekey no SSO (PASSO 5)
ESPERA_SSO_S           = 60    # tempo máx. aguardando a página do SSO carregar
ESPERA_PORTAL_S        = 120   # tempo máx. aguardando o portal eCAC após o certificado

HCAPTCHA_REF_DIR = os.getenv(
    "HCAPTCHA_REF_DIR", os.path.join(BASE_DIR, "images", "hcaptcha_refs")
)
HCAPTCHA_MATCH_CONFIDENCE = float(os.getenv("HCAPTCHA_MATCH_CONFIDENCE", "0.7"))

# ── URLs para classificação de estado ─────────────────────────────────────────

_URL_ECAC_LOGIN  = "cav.receita.fazenda.gov.br/autenticacao/login"
_URL_ECAC_PORTAL = "cav.receita.fazenda.gov.br"
_URL_SSO         = "sso.acesso.gov.br"

# ── pyautogui ─────────────────────────────────────────────────────────────────

pyautogui.FAILSAFE = True
pyautogui.PAUSE    = 0.3

# ── Mapa de certificados ──────────────────────────────────────────────────────
# Chave  = ID lógico do certificado (campo "id" nos JSONs de session)
# Valor  = posição na janela de seleção do Windows (ordenada por validade)
# Ajuste conforme a ordem real na máquina onde o script roda.
#
# IMPORTANTE: quando chamado pelo session_renewer, o campo "posicao_windows"
# do JSON já é uma posição direta — não um ID do mapa. O selecionar_certificado
# abaixo trata os dois casos automaticamente.
MAPA_CERTIFICADOS = {
    1: 1,  # Studio Audit
    2: 2,  # Studio Agro
    3: 3,  # Studio Varejo
    4: 4,  # Braga Monteiro
    5: 5,  # SpaceW
    6: 6,  # Studio Bank
    7: 7,  # Alianca
    8: 8,  # Audit Tecnologia
    9: 9,  # Studio Store
}

# ── Logger global ─────────────────────────────────────────────────────────────
# Pode ser substituído externamente via:  login_mod.logger = meu_logger
logger = logging.getLogger("standalone_login")


# =============================================================================
# Logging
# =============================================================================

def criar_logger(log_id: str) -> logging.Logger:
    """Cria (ou reaproveita) um logger com saída em arquivo e console."""
    caminho = os.path.join(LOGS_DIR, f"log_{log_id}.txt")
    _logger = logging.getLogger(str(log_id))
    _logger.setLevel(logging.INFO)

    if not _logger.handlers:
        fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

        fh = logging.FileHandler(caminho, encoding="utf-8")
        fh.setFormatter(fmt)
        _logger.addHandler(fh)

        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        _logger.addHandler(ch)

    return _logger


# =============================================================================
# Resolução e tela
# =============================================================================

def obter_resolucao_e_escala():
    """Retorna (largura, altura, zoom_percentual)."""
    largura, altura = pyautogui.size()
    zoom = None
    try:
        import ctypes
        HORZRES, DESKTOPHORZRES = 8, 118
        hdc = ctypes.windll.user32.GetDC(0)
        try:
            logica = ctypes.windll.gdi32.GetDeviceCaps(hdc, HORZRES)
            fisica = ctypes.windll.gdi32.GetDeviceCaps(hdc, DESKTOPHORZRES)
        finally:
            ctypes.windll.user32.ReleaseDC(0, hdc)
        if logica:
            zoom = round(fisica / logica * 100)
    except Exception:
        pass
    return largura, altura, zoom


def logar_resolucao_tela():
    largura, altura, zoom = obter_resolucao_e_escala()
    zoom_txt = f"{zoom}%" if zoom is not None else "indeterminado"
    logger.info(f"[TELA] {largura}x{altura} zoom: {zoom_txt}")
    if zoom is not None and zoom != 100:
        logger.warning(
            f"[TELA] ATENÇÃO: zoom {zoom_txt} (esperado 100%) — reconhecimento "
            f"de imagens pode falhar. Ajuste em Configurações > Vídeo > Escala."
        )


# =============================================================================
# Screenshot
# =============================================================================

def salvar_screenshot(prefixo: str, tentativa=None):
    """Salva um print da tela em screenshots/ para depuração."""
    sufixo = f"_t{tentativa}" if tentativa is not None else ""
    nome   = f"{prefixo}{sufixo}_{int(time.time())}.png"
    caminho = os.path.join(SCREENSHOTS_DIR, nome)
    try:
        pyautogui.screenshot(caminho)
        logger.info(f"[SCREENSHOT] Salvo: {caminho}")
    except Exception as e:
        logger.warning(f"[SCREENSHOT] Falha ao salvar '{caminho}': {e}")


# =============================================================================
# Chrome
# =============================================================================

def _encontrar_chrome() -> str | None:
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            logger.info(f"[CHROME] Executável encontrado: {caminho}")
            return caminho
        logger.debug(f"[CHROME] Não encontrado em: {caminho}")
    return None


_SESSION_CHROME = None   # definido por configurar_session(): Chrome próprio do certificado


def configurar_session(session_id: int):
    """Usa o Chrome do certificado (porta e perfil próprios) — os dos outros
    certificados continuam abertos. Sem isso, usa o Chrome único antigo (porta 9222)."""
    global CDP_PORT, CDP_URL, CHROME_USER_DATA_DIR, CHROME_FLAGS, _SESSION_CHROME
    import chrome_perfis
    _SESSION_CHROME      = session_id
    CDP_PORT             = chrome_perfis.porta(session_id)
    CDP_URL              = chrome_perfis.cdp_url(session_id)
    CHROME_USER_DATA_DIR = chrome_perfis.perfil(session_id)
    CHROME_FLAGS         = chrome_perfis.flags(session_id)


def _encerrar_chrome():
    if _SESSION_CHROME is not None:
        import chrome_perfis
        chrome_perfis.fechar(_SESSION_CHROME)
        return
    for proc in ("chrome.exe", "chromium.exe", "chromium-browser"):
        subprocess.run(f"taskkill /F /IM {proc}", shell=True, capture_output=True)
    subprocess.run("pkill -f 'Google Chrome'", shell=True, capture_output=True)
    subprocess.run("pkill -f chromium",        shell=True, capture_output=True)


def abrir_chrome() -> bool:
    """Fecha a instância anterior, limpa perfil dedicado e abre o Chrome."""

    # 1. Fecha a instância anterior (garante porta de debug limpa)
    logger.info(f"[CHROME] Encerrando Chrome anterior (porta {CDP_PORT})...")
    _encerrar_chrome()
    time.sleep(2)

    # 2. Limpa perfil dedicado → sessão limpa a cada execução
    try:
        if os.path.isdir(CHROME_USER_DATA_DIR):
            shutil.rmtree(CHROME_USER_DATA_DIR, ignore_errors=True)
            logger.info(f"[CHROME] Perfil dedicado limpo: {CHROME_USER_DATA_DIR}")
    except Exception as e:
        logger.warning(f"[CHROME] Não foi possível limpar o perfil: {e}")

    chrome_path = _encontrar_chrome()
    if not chrome_path:
        logger.error("[CHROME] Chrome não encontrado em nenhum caminho padrão.")
        return False

    logger.info(f"[CHROME] Iniciando Chrome em {URL_LOGIN} | flags={CHROME_FLAGS}")
    subprocess.Popen([chrome_path, URL_LOGIN, *CHROME_FLAGS])

    logger.info("[CHROME] Processo iniciado; aguardando porta de debug subir...")
    time.sleep(4)
    return True


def _fechar_chrome_e_aguardar(espera_s: float = 5.0):
    """Fecha o Chrome e aguarda os processos encerrarem."""
    logger.info(f"[CHROME] Fechando Chrome (porta {CDP_PORT}) e aguardando {espera_s:.0f}s...")
    _encerrar_chrome()
    time.sleep(espera_s)


# =============================================================================
# Detecção de URL via CDP
# =============================================================================

def _ler_url_atual() -> str | None:
    """Lê a URL da aba http(s) ativa via CDP."""
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json", timeout=3) as r:
            tabs = json.loads(r.read())
    except Exception as e:
        logger.warning(f"[URL] Falha ao consultar CDP /json: {e}")
        return None

    for tab in tabs:
        if tab.get("type") == "page":
            url = tab.get("url", "")
            if url.startswith("http"):
                logger.info(f"[URL] URL atual (CDP): {url}")
                return url

    logger.warning(
        "[URL] Nenhuma aba http(s) encontrada. Abas: %s",
        [t.get("url") for t in tabs],
    )
    return None


def _esta_no_login_ecac(url: str) -> bool:
    return _URL_ECAC_LOGIN in url.lower()


def _esta_no_sso(url: str) -> bool:
    return _URL_SSO in url.lower()


def _esta_no_portal_ecac(url: str) -> bool:
    url_lower = url.lower()
    # Só o host do eCAC conta (a URL do SSO carrega cav.receita... na query string)
    return (url_lower.split("://", 1)[-1].startswith(_URL_ECAC_PORTAL)
            and "login" not in url_lower)


# =============================================================================
# Mouse com movimento humano (anti-bot)
# =============================================================================
#
# Modelo:
#   - Trajeto em arco suave (Bézier cúbica, controles do mesmo lado da reta)
#   - Duração pela Lei de Fitts (longe = mais tempo, mas sem exagero)
#   - Perfil de velocidade "minimum-jerk": acelera, cruza rápido, desacelera
#   - Overshoot leve em distâncias longas, seguido de correção curta
#   - Tremor de ±1px no meio do trajeto, nunca no ponto final
#   - Clique único com tempo de pressão real (mouseDown → mouseUp)
#
# IMPORTANTE: todos os moveTo usam _pause=False. Sem isso o pyautogui.PAUSE
# (0.3s) é aplicado a CADA ponto da curva, e um movimento de 147 pontos
# levava ~45s em "degraus" — exatamente o padrão que denuncia um robô.

def _ponto_bezier(p0, p1, p2, p3, t):
    mt = 1 - t
    x = mt**3 * p0[0] + 3*mt**2*t * p1[0] + 3*mt*t**2 * p2[0] + t**3 * p3[0]
    y = mt**3 * p0[1] + 3*mt**2*t * p1[1] + 3*mt*t**2 * p2[1] + t**3 * p3[1]
    return x, y


def _minimum_jerk(tau: float) -> float:
    """Progresso [0..1] no tempo normalizado tau — perfil de velocidade em sino."""
    return 10 * tau**3 - 15 * tau**4 + 6 * tau**5


def _trajeto_humano(x0, y0, x, y, duracao: float, tremor: bool = True):
    """Executa um trecho de movimento de (x0, y0) até (x, y) em `duracao` segundos."""
    dx, dy = x - x0, y - y0
    dist   = math.hypot(dx, dy)
    if dist < 1:
        return

    # Arco: os dois pontos de controle ficam do MESMO lado (curva em C, não em S)
    perp_x, perp_y = -dy / dist, dx / dist
    lado   = random.choice([-1, 1])
    curva  = min(dist * random.uniform(0.05, 0.18), 120)
    p1 = (
        x0 + dx * random.uniform(0.25, 0.40) + perp_x * curva * lado * random.uniform(0.7, 1.0),
        y0 + dy * random.uniform(0.25, 0.40) + perp_y * curva * lado * random.uniform(0.7, 1.0),
    )
    p2 = (
        x0 + dx * random.uniform(0.65, 0.85) + perp_x * curva * lado * random.uniform(0.3, 0.7),
        y0 + dy * random.uniform(0.65, 0.85) + perp_y * curva * lado * random.uniform(0.3, 0.7),
    )

    # ~100 atualizações/s, como um mouse real reportando posição
    n_passos = max(8, int(duracao * 100))
    inicio   = time.perf_counter()
    ultimo   = None
    for i in range(1, n_passos + 1):
        tau    = i / n_passos
        px, py = _ponto_bezier((x0, y0), p1, p2, (x, y), _minimum_jerk(tau))
        if tremor and 0.1 < tau < 0.85:
            px += random.uniform(-1, 1)
            py += random.uniform(-1, 1)
        alvo = (round(px), round(py))
        if alvo != ultimo:
            pyautogui.moveTo(*alvo, _pause=False)
            ultimo = alvo
        # Sincroniza com o relógio para que a duração real bata com a planejada
        espera = inicio + duracao * tau - time.perf_counter()
        if espera > 0:
            time.sleep(espera)

    if ultimo != (x, y):
        pyautogui.moveTo(x, y, _pause=False)


def _mover_mouse_humano(x: int, y: int):
    """Move o mouse até (x, y) imitando um movimento humano."""
    x0, y0 = pyautogui.position()
    dist   = math.hypot(x - x0, y - y0)
    if dist < 2:
        return

    # Lei de Fitts (alvo ~ 20px): 110px ≈ 0.6s | 1200px ≈ 1.0s
    duracao = (0.25 + 0.11 * math.log2(dist / 10 + 1)) * random.uniform(0.85, 1.25)

    inicio = time.perf_counter()
    if dist > 250 and random.random() < 0.7:
        # Passa um pouco do alvo e corrige — comum em movimentos rápidos e longos
        excesso = min(dist * random.uniform(0.03, 0.07), 25)
        ux, uy  = (x - x0) / dist, (y - y0) / dist
        ox = round(x + ux * excesso + random.uniform(-4, 4))
        oy = round(y + uy * excesso + random.uniform(-4, 4))
        _trajeto_humano(x0, y0, ox, oy, duracao)
        time.sleep(random.uniform(0.04, 0.12))
        _trajeto_humano(ox, oy, x, y, random.uniform(0.12, 0.25), tremor=False)
        overshoot = True
    else:
        _trajeto_humano(x0, y0, x, y, duracao)
        overshoot = False

    logger.info(
        f"[MOUSE] → ({x}, {y}) em {time.perf_counter() - inicio:.2f}s "
        f"| dist={dist:.0f}px | overshoot={overshoot}"
    )


def _clicar_erratico(x: int, y: int):
    """Move até (x, y) e executa um clique único com tempo de pressão humano."""
    # Humanos não clicam no pixel central exato do botão
    alvo_x = x + random.randint(-3, 3)
    alvo_y = y + random.randint(-2, 2)
    _mover_mouse_humano(alvo_x, alvo_y)

    time.sleep(random.uniform(0.08, 0.25))  # "mira" antes de clicar
    pyautogui.mouseDown(_pause=False)
    pressao = random.uniform(0.06, 0.14)
    time.sleep(pressao)
    pyautogui.mouseUp(_pause=False)
    logger.info(f"[MOUSE] Clique em ({alvo_x}, {alvo_y}) | pressão={pressao:.3f}s")


# =============================================================================
# pyautogui — espera de imagem e cliques
# =============================================================================

def esperar_imagem(
    img: str,
    timeout: float = 30,
    confidence: float = 0.7,
    clicar: bool = False,
) -> bool:
    """Aguarda uma imagem aparecer na tela. Clica de forma errática ao encontrar."""
    caminho = os.path.join(IMG_DIR, img)

    if not os.path.exists(caminho):
        logger.error(f"[IMG] Arquivo inexistente: {caminho}")
        raise FileNotFoundError(f"Imagem não encontrada: {img}")

    acao = "localizar+clicar" if clicar else "localizar"
    logger.info(
        f"[IMG] Aguardando '{img}' ({acao}, timeout={timeout}s, confidence={confidence})..."
    )

    inicio = time.time()
    while time.time() - inicio < timeout:
        try:
            pos = pyautogui.locateCenterOnScreen(caminho, confidence=confidence)
            if pos:
                decorrido = time.time() - inicio
                logger.info(
                    f"[IMG] '{img}' encontrada em x={pos.x}, y={pos.y} ({decorrido:.1f}s)"
                )
                if clicar:
                    _clicar_erratico(pos.x, pos.y)
                return True
        except Exception:
            pass
        time.sleep(0.5)

    logger.info(f"[IMG] '{img}' NÃO apareceu dentro de {timeout}s")
    return False


def clicar_imagem(img: str, erro: str, timeout: float = 40):
    """Localiza e clica com comportamento humano; levanta exceção se não encontrar."""
    logger.info(f"[CLIQUE] Tentando clicar em '{img}' (timeout={timeout}s)...")
    inicio = time.time()
    if not esperar_imagem(img, timeout=timeout, clicar=True):
        logger.error(f"[CLIQUE] FALHA em '{img}' após {timeout}s → {erro}")
        raise Exception(erro)
    logger.info(f"[CLIQUE] OK em '{img}' ({time.time() - inicio:.1f}s)")


# =============================================================================
# Seleção de certificado
# =============================================================================

def selecionar_certificado(certificado_id: int) -> bool:
    """Seleciona o certificado na janela de seleção do Windows.

    Aceita dois modos automaticamente:
      - Se `certificado_id` estiver em MAPA_CERTIFICADOS → resolve a posição pelo mapa.
      - Caso contrário → interpreta `certificado_id` como posição direta na janela.
        Isso permite que o session_renewer passe `posicao_windows` sem conversão.

    Navega pela lista com teclas de seta e confirma com Enter.
    """
    logger.info(f"[CERT] Iniciando seleção | certificado_id={certificado_id}")

    if certificado_id in MAPA_CERTIFICADOS:
        posicao = MAPA_CERTIFICADOS[certificado_id]
        logger.info(f"[CERT] id={certificado_id} → posição {posicao} (via MAPA_CERTIFICADOS)")
    else:
        # Posição direta (enviada pelo session_renewer via campo posicao_windows)
        posicao = certificado_id
        logger.info(
            f"[CERT] id={certificado_id} não está no mapa — "
            f"interpretando como posição direta na janela"
        )

    logger.info("[CERT] Aguardando 14s para a janela de seleção abrir...")
    time.sleep(14)
    logger.info("[CERT] Popup de certificados aberto")
    time.sleep(2)

    logger.info(f"[CERT] Descendo {posicao - 1} posição(ões) até a posição {posicao}")
    for i in range(posicao - 1):
        pyautogui.press("down")
        logger.info(f"[CERT] [TECLA] Down {i + 1}/{posicao - 1}")
        time.sleep(0.2)

    logger.info("[CERT] [TECLA] Enter (confirmar certificado)")
    pyautogui.press("enter")
    logger.info(f"[CERT] Posição {posicao} selecionada (id_original={certificado_id})")
    return True


# =============================================================================
# Detecção de hCaptcha
# =============================================================================

def _captcha_visivel(timeout_s: float = 10.0, intervalo_s: float = 1.0) -> bool:
    """Detecta o desafio hCaptcha por comparação de imagem multi-escala."""
    from pathlib import Path
    from PIL import Image

    _SCALES = [
        float(s)
        for s in os.getenv(
            "HCAPTCHA_MATCH_SCALES", "0.85,0.9,0.95,1.0,1.05,1.1,1.15"
        ).split(",")
    ]

    pasta     = Path(HCAPTCHA_REF_DIR)
    refs_base = []
    if pasta.is_dir():
        for p in sorted(pasta.glob("*.png")):
            try:
                refs_base.append(Image.open(p).convert("RGB"))
            except Exception as e:
                logger.warning(f"[CAPTCHA] Não abri referência '{p}': {e}")

    if not refs_base:
        logger.warning(
            f"[CAPTCHA] Nenhuma imagem de referência em '{HCAPTCHA_REF_DIR}' "
            f"— pulando detecção."
        )
        return False

    variacoes = []
    for img in refs_base:
        w, h = img.size
        for escala in _SCALES:
            if escala == 1.0:
                variacoes.append(img)
            else:
                variacoes.append(
                    img.resize((max(1, round(w * escala)), max(1, round(h * escala))))
                )

    logger.info(
        f"[CAPTCHA] {len(refs_base)} imagem(ns) × {len(_SCALES)} escalas "
        f"= {len(variacoes)} variações."
    )

    fim = time.time() + timeout_s
    while time.time() < fim:
        try:
            tela = pyautogui.screenshot()
        except Exception as e:
            logger.warning(f"[CAPTCHA] Falha ao tirar print: {e}")
            time.sleep(intervalo_s)
            continue

        for ref in variacoes:
            try:
                if pyautogui.locate(ref, tela, confidence=HCAPTCHA_MATCH_CONFIDENCE, grayscale=True):
                    logger.info("[CAPTCHA] hCaptcha detectado na tela.")
                    return True
            except Exception:
                continue

        time.sleep(intervalo_s)

    logger.info(f"[CAPTCHA] hCaptcha não apareceu (timeout {timeout_s:.0f}s).")
    return False


# =============================================================================
# Helpers internos de captcha
# =============================================================================

def _extrair_sitekey_via_cdp() -> tuple[str, str, str, str] | None:
    """Retorna (sitekey, page_url, user_agent, ws_url) via CDP."""
    import urllib.request, json

    try:
        with urllib.request.urlopen(f"{CDP_URL}/json", timeout=3) as r:
            tabs = json.loads(r.read())
    except Exception as e:
        logger.warning(f"[CAPTCHA] CDP /json falhou: {e}")
        return None

    ws_url   = None
    page_url = None
    for tab in tabs:
        if tab.get("type") == "page" and tab.get("url", "").startswith("http"):
            ws_url   = tab.get("webSocketDebuggerUrl")
            page_url = tab.get("url")
            break

    if not ws_url:
        logger.warning("[CAPTCHA] Nenhuma aba encontrada via CDP")
        return None

    try:
        import websocket
    except ImportError:
        logger.error("[CAPTCHA] websocket-client não instalado: pip install websocket-client")
        return None

    js_sitekey = """
    (function buscar(doc, prof) {
        if (prof > 5) return '';
        try {
            var el = doc.querySelector('[data-sitekey]');
            if (el) { var sk = el.getAttribute('data-sitekey'); if (sk) return sk; }
        } catch(e) {}
        var iframes = Array.from(doc.querySelectorAll('iframe') || []);
        for (var f of iframes) {
            var src = f.src || '';
            if (src.includes('hcaptcha')) {
                var m = src.match(/sitekey=([^&]+)/);
                if (m) return m[1];
            }
        }
        for (var f of iframes) {
            try { var r = buscar(f.contentDocument, prof+1); if (r) return r; } catch(e) {}
        }
        return '';
    })(document, 0)
    """

    try:
        ws = websocket.create_connection(ws_url, timeout=CDP_WS_TIMEOUT_S)
        ws.send(json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": js_sitekey, "returnByValue": True},
        }))
        result   = json.loads(ws.recv())
        ws.close()
        sitekey  = result.get("result", {}).get("result", {}).get("value", "")
    except Exception as e:
        logger.warning(f"[CAPTCHA] Falha ao extrair sitekey via CDP: {e}")
        return None

    if not sitekey:
        logger.warning("[CAPTCHA] sitekey não encontrada no DOM")
        return None

    try:
        ws = websocket.create_connection(ws_url, timeout=CDP_WS_TIMEOUT_S)
        ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {"expression": "navigator.userAgent", "returnByValue": True},
        }))
        ua_result  = json.loads(ws.recv())
        ws.close()
        user_agent = ua_result.get("result", {}).get("result", {}).get("value", "")
    except Exception as e:
        logger.warning(f"[CAPTCHA] Falha ao extrair userAgent: {e}")
        user_agent = ""

    logger.info(f"[CAPTCHA] sitekey={sitekey} | url={page_url}")
    return sitekey, page_url, user_agent, ws_url


def _polling_captcha_api(sitekey: str, page_url: str, user_agent: str, prefixo: str) -> str | None:
    """Submete o captcha para a API e faz polling até obter o token.
    Retorna o token ou None em caso de falha/timeout."""
    try:
        resp = requests.post(
            CAPTCHA_API_URL,
            json={
                "type":      "hcaptcha",
                "sitekey":   sitekey,
                "pageUrl":   page_url,
                "userAgent": user_agent,
                "useProxy":  True,
            },
            headers={"x-api-key": CAPTCHA_API_KEY},
            timeout=10,
            verify=False,
        )
        resp.raise_for_status()
        job_id = resp.json().get("jobId")
    except Exception as e:
        logger.error(f"[{prefixo}] Falha ao submeter para API: {e}")
        return None

    if not job_id:
        logger.error(f"[{prefixo}] API não retornou jobId.")
        return None

    logger.info(f"[{prefixo}] jobId={job_id} — aguardando resolução...")

    fim = time.time() + CAPTCHA_TIMEOUT_S
    while time.time() < fim:
        time.sleep(CAPTCHA_POLL_INTERVAL_S)
        try:
            data = requests.get(
                f"{CAPTCHA_API_URL}/{job_id}",
                headers={"x-api-key": CAPTCHA_API_KEY},
                timeout=10,
                verify=False,
            ).json()
        except Exception as e:
            logger.warning(f"[{prefixo}] Erro no polling: {e}")
            continue

        status = data.get("status")
        logger.info(f"[{prefixo}] status={status}")
        if status == "completed":
            return data.get("token")
        if status == "failed":
            logger.error(f"[{prefixo}] API falhou: {data.get('reason')}")
            return None

    logger.error(f"[{prefixo}] Timeout aguardando token ({CAPTCHA_TIMEOUT_S}s).")
    return None


def _injetar_token_via_cdp(js_inject: str, ws_url: str, prefixo: str) -> bool:
    """Executa js_inject no contexto da aba via CDP WebSocket. Retorna True em sucesso."""
    from websocket import create_connection
    try:
        ws = create_connection(ws_url, timeout=CDP_WS_TIMEOUT_S)
        ws.send(json.dumps({
            "id": 3,
            "method": "Runtime.evaluate",
            "params": {"expression": js_inject, "returnByValue": True},
        }))
        result = json.loads(ws.recv())
        ws.close()

        exc = result.get("result", {}).get("exceptionDetails")
        if exc:
            logger.warning(f"[{prefixo}] Exceção JS durante injeção: {exc}")
            return False

        valor = result.get("result", {}).get("result", {}).get("value", "{}")
        info  = json.loads(valor)
        for linha in info.get("log", []):
            logger.info(f"[{prefixo}] [JS] {linha}")

        if not info.get("ok"):
            logger.error(f"[{prefixo}] Falha na injeção: {info.get('motivo')}")
            return False

        logger.info(f"[{prefixo}] Token processado com sucesso.")
        return True

    except Exception as e:
        logger.error(f"[{prefixo}] Falha ao injetar token via CDP: {e}")
        return False


# =============================================================================
# Resolução de captcha — eCAC (PASSO 3: captcha na página de login do eCAC)
# =============================================================================

def _resolver_e_injetar_captcha_ecac() -> bool:
    """Resolve hCaptcha e injeta o token na página de login do eCAC.

    O eCAC usa data-callback="submitGovBr". Chamamos essa função diretamente
    com o token, após preencher o campo h-captcha-response no DOM.
    """
    dados = _extrair_sitekey_via_cdp()
    if not dados:
        return False
    sitekey, page_url, user_agent, ws_url = dados

    token = _polling_captcha_api(sitekey, page_url, user_agent, "CAPTCHA-ECAC")
    if not token:
        return False

    logger.info(f"[CAPTCHA-ECAC] Token obtido (primeiros 40 chars): {token[:40]}...")

    js_inject = f"""
    (function() {{
        var t = {json.dumps(token)};
        var log = [];

        // Preenche o campo h-captcha-response ANTES de chamar o callback
        // (o servidor valida o campo do DOM, não o argumento da função)
        var campo = document.querySelector('textarea[name="h-captcha-response"]')
                 || document.querySelector('[name="h-captcha-response"]');
        if (campo) {{
            campo.value = t;
            log.push('token setado no textarea h-captcha-response (id=' + campo.id + ')');
        }} else {{
            log.push('AVISO: textarea h-captcha-response não encontrado no DOM');
        }}

        // Chama o callback nativo do eCAC
        if (typeof window.submitGovBr === 'function') {{
            log.push('chamando window.submitGovBr(token)');
            try {{
                window.submitGovBr(t);
                return JSON.stringify({{ ok: true, log: log }});
            }} catch (e) {{
                log.push('exceção ao chamar submitGovBr: ' + e.message);
                return JSON.stringify({{ ok: false, motivo: 'exceção em submitGovBr', log: log }});
            }}
        }}

        // Fallback: clica no botão ou submete o form
        log.push('submitGovBr não encontrada — fallback via clique no botão');
        var btn = document.querySelector('input[type="image"][onclick*="validarHcaptcha"]');
        if (btn) {{
            log.push('clicando no botão Acesso Gov BR');
            btn.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true }}));
        }} else if (campo) {{
            var form = campo.closest('form');
            if (form) {{
                log.push('form.submit() no form loginCert');
                form.submit();
            }} else {{
                return JSON.stringify({{ ok: false, motivo: 'nenhum botão/form encontrado', log: log }});
            }}
        }} else {{
            return JSON.stringify({{ ok: false, motivo: 'campo e botão não encontrados', log: log }});
        }}

        return JSON.stringify({{ ok: true, log: log }});
    }})()
    """
    return _injetar_token_via_cdp(js_inject, ws_url, "CAPTCHA-ECAC")


# =============================================================================
# Resolução de captcha — SSO gov.br (PASSO 5: captcha pós-certificado)
# =============================================================================

def _resolver_e_injetar_captcha() -> bool:
    """Resolve hCaptcha e injeta o token na página do SSO acesso.gov.br.

    Monta um POST cru para certificado.<host>/login com os campos exatos
    capturados em uma resolução manual bem-sucedida. No eCAC (fallback),
    usa o mecanismo genérico de callback + field injection.
    """
    dados = _extrair_sitekey_via_cdp()
    if not dados:
        return False
    sitekey, page_url, user_agent, ws_url = dados

    token = _polling_captcha_api(sitekey, page_url, user_agent, "CAPTCHA-SSO")
    if not token:
        return False

    logger.info(f"[CAPTCHA-SSO] Token obtido (primeiros 40 chars): {token[:40]}...")

    js_inject = f"""
    (function() {{
        var t = {json.dumps(token)};
        var log = [];

        // Estratégia 1: SSO gov.br — POST cru reverso-engenheirado
        try {{
            var host = window.location.hostname || '';
            if (host.endsWith('acesso.gov.br')) {{
                var csrfEl    = document.querySelector('[name="_csrf"]');
                var captchaEl = document.querySelector('[name="h-captcha-response"]');
                if (csrfEl && captchaEl) {{
                    var params   = new URLSearchParams(window.location.search);
                    var clientId = params.get('client_id') || '';
                    var authId   = params.get('authorization_id') || '';
                    if (clientId && authId) {{
                        var hostSemSub = host.replace(/^certificado\\./, '');
                        var url = 'https://certificado.' + hostSemSub + '/login?client_id='
                            + encodeURIComponent(clientId)
                            + '&authorization_id=' + encodeURIComponent(authId);

                        var form = document.createElement('form');
                        form.method = 'POST';
                        form.action = url;
                        form.style.display = 'none';

                        var campos = {{
                            accountId: '',
                            _csrf: csrfEl.value || '',
                            operation: 'login-certificate',
                            'h-captcha-response': t,
                        }};
                        Object.keys(campos).forEach(function(nome) {{
                            var inp = document.createElement('input');
                            inp.type  = 'hidden';
                            inp.name  = nome;
                            inp.value = campos[nome];
                            form.appendChild(inp);
                        }});

                        document.body.appendChild(form);
                        log.push('SSO: POST cru → ' + url + ' (operation=login-certificate)');
                        form.submit();
                        return JSON.stringify({{ ok: true, log: log }});
                    }} else {{
                        log.push('SSO: client_id/authorization_id ausentes na URL — fallback');
                    }}
                }} else {{
                    log.push('SSO: campos _csrf/h-captcha-response não encontrados — fallback');
                }}
            }}
        }} catch (e) {{
            log.push('SSO: exceção na estratégia de POST cru: ' + e.message);
        }}

        // Estratégia 2: fallback genérico (eCAC ou SSO sem os campos acima)
        var campo = document.querySelector('textarea[name="h-captcha-response"]')
                 || document.querySelector('[name="h-captcha-response"]')
                 || document.querySelector('[name="g-recaptcha-response"]');

        if (!campo) {{
            return JSON.stringify({{ ok: false, motivo: 'campo h-captcha-response não encontrado', log: log }});
        }}
        campo.value = t;
        log.push('fallback: token setado em name=' + campo.name);

        var widget = document.querySelector('.h-captcha,[data-sitekey]');
        var cb     = widget && widget.getAttribute('data-callback');
        if (cb && typeof window[cb] === 'function') {{
            log.push('fallback: disparando callback ' + cb);
            window[cb](t);
            return JSON.stringify({{ ok: true, log: log }});
        }}

        var form2     = campo.closest('form');
        var btnSubmit = document.querySelector('#login-certificate')
                     || (form2 && form2.querySelector('button[type="submit"], input[type="submit"]'));
        if (btnSubmit) {{
            log.push('fallback: clicando no botão ' + (btnSubmit.id || btnSubmit.type));
            btnSubmit.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true }}));
        }} else if (form2) {{
            log.push('fallback: form.submit() puro');
            form2.submit();
        }} else {{
            return JSON.stringify({{ ok: false, motivo: 'nenhum form/botão encontrado', log: log }});
        }}

        return JSON.stringify({{ ok: true, log: log }});
    }})()
    """
    return _injetar_token_via_cdp(js_inject, ws_url, "CAPTCHA-SSO")


# =============================================================================
# Resolução de captcha — SSO gov.br PASSO 5 (funções dedicadas, não compartilhadas)
# =============================================================================

def _extrair_sitekey_via_cdp_sso() -> tuple[str, str, str, str] | None:
    """Igual a _extrair_sitekey_via_cdp, mas com retry de 10x para aguentar a
    queda breve do CDP durante a navegação eCAC → SSO.
    Usada EXCLUSIVAMENTE no PASSO 5. Não altera a função original."""
    import urllib.request as _ur, json as _json

    tabs = None
    for _try in range(10):
        try:
            with _ur.urlopen(f"{CDP_URL}/json", timeout=3) as r:
                tabs = _json.loads(r.read())
            break
        except Exception as e:
            logger.warning(f"[CAPTCHA-SSO] CDP /json tentativa {_try+1}/10 falhou: {e}")
            time.sleep(1)
    if tabs is None:
        logger.warning("[CAPTCHA-SSO] CDP /json não respondeu após 10 tentativas")
        return None

    ws_url   = None
    page_url = None
    for tab in tabs:
        if tab.get("type") == "page" and tab.get("url", "").startswith("http"):
            ws_url   = tab.get("webSocketDebuggerUrl")
            page_url = tab.get("url")
            break

    if not ws_url:
        logger.warning("[CAPTCHA-SSO] Nenhuma aba encontrada via CDP")
        return None

    try:
        import websocket
    except ImportError:
        logger.error("[CAPTCHA-SSO] websocket-client não instalado: pip install websocket-client")
        return None

    js_sitekey = """
    (function buscar(doc, prof) {
        if (prof > 5) return '';
        try {
            var el = doc.querySelector('[data-sitekey]');
            if (el) { var sk = el.getAttribute('data-sitekey'); if (sk) return sk; }
        } catch(e) {}
        var iframes = Array.from(doc.querySelectorAll('iframe') || []);
        for (var f of iframes) {
            var src = f.src || '';
            if (src.includes('hcaptcha')) {
                var m = src.match(/sitekey=([^&]+)/);
                if (m) return m[1];
            }
        }
        for (var f of iframes) {
            try { var r = buscar(f.contentDocument, prof+1); if (r) return r; } catch(e) {}
        }
        return '';
    })(document, 0)
    """

    # A página do SSO pode ainda estar carregando (ou o renderer ocupado) —
    # tenta algumas vezes antes de desistir.
    sitekey = ""
    for _try in range(1, CDP_SITEKEY_TENTATIVAS + 1):
        try:
            ws = websocket.create_connection(ws_url, timeout=CDP_WS_TIMEOUT_S)
            ws.send(json.dumps({
                "id": 1,
                "method": "Runtime.evaluate",
                "params": {"expression": js_sitekey, "returnByValue": True},
            }))
            result   = json.loads(ws.recv())
            ws.close()
            sitekey  = result.get("result", {}).get("result", {}).get("value", "")
            if sitekey:
                break
            logger.warning(
                f"[CAPTCHA-SSO] sitekey ainda não está no DOM "
                f"(tentativa {_try}/{CDP_SITEKEY_TENTATIVAS})"
            )
        except Exception as e:
            logger.warning(
                f"[CAPTCHA-SSO] Falha ao extrair sitekey via CDP "
                f"(tentativa {_try}/{CDP_SITEKEY_TENTATIVAS}): {e}"
            )
        time.sleep(5)

    if not sitekey:
        logger.warning("[CAPTCHA-SSO] sitekey não encontrada no DOM")
        return None

    try:
        ws = websocket.create_connection(ws_url, timeout=CDP_WS_TIMEOUT_S)
        ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {"expression": "navigator.userAgent", "returnByValue": True},
        }))
        ua_result  = json.loads(ws.recv())
        ws.close()
        user_agent = ua_result.get("result", {}).get("result", {}).get("value", "")
    except Exception as e:
        logger.warning(f"[CAPTCHA-SSO] Falha ao extrair userAgent: {e}")
        user_agent = ""

    logger.info(f"[CAPTCHA-SSO] sitekey={sitekey} | url={page_url}")
    return sitekey, page_url, user_agent, ws_url


def _resolver_e_injetar_captcha_sso() -> bool:
    """Clica no botão 'login-certificate', aguarda o JS da página preparar o form
    (muda action para certificado.sso... e preenche operation-field), resolve o
    hCaptcha invisible via API e injeta o token — deixando o submit nativo rodar.

    NÃO faz POST manual. O JS da página é quem monta o form correto.
    """
    dados = _extrair_sitekey_via_cdp_sso()
    if not dados:
        return False
    sitekey, page_url, user_agent, ws_url = dados

    # ── Passo 1: clicar no botão login-certificate via CDP (aciona o JS da página)
    js_clicar = """
    (() => {
        const btn = document.getElementById('login-certificate');
        if (!btn) return JSON.stringify({ok: false, erro: 'botão login-certificate não encontrado'});
        btn.click();
        return JSON.stringify({ok: true, action_antes: btn.form ? btn.form.action : 'sem form'});
    })()
    """
    try:
        import websocket as _ws
        ws = _ws.create_connection(ws_url, timeout=CDP_WS_TIMEOUT_S)
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": js_clicar}}))
        res = json.loads(ws.recv())
        ws.close()
        val = json.loads(res.get("result", {}).get("result", {}).get("value", "{}"))
        if not val.get("ok"):
            logger.error(f"[CAPTCHA-SSO] Falha ao clicar em login-certificate: {val}")
            return False
        logger.info(f"[CAPTCHA-SSO] Botão login-certificate clicado. Form action antes: {val.get('action_antes')}")
    except Exception as e:
        logger.error(f"[CAPTCHA-SSO] Erro ao clicar via CDP: {e}")
        return False

    # ── Passo 2: aguarda o JS da página mudar o action do form para certificado.
    time.sleep(2)

    # ── Passo 3: resolve o captcha via API
    token = _polling_captcha_api(sitekey, page_url, user_agent, "CAPTCHA-SSO")
    if not token:
        logger.error("[CAPTCHA-SSO] Não foi possível obter token da API.")
        return False

    logger.info(f"[CAPTCHA-SSO] Token obtido (primeiros 40 chars): {token[:40]}...")

    # ── Passo 4: injeta token no campo h-captcha-response e submete o form
    js_inject = f"""
    (() => {{
        const log = [];

        // Pega campo h-captcha-response (qualquer id que comece com h-captcha-response)
        const campo = document.querySelector('[name="h-captcha-response"]');
        if (!campo) return JSON.stringify({{ok: false, log: ['campo h-captcha-response não encontrado']}});

        // Verifica se o form já tem action correto (deve conter 'certificado.')
        const form = campo.form || document.getElementById('loginData');
        const action = form ? form.action : '';
        log.push('form action: ' + action);

        if (!action.includes('certificado.')) {{
            log.push('AVISO: action ainda não contém certificado. — JS da página pode não ter rodado');
        }}

        // Injeta token
        const nativeInputValueSetter = Object.getOwnPropertyDescriptor(
            window.HTMLTextAreaElement.prototype, 'value'
        ).set;
        nativeInputValueSetter.call(campo, '{token}');
        campo.dispatchEvent(new Event('input', {{bubbles: true}}));
        campo.dispatchEvent(new Event('change', {{bubbles: true}}));
        log.push('token injetado, len=' + campo.value.length);

        // Verifica se operation-field está preenchido
        const opField = document.getElementById('operation-field');
        log.push('operation-field value: ' + (opField ? opField.value : 'NÃO ENCONTRADO'));

        // Submete o form
        if (form) {{
            log.push('submetendo form: ' + form.id + ' → ' + form.action);
            form.submit();
            return JSON.stringify({{ok: true, log}});
        }} else {{
            return JSON.stringify({{ok: false, log: log.concat(['form não encontrado'])}});
        }}
    }})()
    """

    return _injetar_token_via_cdp(js_inject, ws_url, "CAPTCHA-SSO")

# =============================================================================
# Exceções de domínio
# =============================================================================

class SemProcuracaoError(Exception):
    """CNPJ sem procuração eletrônica — nenhum documento é baixável."""


# =============================================================================
# Troca de perfil
# =============================================================================

_VARIANTES_ALTERAR_PERFIL = [
    "alterar_perfil_de_acesso_1.png",
    "alterar_perfil_de_acesso_2.png",
    "alterar_perfil_de_acesso_3.png",
    "alterar_perfil_de_acesso_4.png",
    "alterar_perfil_de_acesso_5.png",
]


def _clicar_alterar_perfil_de_acesso(erro_msg: str):
    """Itera pelas variantes de 'alterar perfil de acesso' e clica na primeira."""
    for variante in _VARIANTES_ALTERAR_PERFIL:
        logger.info(f"[PERFIL] Tentando variante '{variante}'...")
        if esperar_imagem(variante, timeout=10, clicar=True):
            logger.info(f"[PERFIL] Variante '{variante}' encontrada e clicada.")
            return
    raise Exception(erro_msg)


def _trocar_perfil_cnpj(cnpj: str):
    clicar_imagem("alterar_perfil.png", "Botão alterar perfil não encontrado")
    _clicar_alterar_perfil_de_acesso(
        "Nenhuma variante de 'alterar perfil de acesso' encontrada ao abrir modal"
    )

    for i in range(4):
        time.sleep(1)
        pyautogui.press("tab")
        logger.info(f"[PERFIL] Tab {i + 1}/4")

    time.sleep(1)
    pyautogui.hotkey("ctrl", "a")
    pyautogui.write(cnpj, interval=random.uniform(0.08, 0.18))
    pyautogui.press("tab")
    pyautogui.press("enter")
    time.sleep(8)

    if esperar_imagem("sem_procuracao.png", timeout=5):
        salvar_screenshot("sem_procuracao")
        logger.info("[PERFIL] Sem procuração — fechando modal...")
        _clicar_alterar_perfil_de_acesso(
            "Não foi possível fechar o modal de perfil (sem procuração)"
        )
        time.sleep(0.5)
        pyautogui.press("tab")
        time.sleep(1)
        pyautogui.press("enter")
        time.sleep(2)
        raise SemProcuracaoError(
            f"CNPJ {cnpj} não possui procuração eletrônica no eCAC."
        )


# =============================================================================
# Fluxo principal de login
# =============================================================================

def _aguardar_url(condicao, timeout_s: float, descricao: str, intervalo_s: float = 3.0) -> str | None:
    """Consulta a URL atual até `condicao(url)` ser verdadeira ou estourar o tempo.
    Retorna a URL que satisfez a condição, ou a última lida (pode ser None)."""
    logger.info(f"[URL] Aguardando {descricao} (até {timeout_s:.0f}s)...")
    fim = time.time() + timeout_s
    url = None
    while True:
        url = _ler_url_atual()
        if url and condicao(url):
            return url
        if time.time() >= fim:
            return url
        time.sleep(intervalo_s)


def executar_login(cnpj: str, certificado_id: int, max_tentativas: int = 6) -> bool:
    """Login gov.br via certificado digital com retry e resolução de captcha.

    Fluxo:
        eCAC login → (captcha eCAC?) → SSO gov.br → (captcha SSO?) →
        diálogo nativo de certificado → portal eCAC → (troca de perfil?)

    Parâmetros
    ----------
    cnpj : str
        CNPJ do procurado. Passado vazio ("") pelo session_renewer — nesse
        caso a troca de perfil (PASSO 7) é pulada.
    certificado_id : int
        ID lógico (chave de MAPA_CERTIFICADOS) ou posição direta na janela
        de seleção. O session_renewer passa `posicao_windows` diretamente.
    max_tentativas : int
        Número máximo de tentativas antes de levantar RuntimeError.

    Retorna True em caso de sucesso.
    Levanta SemProcuracaoError ou RuntimeError em falha fatal.
    """
    logger.info(f"[LOGIN] Iniciando. CNPJ='{cnpj}' | certificado_id={certificado_id}")

    for tentativa in range(1, max_tentativas + 1):
        logger.info(f"[LOGIN] === Tentativa {tentativa}/{max_tentativas} ===")

        # ── PASSO 1: abre o Chrome ────────────────────────────────────────────
        logger.info("[LOGIN] [PASSO 1] Abrindo o Google Chrome")
        if not abrir_chrome():
            raise RuntimeError("Chrome não encontrado em nenhum caminho padrão.")

        # Diagnóstico CDP logo após a abertura (ajuda a depurar timing)
        dados_teste = _extrair_sitekey_via_cdp()
        if dados_teste:
            sitekey_t, page_url_t, ua_t, ws_url_t = dados_teste
            logger.info(f"[LOGIN] [CDP] sitekey={sitekey_t} | page_url={page_url_t}")
        else:
            logger.warning("[LOGIN] [CDP] sitekey não encontrada na página atual (normal se o captcha ainda não apareceu).")

        # ── PASSO 2: clica em 'Entrar com gov.br' ────────────────────────────
        logger.info("[LOGIN] [PASSO 2] Clicar em 'Entrar com gov.br'")
        _VARIANTES_ENTRA_GOV = [
            "entra_gov.png",
            "entra_gov_1.png",
            "entra_gov_2.png",
            "entra_gov_3.png",
        ]
        _botao_gov_encontrado = False
        for _variante_gov in _VARIANTES_ENTRA_GOV:
            _caminho_variante = os.path.join(IMG_DIR, _variante_gov)
            if not os.path.exists(_caminho_variante):
                continue
            logger.info(f"[LOGIN] [PASSO 2] Tentando variante '{_variante_gov}'...")
            if esperar_imagem(_variante_gov, timeout=15, clicar=True):
                logger.info(f"[LOGIN] [PASSO 2] Botão encontrado via '{_variante_gov}'.")
                _botao_gov_encontrado = True
                break

        if not _botao_gov_encontrado:
            logger.error("[LOGIN] [PASSO 2] Nenhuma variante de entra_gov encontrada.")
            salvar_screenshot("passo2_falhou", tentativa)
            _fechar_chrome_e_aguardar()
            continue

        time.sleep(12)

        # ── PASSO 3: captcha inicial no eCAC ─────────────────────────────────
        logger.info("[LOGIN] [PASSO 3] Verificando captcha inicial (eCAC)...")
        if _captcha_visivel(timeout_s=8):
            logger.info("[LOGIN] Captcha eCAC detectado — resolvendo com _resolver_e_injetar_captcha_ecac...")
            if not _resolver_e_injetar_captcha_ecac():
                logger.warning("[LOGIN] Captcha eCAC não resolvido — reiniciando.")
                salvar_screenshot("captcha_ecac_falhou", tentativa)
                _fechar_chrome_e_aguardar()
                continue
            time.sleep(12)

        # ── Verificação: deve estar no SSO agora ──────────────────────────────
        url = _aguardar_url(
            lambda u: _esta_no_sso(u) or _esta_no_portal_ecac(u),
            ESPERA_SSO_S, "página do SSO gov.br (ou portal, se já logou)",
        )
        if url and _esta_no_portal_ecac(url):
            # O login já se completou sem passar pelo SSO (certificado/sessão
            # reaproveitados). NÃO reiniciar: isso fecharia um login válido.
            logger.info(f"[LOGIN] Já estamos no portal eCAC ({url}) — pulando SSO e certificado.")
            if cnpj:
                logger.info(f"[LOGIN] [PASSO 7] Trocando perfil para CNPJ={cnpj}")
                _trocar_perfil_cnpj(cnpj)
            logger.info("[LOGIN] Login finalizado com sucesso.")
            return True
        if url is None or not _esta_no_sso(url):
            logger.warning(f"[LOGIN] Esperava SSO, mas URL é '{url}' — reiniciando.")
            salvar_screenshot("aguardava_sso", tentativa)
            _fechar_chrome_e_aguardar()
            continue
        logger.info(f"[LOGIN] SSO confirmado: {url}")

        # ── PASSO 4: clica em 'Seu certificado digital' ───────────────────────
        logger.info("[LOGIN] [PASSO 4] Clicar em 'Seu certificado digital'")
        clicar_imagem("seu_certificado.png", "Botão 'Certificado digital' não encontrado")
        time.sleep(12)

        # ── PASSO 5: captcha pós-certificado (SSO) ────────────────────────────
        # O captcha do SSO é invisible (size=invisible) — nunca aparece visualmente.
        # Por isso sempre chamamos a resolução, sem depender de _captcha_visivel().

        logger.info("[LOGIN] [PASSO 5] Resolvendo captcha SSO invisible...")
        time.sleep(5)  # aguarda CDP estabilizar após navegação eCAC→SSO
        if _resolver_e_injetar_captcha_sso():
            time.sleep(12)
        else:
            # Não fecha o Chrome aqui: o clique em 'Seu certificado digital' pode
            # já ter aberto o diálogo nativo de certificado, que trava o CDP
            # (por isso o "Connection timed out"). Tenta selecionar mesmo assim
            # e só reinicia se o portal não abrir.
            logger.warning(
                "[LOGIN] Captcha SSO não resolvido via CDP — tentando selecionar "
                "o certificado mesmo assim antes de reiniciar."
            )
            salvar_screenshot("captcha_sso_falhou", tentativa)

        # ── PASSO 6: diálogo nativo de seleção de certificado ────────────────
        logger.info("[LOGIN] [PASSO 6] Selecionando o certificado")
        selecionar_certificado(certificado_id)

        # ── Verificação: deve estar no portal eCAC agora ──────────────────────
        url = _aguardar_url(_esta_no_portal_ecac, ESPERA_PORTAL_S, "portal eCAC")
        if url is None or not _esta_no_portal_ecac(url):
            logger.warning(f"[LOGIN] Esperava portal eCAC, mas URL é '{url}' — reiniciando.")
            salvar_screenshot("aguardava_portal", tentativa)
            _fechar_chrome_e_aguardar()
            continue
        logger.info(f"[LOGIN] Portal eCAC confirmado: {url}")

        # ─────────────────────────────────────────── Login realizado ──────────

        # ── PASSO 7 (opcional): troca de perfil para CNPJ ────────────────────
        if cnpj:
            logger.info(f"[LOGIN] [PASSO 7] Trocando perfil para CNPJ={cnpj}")
            _trocar_perfil_cnpj(cnpj)

        logger.info("[LOGIN] Login finalizado com sucesso.")
        return True

    raise RuntimeError(
        f"[LOGIN] Fluxo falhou após {max_tentativas} tentativa(s) sem concluir o login."
    )


# =============================================================================
# Entry point (uso standalone)
# =============================================================================

def main():
    """Lê as variáveis definidas em CONFIGURAÇÃO (topo do arquivo) e executa o login."""
    if os.getenv("AUTO_LOGIN") != "1":
        print("standalone_login: desativado nesta versão (login manual pelo painel_sessions.py). "
              "Rode com AUTO_LOGIN=1 para usar.")
        sys.exit(0)

    global logger
    logger = criar_logger(LOG_ID)

    logger.info("=" * 60)
    logger.info(
        f"standalone_login.py | CNPJ={CNPJ} | "
        f"certificado_id={CERTIFICADO_ID} | tentativas={TENTATIVAS}"
    )
    logger.info("=" * 60)
    logar_resolucao_tela()

    try:
        sucesso = executar_login(
            cnpj=CNPJ,
            certificado_id=CERTIFICADO_ID,
            max_tentativas=TENTATIVAS,
        )
        if sucesso:
            logger.info("RESULTADO: SUCESSO — login e seleção de certificado concluídos.")
            print("\nResultado: SUCESSO. Login concluído e portal eCAC aberto.")
            sys.exit(0)

    except SemProcuracaoError as e:
        logger.error(f"RESULTADO: SEM PROCURAÇÃO — {e}")
        print(f"\nResultado: SEM PROCURAÇÃO para CNPJ {CNPJ}.")
        sys.exit(2)

    except Exception as e:
        logger.error(f"RESULTADO: FALHA — {e}")
        logger.debug(traceback.format_exc())
        print(f"\nResultado: FALHA no login. Detalhe: {e}")
        print("Veja o log em:", os.path.join(LOGS_DIR, f"log_{LOG_ID}.txt"))
        sys.exit(1)


if __name__ == "__main__":
    main()