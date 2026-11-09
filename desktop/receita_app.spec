# PyInstaller — gera o receita_app (.exe no Windows). Use o build_exe.bat, ou:
#     cd desktop
#     pyinstaller --noconfirm receita_app.spec
#
# A configuração da API vai DENTRO do executável:
#   - desktop/.env existe → API_URL e API_SECRET dele são embutidos
#   - não existe          → embute só API_URL=http://192.168.1.100:3068 (o app pede o secret no 1º uso)
# Um .env ao lado do .exe (ou variáveis de ambiente) sobrescreve o que foi embutido.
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
            if chave.strip() in ("API_URL", "API_SECRET") and valor.strip():
                config[chave.strip()] = valor.strip().strip('"').strip("'")
EMBUTIDO.parent.mkdir(parents=True, exist_ok=True)
EMBUTIDO.write_text("".join(f"{k}={v}\n" for k, v in config.items()), encoding="utf-8")
print(f"[receita_app.spec] embutindo API_URL={config['API_URL']} | "
      f"API_SECRET {'embutido' if config.get('API_SECRET') else 'NÃO embutido (o app pede no 1º uso)'}")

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
