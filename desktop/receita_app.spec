# PyInstaller: pyinstaller desktop/receita_app.spec
# Gera dist/receita_app.exe. Coloque o config.json na mesma pasta do .exe.
from pathlib import Path
import customtkinter

ctk_path = Path(customtkinter.__file__).parent

a = Analysis(
    ["receita_app.py"],
    datas=[(str(ctk_path), "customtkinter")],
    hiddenimports=["customtkinter", "PIL", "PIL._tkinter_finder", "websocket"],
)
pyz = PYZ(a.pure, a.zipped_data)
exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas,
    name="receita_app",
    debug=False,
    strip=False,
    upx=True,
    console=False,
)
