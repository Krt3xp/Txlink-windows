# -*- mode: python ; coding: utf-8 -*-

import os

project_root = os.path.dirname(SPECPATH)
entrypoint = os.path.join(project_root, "src", "taxlink_nfse", "windows_installer.py")

payload_files = [
    (os.path.join(project_root, "dist", "taxlink-nfse.exe"), "payload/dist"),
    (os.path.join(project_root, "dist", "taxlink-nfse-service.exe"), "payload/dist"),
    (os.path.join(project_root, "scripts", "install-task.ps1"), "payload/scripts"),
    (os.path.join(project_root, "scripts", "uninstall-task.ps1"), "payload/scripts"),
    (os.path.join(project_root, "scripts", "monitor.ps1"), "payload/scripts"),
    (
        os.path.join(project_root, "scripts", "create-nf-importada-mysql.sql"),
        "payload/scripts",
    ),
    (os.path.join(project_root, "Abrir-Monitor.cmd"), "payload"),
    (os.path.join(project_root, "config.example.toml"), "payload"),
    (os.path.join(project_root, "README.md"), "payload"),
]

a = Analysis(
    [entrypoint],
    pathex=[os.path.join(project_root, "src")],
    binaries=[],
    datas=payload_files,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TxLink-NFSe-Setup",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
)
