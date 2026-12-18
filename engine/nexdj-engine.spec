# PyInstaller spec for the NexDJ engine (one-folder build, started by the desktop shell).
# Build with: python scripts/build_engine.py
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hidden = (
    collect_submodules("librosa")
    + collect_submodules("uvicorn")
    + collect_submodules("nexdj")
    + ["sklearn.neighbors._partition_nodes", "sklearn.utils._typedefs", "pyloudnorm", "multipart"]
)
datas = collect_data_files("librosa", include_py_files=False) + collect_data_files("lazy_loader")

a = Analysis(
    ["server.py"],
    pathex=["."],
    hiddenimports=hidden,
    datas=datas,
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "PyInstaller", "pip", "setuptools"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="nexdj-engine", console=True,
          upx=False, icon=None)
coll = COLLECT(exe, a.binaries, a.datas, name="nexdj-engine", upx=False)
