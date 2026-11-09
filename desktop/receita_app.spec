# PyInstaller — gera o receita_app (.exe no Windows). Use o build_exe.bat, ou:
#     cd desktop
#     pyinstaller --noconfirm receita_app.spec
#
# A configuração vai DENTRO do executável (lida do desktop/.env no build):
#   API_URL, API_SECRET e o hash SHA-256 do SECRET_LOGIN (a senha de entrada do app).
#   Sem desktop/.env, embute só API_URL=http://192.168.1.100:3068.
# Um .env ao lado do .exe (ou variáveis de ambiente) sobrescreve o que foi embutido.
import os
from pathlib import Path

import customtkinter

AQUI     = Path(SPECPATH)
EMBUTIDO = Path(workpath) / "config_embutida.env"

import hashlib

config = {"API_URL": "http://192.168.1.100:3068"}
env_build = AQUI / ".env"
if env_build.exists():
    for linha in env_build.read_text(encoding="utf-8-sig").splitlines():
        linha = linha.strip()
        if linha and not linha.startswith("#") and "=" in linha:
            chave, valor = linha.split("=", 1)
            chave, valor = chave.strip().upper(), valor.strip().strip('"').strip("'")
            if chave in ("API_URL", "API_SECRET", "SECRET_LOGIN") and valor:
                config[chave] = valor
# O secret de entrada vai para o .exe só como hash (SHA-256), nunca em texto
if config.get("SECRET_LOGIN"):
    config["SECRET_LOGIN_SHA256"] = hashlib.sha256(config.pop("SECRET_LOGIN").encode()).hexdigest()
EMBUTIDO.parent.mkdir(parents=True, exist_ok=True)
EMBUTIDO.write_text("".join(f"{k}={v}\n" for k, v in config.items()), encoding="utf-8")
print(f"[receita_app.spec] embutindo API_URL={config['API_URL']} | "
      f"API_SECRET {'embutido' if config.get('API_SECRET') else 'NÃO embutido'} | "
      f"SECRET_LOGIN {'embutido (hash)' if config.get('SECRET_LOGIN_SHA256') else 'NÃO embutido: o app fica bloqueado'}")

a = Analysis(
    [str(AQUI / "receita_app.py")],
    datas=[
        (str(Path(customtkinter.__file__).parent), "customtkinter"),
        (str(EMBUTIDO), "."),
    ],
    hiddenimports=["customtkinter", "PIL", "PIL._tkinter_finder", "websocket"],
)
pyz = PYZ(a.pure, a.zipped_data)
exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas,
    name="receita_app",
    debug=False,
    strip=False,
    upx=True,
    console=False,          # só a janela, sem terminal preto
)
