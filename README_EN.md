# TriPet for Windows x64

[简体中文](README.md) · [Release checks](docs/release-checks.md) · [Privacy](PRIVACY.md)

Monitor Codex and Antigravity quota windows, DeepSeek balances and task activity with three desktop companions. Use one pet or display all three. Local interactions work without an account. The current interface is in Chinese.

![Three companions with sample data](docs/preview.png)

## Quick start

The current development build is **v0.10.0 Beta 2**. The last stable tag is v0.9.5. This Beta is unsigned and for local testing. [Verify its SHA-256](docs/release-checks.md) before use.

1. Back up your profile in 设置 → 系统与诊断 and quit the old app from the tray.
2. Run TriPet-Setup.exe or extract the entire TriPet-Windows-x64.zip archive and launch TriPet\TriPet.exe.
3. Follow the wizard or skip account setup. Click the quota bar to open the panel. Right-click a pet for task history and multi-pet mode.

## Updates and recovery

Use 设置 → 系统与诊断 → 启动与更新 to configure sign-in startup and check for updates manually. The source is blank until you enter a trusted public GitHub repository. Confirm downloads and installation separately. The installer checks a copy of the database and retains the previous build. See [Recovery.txt](installer/Recovery.txt) for manual rollback.

Both editions use %LOCALAPPDATA%\TriPet. Uninstallation retains data by default. Move backups elsewhere before choosing permanent deletion. Manage credentials separately in Windows Credential Manager.

TriPet is independent of the AI providers. Built-in character artwork and bundled 24-action packs for all three companions are adapted from CrossPet and licensed separately under CC BY-NC-SA 4.0 ([ASSETS.md](ASSETS.md)). [FAQ](docs/faq.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Licenses](NOTICE.md)
