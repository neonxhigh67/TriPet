# TriPet · 三位桌面伙伴

[English](README_EN.md) · [安装与校验](docs/release-checks.md) · [更新记录](CHANGELOG.md) · [常见问题](docs/faq.md) · [Beta 2 验收记录](docs/v0.10.0-beta.md)

在 Windows 桌面查看 Codex、Antigravity 和 DeepSeek 的额度、任务和用量。选择白龙娘、星猫娘或鲸鱼女仆，也可以同时显示三只。未连接平台时仍可使用本地互动。

![三宠与额度胶囊，示例数据](docs/preview.png)

## 快速使用

当前开发版为 **v0.10.0 Beta 2**，上个稳定版为 **v0.9.5**（见 [更新记录](CHANGELOG.md)）。Beta 是未签名测试包，安装前请[核对 SHA-256](docs/release-checks.md)。

1. 已有桌宠时，先在「设置 → 系统与诊断」创建备份，再从托盘退出。
2. 运行 TriPet-Setup.exe，选择目录与快捷方式。也可完整解压 TriPet-Windows-x64.zip 并运行 TriPet\TriPet.exe。
3. 首次启动按引导选择平台，或跳过连接。打开「设置 → 账号与连接」可随时调整。点击角色上方额度条打开面板，右键角色查看任务中心或启用多宠。

## 启动、更新与恢复

进入「设置 → 系统与诊断 → 启动与更新」。移动便携目录后手动启动一次，若旧目录仍在，请确认要切换的自启版本。检查更新前先核实 GitHub 仓库。更新源默认留空，只有点击按钮才会联网。升级前会备份设置与数据库，旧程序可通过开始菜单的恢复指南找回。

![启动与更新窗口](docs/beta-update.png)

两种版本共用 %LOCALAPPDATA%\TriPet。卸载默认保留个人数据，清除前请将备份复制到其他目录。三位内置角色（各含 24 动作透明 WebP 动画包）基于 CrossPet 适配并采用 CC BY-NC-SA 4.0 单独许可（见 [ASSETS.md](ASSETS.md)），其他外部高清动作仍支持在本机只读挂载。TriPet 是独立第三方工具，与各 AI 平台无隶属关系。

[功能手册](docs/guide-v0.9.5.md) · [动作包制作](docs/packs.md) · [隐私说明](PRIVACY.md) · [安全反馈](SECURITY.md) · [构建与贡献](CONTRIBUTING.md) · [素材许可](ASSETS.md) · [第三方许可](NOTICE.md) · [功能对照](docs/roadmap.md)
