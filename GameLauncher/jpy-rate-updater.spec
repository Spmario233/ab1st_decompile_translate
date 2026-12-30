# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['jpy-rate-updater.py'],
    pathex=['.'],
    binaries=[],
    datas=[
		(
			"icon.png",
			"."
		),
        (
			"jpyrate.ico",
			"."
		),
        (
			"yunoseek.png",
			"."
		),
	],
    hiddenimports=[
        "engine_config",
        "music_player",
        "siglus_dbs",
        "xinput_gamepad",
        "PIL",
        "PIL.ImageTk",
        "pygame",
        "pygame.mixer",
        "mutagen",
        "mutagen.mp3",
        "mutagen.id3",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["siglus_ssu"],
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
    name='JPYRateUpdater',
    icon='jpyrate.ico',
    version='version-rate-update.txt',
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
)
