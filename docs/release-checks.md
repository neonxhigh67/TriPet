# TriPet v1.0.0 RC2 · 安装前核验

这是本地测试构建，**没有 Windows 代码签名**。遇到未知发布者或 [Microsoft Defender SmartScreen](https://learn.microsoft.com/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/) 警告时，先停止运行并核对来源。不要关闭安全防护。拿不到可信的摘要或两者不一致时不要运行。

在下载目录打开 PowerShell，执行以下命令。将结果与维护者从可信渠道提供的 SHA-256 逐字比对。同一下载页面上的摘要可发现传输损坏，单独使用无法证明发布者身份。

~~~powershell
Get-FileHash -Algorithm SHA256 -LiteralPath .\TriPet-Setup.exe
Get-Content -LiteralPath .\TriPet-Setup.sha256
Get-FileHash -Algorithm SHA256 -LiteralPath .\TriPet-Windows-x64.zip
Get-Content -LiteralPath .\TriPet-Windows-x64.sha256
Get-FileHash -Algorithm SHA256 -LiteralPath .\TriPet-StarCat.zip
Get-Content -LiteralPath .\TriPet-StarCat.sha256
~~~

1. 先备份 %LOCALAPPDATA%\TriPet，再从托盘正常退出旧版。运行锁仍存在时，先检查是否有其他实例。异常退出后可重新打开旧版再正常退出。
2. 安装版按用户安装，选择独立程序目录。默认不启用自启。相同安装目录升级会保留旧构建，先在副本上检查数据库与图像插件。便携版请完整解压，不要只复制 EXE。两种方式共用同一份个人数据。
3. 「设置 → 系统与诊断 → 启动与更新」可开关自启、手动检查更新。更新源留空时不会访问 GitHub。只使用维护者确认的仓库。检查最近 30 条发布，预发布版本需手动勾选。安装版保留旧构建，便携版转安装后原目录不变。成功后验证自启路径。
4. 故障时请从开始菜单打开「TriPet 恢复指南」。旧版目录在安装位置的 versions 下。升级前快照在 %LOCALAPPDATA%\TriPet\backups。使用兼容数据库的程序恢复，避免直接用 v0.9.1 或更早版本打开。恢复为手动操作，回退前保留当前数据副本。
5. 卸载默认保留数据。确认彻底删除会清除个人目录内的本地备份和角色。系统凭据、环境变量、外部素材原目录不随程序删除。

## English

Unsigned release candidate. Keep Windows protection enabled. Verify the SHA-256 hashes above against trusted, independently obtained values. Stop if the source is uncertain or hashes differ. Back up your profile and exit the tray app before installing. Use a separate install folder, or extract the entire portable archive. Both editions share the current user profile. Check for updates manually in Settings → System & Diagnostics → Startup & Updates. Only enter a trusted public GitHub repository. The previous build and database snapshots are kept for manual recovery. See Recovery.txt before reverting. Uninstall keeps data by default.
