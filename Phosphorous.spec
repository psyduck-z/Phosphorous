# PyInstaller spec - build with:  pyinstaller --noconfirm Phosphorous.spec
from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("rapidocr_onnxruntime")  # OCR models + config.yaml
datas += [("phosphorous/assets", "phosphorous/assets")]

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=["pystray._win32", "PIL._tkinter_finder"],
    excludes=["matplotlib", "pandas", "scipy", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Phosphorous",
    console=False,
    icon="phosphorous/assets/logo.ico",
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Phosphorous")
