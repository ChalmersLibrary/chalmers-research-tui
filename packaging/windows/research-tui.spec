# PyInstaller-spec för Windows-bygget. Körs från repots rot:
#   pyinstaller --noconfirm --clean packaging/windows/research-tui.spec
# Resultat: dist/research-tui/ (exe + bibliotek), som Inno Setup sedan paketerar.
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# Textual laddar widgets lättjefullt (textual.widgets.__getattr__) och Rich läser
# Unicode-tabeller dynamiskt, så PyInstaller hittar dem inte av sig själv.
hidden = collect_submodules("textual") + collect_submodules("rich")
datas = collect_data_files("textual")

a = Analysis(
    [os.path.join(SPECPATH, "entry.py")],
    pathex=[os.path.join(SPECPATH, "..", "..")],
    hiddenimports=hidden,
    datas=datas,
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="research-tui",
    console=True,  # terminalprogram: Windows 11 öppnar det i Windows Terminal
    upx=False,     # UPX-packade exe-filer flaggas oftare av antivirus
)
coll = COLLECT(exe, a.binaries, a.datas, name="research-tui", upx=False)
