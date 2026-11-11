"""Ambiente comum dos testes (definido antes de qualquer import do app)."""
import os
import tempfile

os.environ.setdefault("API_SECRET", "teste")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="receita-api-"))
os.environ.setdefault("URL_AUTORIZACOES", "http://127.0.0.1:8765/servico/autorizacoes/minhas-autorizacoes")
os.environ.setdefault("KEEPALIVE_INTERVALO_S", "0")
os.environ.setdefault("NAV_TIMEOUT_S", "15")
# Interface web: senha de entrada (SECRET_LOGIN)
os.environ.setdefault("SECRET_LOGIN", "senha-web")
