# PyInstaller build for Windows:  pyinstaller --noconfirm TapoDesk.spec
from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("ontapo")  # TP-Link's CA bundle (mergedCA.pem)
datas += [("assets/tapodesk.ico", "assets"), ("assets/tapodesk.png", "assets")]

a = Analysis(
    ["tapodesk/__main__.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets"],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore",
              "PySide6.QtQuick3D", "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TapoDesk",
    icon="assets/tapodesk.ico",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="TapoDesk", upx=False)
