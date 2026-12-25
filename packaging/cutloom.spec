# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH).parent
src_pkg = root / "src" / "cutloom"

datas = [
    (str(src_pkg / "web_dist"), "cutloom/web_dist"),
    (str(src_pkg / "demo_assets"), "cutloom/demo_assets"),
]
datas += collect_data_files("skimage", includes=["**/*.txt", "**/*.npy", "**/*.csv"])
datas += collect_data_files("ezdxf", includes=["**/*.json", "**/*.xml", "**/*.dxf"])
datas += collect_data_files("resvg_py")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "multipart",
    "python_multipart",
    "skimage.color",
    "skimage.draw",
    "skimage.filters",
    "skimage.measure",
    "skimage.morphology",
    "skimage.feature",
    "scipy.ndimage",
    "shapely",
    "shapely.geometry",
    "shapely.ops",
    "shapely.affinity",
    "resvg_py",
    "pyembroidery",
    "ezdxf",
    "fontTools",
    "fontTools.ttLib",
    "svgpathtools",
    "lxml.etree",
    "lxml._elementpath",
]
hiddenimports += collect_submodules("cutloom")

a = Analysis(
    [str(root / "packaging" / "desktop_entry.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["torch", "torchvision", "transformers", "accelerate", "huggingface_hub", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CutLoom",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="CutLoom",
)
