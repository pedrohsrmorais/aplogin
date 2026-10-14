"""
captura_manual.py
=================
Modo guiado: o usuário faz o login manualmente no Chrome,
depois o script captura os cookies e salva na session correspondente.

Fluxo:
    1. Abre o Chrome na página de login do eCAC (opcional)
    2. Usuário faz o login manualmente com o certificado desejado
    3. O script detecta sozinho quando a URL chega em cav.receita.fazenda.gov.br/ecac
       (= login feito, cookies prontos) — ENTER força a captura antes disso
    4. Captura os cookies via CDP/Playwright
    5. Salva no sessions/<id>.json e marca como active

Uso:
    python captura_manual.py --id 1
    python captura_manual.py --id 1 --sem-chrome   # não abre o Chrome automaticamente
"""

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

import chrome_perfis

# ── Configuração ──────────────────────────────────────────────────────────────

BASE_DIR     = Path(__file__).parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
LOGS_DIR     = Path(__file__).parent / "logs"

LOGS_DIR.mkdir(exist_ok=True)
SESSIONS_DIR.mkdir(exist_ok=True)

CDP_PORT = 9222
CDP_URL  = f"http://localhost:{CDP_PORT}"
URL_LOGIN = "https://cav.receita.fazenda.gov.br/autenticacao/login"

# Login concluído = Chrome chegou em https://cav.receita.fazenda.gov.br/ecac...
HOST_ECAC    = "cav.receita.fazenda.gov.br"
PREFIXO_ECAC = "/ecac"
ESPERA_POS_LOGIN_S = 3   # deixa o portal terminar de gravar os cookies

CHROME_USER_DATA_DIR = str(Path(__file__).parent / "_chrome_profile_ecac")

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    # Linux
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    # macOS
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

MAPA_CERTIFICADOS = {
    1: "Studio Audit",
    2: "Studio Agro",
    3: "Studio Varejo",
    4: "Braga Monteiro",
    5: "SpaceW",
    6: "Studio Bank",
    7: "Alianca",
    8: "Audit Tecnologia",
    9: "Studio Store",
}

# ── Logger ────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOGS_DIR / "captura_manual.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("captura_manual")


# ── Helpers ───────────────────────────────────────────────────────────────────

def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def login_concluido(url: str | None) -> bool:
    """True quando a URL está no portal do eCAC (caminho /ecac) — login feito."""
    if not url:
        return False
    partes = urlparse(url)
    return (partes.hostname or "").lower() == HOST_ECAC and \
        partes.path.lower().startswith(PREFIXO_ECAC)


def _abas_chrome() -> list[dict] | None:
    """Abas http(s) do Chrome aberto com a porta de debug (None = Chrome fora do ar)."""
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json", timeout=3) as r:
            abas = json.loads(r.read())
    except Exception:
        return None
    return [a for a in abas if a.get("type") == "page" and a.get("url", "").startswith("http")]


def url_atual_chrome() -> str | None:
    """URL da primeira aba http(s) do Chrome aberto com a porta de debug."""
    abas = _abas_chrome()
    return abas[0]["url"] if abas else None


def _texto_aba(ws_url: str) -> str:
    import websocket
    ws = websocket.create_connection(ws_url, timeout=5)
    try:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
            "expression": "document.body ? document.body.innerText : ''",
            "returnByValue": True,
        }}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                return msg.get("result", {}).get("result", {}).get("value") or ""
    finally:
        ws.close()


def texto_paginas_chrome() -> str:
    """Texto visível de todas as abas http(s) do Chrome (vazio se não der para ler)."""
    textos = []
    for aba in _abas_chrome() or []:
        if aba.get("webSocketDebuggerUrl"):
            try:
                textos.append(_texto_aba(aba["webSocketDebuggerUrl"]))
            except Exception as e:
                logger.warning(f"[CDP] Não consegui ler o texto de uma aba: {e!r}")
    return "\n".join(textos)


def exigir_dependencias():
    """Falha na hora, ANTES de o operador gastar um login, se faltar módulo no Python em uso
    (foi assim que um login válido da Varejo se perdeu: sem 'websocket' a página lia vazia)."""
    faltando = []
    for modulo, pacote in (("websocket", "websocket-client"), ("playwright", "playwright")):
        try:
            __import__(modulo)
        except ImportError:
            faltando.append(pacote)
    if faltando:
        raise RuntimeError(f"faltam módulos no Python {sys.executable}: {', '.join(faltando)}. "
                           f"Instale com: \"{sys.executable}\" -m pip install {' '.join(faltando)}")


# Cabeçalho do portal: "Titular (Acesso GOV.BR por Certificado): 36.480.461/0001-56 - SPACEW ..."
RE_TITULAR = re.compile(r"Titular[^:\n]*:\s*(\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})\s*-\s*([^\n]+)")


class CertificadoErrado(RuntimeError):
    pass


def so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def formatar_cnpj(cnpj) -> str:
    c = so_digitos(cnpj)
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}" if len(c) == 14 else str(cnpj)


def titular_chrome() -> tuple[str, str] | None:
    """(cnpj, razão social) do titular logado no portal aberto no Chrome, ou None."""
    m = RE_TITULAR.search(texto_paginas_chrome())
    if not m:
        return None
    nome = re.split(r"\s+(?:Responsável|Procurador)", m.group(2))[0].strip()
    return so_digitos(m.group(1)), nome


def ler_session(session_id: int) -> dict:
    path = SESSIONS_DIR / f"{session_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def posicao_na_lista(cnpj) -> int | None:
    """Posição (1-based) do certificado do CNPJ na lista do Chrome: só certificados
    válidos e com chave privada, validade mais longa primeiro (empate: emitido mais
    recente). Muda quando um certificado é instalado/renovado — por isso é calculada."""
    import subprocess
    alvo = so_digitos(cnpj)
    if len(alvo) != 14:
        return None
    ps = ("Get-ChildItem Cert:\\CurrentUser\\My | Where-Object { $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) } | "
          "Sort-Object @{e={$_.NotAfter};Descending=$true}, @{e={$_.NotBefore};Descending=$true} | "
          "ForEach-Object { $_.Subject }")
    saida = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    for pos, subject in enumerate((l for l in saida.splitlines() if l.strip()), 1):
        m = re.search(r":(\d{14})\b", subject)
        if m and m.group(1) == alvo:
            return pos
    return None


def gravar_json_atomico(path: Path, data: dict):
    """Escreve em .tmp e troca: quem lê (painel, API) nunca vê o JSON pela metade."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def atualizar_session(session_id: int, **campos) -> dict:
    data = ler_session(session_id)
    if data:
        data.update(campos)
        gravar_json_atomico(SESSIONS_DIR / f"{session_id}.json", data)
    return data


def marcar_inativa(session_id: int, mensagem: str):
    atualizar_session(session_id, status="inactive", error_message=mensagem, last_verified_at=agora_iso())
    logger.warning(f"[SESSION] Session {session_id} marcada como inativa: {mensagem}")


def session_por_cnpj(cnpj: str) -> int | None:
    for path in SESSIONS_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if so_digitos(data.get("cnpj")) == cnpj:
            return data.get("id")
    return None


class TitularNaoConfirmado(RuntimeError):
    pass


QUARENTENA_DIR = SESSIONS_DIR.parent / "sessions_quarentena"


def _quarentena(session_id: int, cookies: list[dict]) -> Path:
    """Guarda cookies de um login que não deu para conferir: uma sessão fiscal nova
    nunca pode se perder só porque a conferência falhou."""
    QUARENTENA_DIR.mkdir(exist_ok=True)
    arquivo = QUARENTENA_DIR / f"{session_id}_{datetime.now():%Y%m%d_%H%M%S}.json"
    gravar_json_atomico(arquivo, {"session_id": session_id, "capturado_em": agora_iso(), "cookies": cookies})
    logger.warning(f"[QUARENTENA] {len(cookies)} cookies guardados em {arquivo}")
    return arquivo


def _recarregar_portal(session_id: int):
    """Leva a aba do Chrome do certificado de volta a /ecac/ (a página logo após o login
    às vezes é uma tela intermediária ou ainda não montou o cabeçalho 'Titular')."""
    paginas = chrome_perfis.abas(session_id)
    if not paginas:
        return
    aba = next((a for a in paginas if urlparse(a["url"]).hostname == "cav.receita.fazenda.gov.br"), paginas[0])
    try:
        chrome_perfis.cdp(aba["webSocketDebuggerUrl"], "Page.navigate", {"url": "https://cav.receita.fazenda.gov.br/ecac/"})
    except Exception as e:
        logger.warning(f"[CONFERE] Não consegui recarregar o portal: {e}")


def salvar_conferido(session_id: int, cookies: list[dict], tentativas: int = 8) -> tuple[str, str] | None:
    """Confere no portal se o certificado logado é o da session antes de salvar.

    Certificado errado → os cookies vão para a session do certificado que de fato
    logou (se cadastrado) e levanta CertificadoErrado. Retorna o titular conferido."""
    esperado = so_digitos(ler_session(session_id).get("cnpj"))

    titular = None
    for i in range(tentativas):
        titular = titular_chrome()
        if titular:
            break
        if i == 2:
            logger.warning(f"[CONFERE] 'Titular' não apareceu na página — recarregando o portal. "
                           f"Trecho da página: {texto_paginas_chrome()[:160]!r}")
            _recarregar_portal(session_id)
            time.sleep(6)
        else:
            time.sleep(2)

    if not esperado:
        logger.warning(f"[CONFERE] Session {session_id} sem CNPJ cadastrado — salvando sem conferir o titular")
        salvar_session(session_id, cookies, titular)
        return titular
    if not titular:
        arquivo = _quarentena(session_id, cookies)
        raise TitularNaoConfirmado("não foi possível confirmar no portal qual certificado entrou "
                                   f"(titular não encontrado na página). Os cookies NÃO foram para a session, "
                                   f"mas ficaram guardados em {arquivo}")

    cnpj, nome = titular
    logger.info(f"[CONFERE] Titular logado: {formatar_cnpj(cnpj)} - {nome}")
    if cnpj != esperado:
        msg = (f"CERTIFICADO ERRADO: entrou como {nome} ({formatar_cnpj(cnpj)}), "
               f"esperado {ler_session(session_id).get('razao_social') or ''} ({formatar_cnpj(esperado)})")
        dona = session_por_cnpj(cnpj)
        if dona is not None and dona != session_id:
            salvar_session(dona, cookies, titular)
            msg += f" — os cookies foram salvos na session {dona}, que é desse certificado"
        raise CertificadoErrado(msg)

    salvar_session(session_id, cookies, titular)
    return titular


MSG_LOTADO = ("certificado lotado: número máximo de dispositivos conectados (eCAC código 93003). "
              "Alguém precisa clicar em 'Sair com Segurança' em outro dispositivo, ou tente mais tarde.")


def marcar_lotado(session_id: int, origem: str):
    """Grava na session que o certificado está lotado no eCAC (93003). A API responde
    'indisponível' aos clientes até um login dar certo ou alguém liberar (POST /renovar).
    Status e cookies atuais não são alterados."""
    path = SESSIONS_DIR / f"{session_id}.json"
    data = ler_session(session_id)
    if not data:
        return
    agora = agora_iso()
    data["indisponivel"] = {
        "motivo":      "certificado_lotado",
        "codigo_ecac": "93003",
        "mensagem":    MSG_LOTADO,
        "desde":       agora,
        "origem":      origem,
    }
    data["error_message"]    = f"Certificado lotado no eCAC (93003) — detectado em: {origem}"
    data["last_verified_at"] = agora
    gravar_json_atomico(path, data)
    logger.warning(f"[SESSION] Session {session_id} marcada como INDISPONÍVEL (lotada) | origem: {origem}")


def certificado_lotado(texto: str | None = None, url: str | None = None) -> bool:
    """eCAC código 93003: limite de dispositivos conectados ao certificado atingido.
    A página de erro fica em /autenticacao/Error/Erro/93003."""
    if "/erro/93003" in (url or "").lower():
        return True
    t = (texto or "").lower()
    return "máximo de dispositivos" in t or bool(re.search(r"c[óo]digo:\s*93003", t))


def cookie_header(cookies: list[dict] | None) -> str:
    """Cookies do eCAC no formato do header HTTP 'Cookie' (nome=valor; ...)."""
    return "; ".join(
        f"{c['nome']}={c['valor']}"
        for c in cookies or []
        if HOST_ECAC.endswith((c.get("dominio") or "").lstrip("."))
    )


def encontrar_chrome() -> str | None:
    import os
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            return caminho
    return None


def usar_session(session_id: int):
    """Aponta as funções de CDP deste módulo para o Chrome do certificado (porta/perfil próprios)."""
    global CDP_PORT, CDP_URL, CHROME_USER_DATA_DIR
    CDP_PORT             = chrome_perfis.porta(session_id)
    CDP_URL              = chrome_perfis.cdp_url(session_id)
    CHROME_USER_DATA_DIR = chrome_perfis.perfil(session_id)


def abrir_chrome(session_id: int):
    """Abre o Chrome do certificado na página de login. Fecha só o Chrome DESTE
    certificado (os dos outros continuam abertos) e começa com o perfil limpo."""
    import subprocess, shutil

    usar_session(session_id)
    chrome = encontrar_chrome()
    if not chrome:
        logger.warning("[CHROME] Executável não encontrado — abra o Chrome manualmente.")
        return

    fechados = chrome_perfis.fechar(session_id)
    if fechados:
        logger.info(f"[CHROME] Chrome anterior da session {session_id} fechado ({fechados} processo(s))")
        time.sleep(2)

    perfil = Path(CHROME_USER_DATA_DIR)
    if perfil.exists():
        shutil.rmtree(perfil, ignore_errors=True)
        logger.info(f"[CHROME] Perfil limpo: {perfil}")

    logger.info(f"[CHROME] Abrindo Chrome da session {session_id} | porta {CDP_PORT}")
    subprocess.Popen([chrome, URL_LOGIN, *chrome_perfis.flags(session_id)],
                     stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    time.sleep(3)
    logger.info("[CHROME] Chrome aberto. Faça o login manualmente.")


def extrair_cookies() -> list[dict]:
    """Conecta ao Chrome via CDP e extrai todos os cookies."""
    cookies_raw = []

    with sync_playwright() as pw:
        logger.info(f"[COOKIES] Conectando ao Chrome via CDP ({CDP_URL})...")
        browser = pw.chromium.connect_over_cdp(CDP_URL)

        for context in browser.contexts:
            for c in context.cookies():
                expires = c.get("expires", -1)
                cookies_raw.append({
                    "nome":      c["name"],
                    "valor":     c["value"],
                    "dominio":   c["domain"],
                    "path":      c.get("path", "/"),
                    "http_only": c.get("httpOnly", False),
                    "secure":    c.get("secure", False),
                    "samesite":  c.get("sameSite"),
                    "expira":    (
                        datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
                        if expires and expires > 0 else None
                    ),
                })

        browser.close()

    logger.info(f"[COOKIES] {len(cookies_raw)} cookies extraídos.")
    return cookies_raw


def salvar_session(session_id: int, cookies: list[dict], titular: tuple[str, str] | None = None):
    """Salva os cookies no arquivo de session e marca como active.
    Prefira salvar_conferido(), que confere o certificado antes."""
    path = SESSIONS_DIR / f"{session_id}.json"

    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        # Cria estrutura mínima se o arquivo não existir
        data = {
            "id":              session_id,
            "nome":            MAPA_CERTIFICADOS.get(session_id, f"Session {session_id}"),
            "posicao_windows": session_id,
            "created_at":      agora_iso(),
        }

    agora = agora_iso()
    data.update({
        "status":           "active",
        "logged_in_at":     agora,
        "last_verified_at": agora,
        "error_message":    None,
        "cookies":          cookies,
        "total_cookies":    len(cookies),
        "titular_cnpj":     titular[0] if titular else None,
        "titular_nome":     titular[1] if titular else None,
        "indisponivel":     None,   # login deu certo = certificado liberado
    })

    gravar_json_atomico(path, data)
    logger.info(f"[SESSION] Salvo em {path} | {len(cookies)} cookies | status: active")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Captura manual de cookies do eCAC")
    parser.add_argument(
        "--id",
        type=int,
        required=True,
        help="ID da session a salvar (1–9)",
    )
    parser.add_argument(
        "--sem-chrome",
        action="store_true",
        help="Não abre o Chrome automaticamente (você já abriu manualmente)",
    )
    args = parser.parse_args()

    session_id = args.id
    nome = MAPA_CERTIFICADOS.get(session_id, f"Session {session_id}")

    print()
    print("=" * 55)
    print(f"  captura_manual.py  |  Session {session_id} — {nome}")
    print("=" * 55)

    # 1. Abre o Chrome (opcional)
    usar_session(session_id)
    if not args.sem_chrome:
        print("\n[1] Abrindo Chrome na página de login do eCAC...")
        abrir_chrome(session_id)
    else:
        print(f"\n[1] Modo --sem-chrome: abra o Chrome com --remote-debugging-port={CDP_PORT} "
              f"--user-data-dir={CHROME_USER_DATA_DIR}")

    # 2. Aguarda login manual — detecta sozinho a chegada em /ecac
    import threading
    enter = threading.Event()
    threading.Thread(target=lambda: (input(), enter.set()), daemon=True).start()

    print()
    print("─" * 55)
    print(f"  Faça o login com o certificado: {nome}")
    print("  A captura é automática quando o Chrome chegar no portal (/ecac).")
    print("  (ENTER captura na hora, sem esperar a detecção)")
    print("─" * 55)

    while not enter.is_set():
        url = url_atual_chrome()
        if certificado_lotado(url=url):
            marcar_lotado(session_id, "captura_manual.py")
            print(f"\n[LOTADO] {MSG_LOTADO}")
            print("A session foi marcada como indisponível: a API avisa os clientes para usar outro certificado.")
            sys.exit(2)
        if login_concluido(url):
            logger.info(f"[LOGIN] Portal eCAC detectado: {url}")
            break
        time.sleep(2)

    # 3. Deixa o portal terminar de gravar os cookies
    time.sleep(ESPERA_POS_LOGIN_S)

    # 4. Captura cookies
    try:
        cookies = extrair_cookies()
    except Exception as e:
        logger.error(f"[ERRO] Falha ao capturar cookies: {e}")
        print(f"\n[ERRO] {e}")
        print(f"Verifique se o Chrome está aberto com --remote-debugging-port={CDP_PORT}")
        sys.exit(1)

    if not cookies:
        print("\n[ERRO] Nenhum cookie capturado. Verifique se o login foi concluído.")
        sys.exit(1)

    # 5. Confere o certificado e salva
    try:
        salvar_conferido(session_id, cookies)
    except Exception as e:
        print(f"\n[ERRO] {e}")
        sys.exit(1)

    print()
    print("=" * 55)
    print(f"  ✓ Session {session_id} ({nome}) salva com sucesso!")
    print(f"  ✓ {len(cookies)} cookies capturados.")
    print("=" * 55)
    print()


if __name__ == "__main__":
    main()