# PyInstaller — gera o receita_app (.exe no Windows). Use o build_exe.bat, ou:
#     cd desktop
#     pyinstaller --noconfirm receita_app.spec
#
# Vai DENTRO do executável só o endereço da API (API_URL do desktop/.env; padrão 192.168.1.100:3068).
# Nenhum segredo vai no .exe: a pessoa entra com o e-mail e a senha do login central (apusers).
# Um .env ao lado do .exe (ou a variável de ambiente API_URL) sobrescreve o que foi embutido.
import os
from pathlib import Path

import customtkinter

AQUI     = Path(SPECPATH)
EMBUTIDO = Path(workpath) / "config_embutida.env"

config = {"API_URL": "http://192.168.1.100:3068"}
env_build = AQUI / ".env"
if env_build.exists():
    for linha in env_build.read_text(encoding="utf-8-sig").splitlines():
        linha = linha.strip()
        if linha and not linha.startswith("#") and "=" in linha:
            chave, valor = linha.split("=", 1)
            chave, valor = chave.strip().upper(), valor.strip().strip('"').strip("'")
            if chave == "API_URL" and valor:
                config[chave] = valor
            elif chave in ("API_SECRET", "SECRET_LOGIN") and valor:
                print(f"[receita_app.spec] AVISO: {chave} no desktop/.env é ignorado (o app não carrega mais segredos)")
EMBUTIDO.parent.mkdir(parents=True, exist_ok=True)
EMBUTIDO.write_text("".join(f"{k}={v}\n" for k, v in config.items()), encoding="utf-8")
print(f"[receita_app.spec] embutindo só API_URL={config['API_URL']} (entrada pelo login central)")

a = Analysis(
    [str(AQUI / "receita_app.py")],
    datas=[
        (str(Path(customtkinter.__file__).parent), "customtkinter"),
        (str(EMBUTIDO), "."),
    ],
    hiddenimports=["customtkinter", "PIL", "PIL._tkinter_finder", "websocket", "chrome_local", "login_automatico"],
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
