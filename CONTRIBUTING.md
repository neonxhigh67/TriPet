# 贡献与构建

使用 Windows x64、PowerShell 7、uv、Python 3.12 和 Inno Setup 6。请在干净工作目录构建，使用可信来源的编译器。提交前检查测试数据，不提交个人配置、外部高清素材、安装包和密钥。

~~~powershell
uv sync --python 3.12 --locked --group art
./scripts/test.ps1
./scripts/build.ps1 -Versioned
.venv/Scripts/python scripts/bundle.py --versioned
$version = .venv/Scripts/python -c "import sys;sys.path.insert(0,'src');from tripet import __version__;print(__version__)"
.venv/Scripts/python scripts/smoke_setup.py "dist/TriPet-v$version-Windows-x64.zip"
.venv/Scripts/python scripts/validate_pack.py "dist/TriPet-v$version-StarCat.zip"
$iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6/ISCC.exe'
.venv/Scripts/python scripts/smoke_installer.py --iscc $iscc
.venv/Scripts/python scripts/release.py --iscc $iscc
~~~

如需从源码启动，请先退出托盘实例，设置环境变量 PYTHONPATH 为 src，再运行 .venv/Scripts/python -m tripet.main。开发版与安装版默认共用用户数据。自动化测试要用临时用户目录和模拟服务。需要真实余额时，单独为 smoke_setup.py 指定 --deepseek。

发行脚本只接受已通过文件清单检查的构建目录。测试安装器使用临时目录、独立注册表子键与专用快捷方式。不要将测试编译参数用于分发。CI 仅在手动运行时留存审核附件。正式发布前必须进行[人工审查](docs/release-gate.md)，严禁将包含历史敏感记录或授权待定素材的仓库直接设为公开。

提交修改时请附复现步骤、回归测试、影响范围以及必要的脱敏截图。涉及持久化的变动需说明迁移、失败保护与回退路径。安全问题按照 [SECURITY.md](SECURITY.md) 私下报告。
