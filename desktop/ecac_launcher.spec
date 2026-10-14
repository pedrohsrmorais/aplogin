# ecac_launcher.spec
import sys
from pathlib import Path
import customtkinter

ctk_path = Path(customtkinter.__file__).parent

a = Analysis(
    ["ecac_launcher.py"],
    pathex=[],
    binaries=[],
    datas=[
        (str(ctk_path), "customtkinter"),
    ],
    hiddenimports=[
        "customtkinter",
        "PIL",
        "PIL._tkinter_finder",
        "playwright",
        "playwright.sync_api",
        "websocket",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    name="ecac_launcher",
    debug=False,
    strip=False,
    upx=True,
    console=False,          # False = sem janela preta (só UI)
    icon=None,              # coloque "icone.ico" aqui se tiver
)