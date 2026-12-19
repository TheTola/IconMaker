# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from runpy import run_path


a = Analysis(
    ['IconMakerMaster.py'],
    pathex=[],
    binaries=[],
    datas=[('assets', 'assets')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# Qt6Core needs the Windows ICU exports, not a PATH-provided ICU DLL.
a.binaries = [entry for entry in a.binaries if entry[0].lower() != 'icuuc.dll']
# Keep alternate paintings in the workspace. Ship only the pairs used by the renderer.
worlds = run_path(str(Path(SPECPATH) / 'PlanetSkies.py'))['WORLDS']
day_skies = {f'sky-{world.landscape}-{period}.png' for world in worlds for period in ('midday', 'evening')}
a.datas = [entry for entry in a.datas
           if not (Path(entry[0]).as_posix().startswith('assets/sky-')
                   and entry[0].endswith(('-midday.png', '-evening.png')))
           or Path(entry[0]).name in day_skies]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='IconMaker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='IconMaker.versioninfo',
    icon=['assets\\icocoin.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='IconMaker',
)
