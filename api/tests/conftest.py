"""Ambiente comum dos testes (definido antes de qualquer import do app)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

os.environ.setdefault("API_SECRET", "teste")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="receita-api-"))
os.environ.setdefault("URL_AUTORIZACOES", "http://127.0.0.1:8765/servico/autorizacoes/minhas-autorizacoes")
os.environ.setdefault("URL_SESSOES_GOOGLE", "http://127.0.0.1:8765/")   # sessões Google: página inicial da réplica
os.environ.setdefault("KEEPALIVE_INTERVALO_S", "0")
os.environ.setdefault("APP_DESKTOP_DIR", tempfile.mkdtemp(prefix="receita-app-desktop-"))   # botão "Download"
os.environ.setdefault("NAV_TIMEOUT_S", "15")
os.environ.setdefault("ESPERA_INATIVA_S", "8")    # curto nos testes (padrão 40)
# Login central: réplica do apusers (tests/mock_apusers.py)
PORTA_APUSERS = 8766
APUSERS = f"http://127.0.0.1:{PORTA_APUSERS}"
os.environ.setdefault("APUSERS_URL", APUSERS)
os.environ.setdefault("APUSERS_KEY", "aps_0123456789abcdef_chave-de-teste-do-aplogin")


@pytest.fixture(scope="session", autouse=True)
def mock_apusers():
    proc = subprocess.Popen([sys.executable, str(Path(__file__).parent / "mock_apusers.py"), str(PORTA_APUSERS)])
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", PORTA_APUSERS), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield
    proc.terminate()


def apusers(caminho: str, corpo: dict | None = None) -> dict:
    """Controle da réplica do apusers: apusers("/_mock/estado"), apusers("/_mock/expirar", {...})."""
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(APUSERS + caminho, data=dados, method="POST" if dados is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"{}")
