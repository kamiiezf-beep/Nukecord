# -*- mode: python ; coding: utf-8 -*-

import os

# tools/ is bundled because the Deploy tab imports tools/deploy.py at runtime
# and launches tools/nuke_fleet.py as a child process. The glob keeps the
# modules and leaves __pycache__ behind.
a = Analysis(
    ['gui.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('config.json', '.'),
        ('functions', 'functions'),
        ('bot_icon.ico', '.'),
        ('tools/*.py', 'tools'),
    ],
    hiddenimports=['discord', 'customtkinter', 'urllib3'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Nuked',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['bot_icon.ico'],
)
