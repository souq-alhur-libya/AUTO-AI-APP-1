# PyInstaller spec for the Windows desktop companion. Build on Windows.
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules('uvicorn') + ['app.main', 'app.desktop']
a = Analysis(
    ['app/desktop.py'], pathex=['.'], binaries=[], datas=[('app/ui', 'app/ui')],
    hiddenimports=hidden, hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['pytest'], noarchive=False, optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [], name='AUTO-AI-APP',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=True,
    console=False, disable_windowed_traceback=False, argv_emulation=False,
    target_arch=None, codesign_identity=None, entitlements_file=None,
)
