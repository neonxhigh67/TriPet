# TriPet v0.10.0 Beta · 发行说明与许可

TriPet 是独立的第三方桌面工具，与 OpenAI、Google、DeepSeek 无隶属或赞助关系。产品名称仅用于在本机标识对应兼容服务，相关商标与图形权利归各自权利人所有。
交互功能参考 [Wunsch2048/codex-bailong-desktop-pet](https://github.com/Wunsch2048/codex-bailong-desktop-pet)，TriPet 独立编写，不包含该项目的代码、角色或动画包。

## 代码与素材

本项目程序源代码采用 MIT 许可，见 [LICENSE](LICENSE)。内置的三位角色立绘（GPT 白龙娘、Gemini 星猫娘、DeepSeek 鲸鱼女仆）、三套内置 24 动作透明 WebP 动作包与文档截图基于 [CrossPet](https://github.com/lokicorvus/crosspet/tree/43eaeffad8463bcdb19f186603ac87cd35975e2a/characters) 适配，采用单独的 **CC BY-NC-SA 4.0**（署名-非商业性使用-相同方式共享）素材许可，不纳入代码的 MIT 许可范围，完整署名与改动说明见 [ASSETS.md](ASSETS.md) 及 [third_party/CrossPet/LICENSE.md](third_party/CrossPet/LICENSE.md)。自定义导入的图片与角色包由导入者自行管理。第三方依赖保持各自的许可。

## 可选本地动画

TriPet 可在本地播放已安装的白龙增强版和 dsh-pet-standalone-webm-chat 角色资源。相关素材归各自权利人所有，按原提供方的使用说明管理。TriPet 不随包分发这些动作，也不对其另行授权。

## 运行时

Windows 便携版使用 PyInstaller 的目录模式及未修改的动态 Qt 库。Qt、PySide6 Essentials 和 Shiboken6 使用 LGPLv3 选项。请参阅 third_party/Qt 中的许可证、third_party/inventory.json 及 [Qt for Python 组件说明](https://doc.qt.io/qtforpython-6/licenses.html)。依赖清单核对范围为当前平台的 Python 运行依赖及 PyInstaller 引导程序，原生库的嵌入组件另作发布审查。可在保留兼容 ABI 的前提下替换 _internal/PySide6 和 _internal/shiboken6 中对应库，允许为调试这些库的修改而进行逆向工程。

- Qt 6.11.3 源代码索引 https://download.qt.io/archive/qt/6.11/6.11.3/submodules/
- Qt for Python / Shiboken 源代码 https://code.qt.io/cgit/pyside/pyside-setup.git/?h=v6.11.3
- Python、PyInstaller、pywin32、HTTPX 等第三方许可随便携包附在 third_party 目录。PyInstaller 的 bootloader 适用其许可附带的例外。
- 用户单独安装的 Codex 和 Antigravity CLI 未随包分发。

素材归属与许可详见 [ASSETS.md](ASSETS.md)。本版 Beta 尚未进行 Windows 代码签名。正式公开发布前请继续核对第三方库清单、对应源码提供方式、二进制签名策略与干净 Windows 10/11 虚拟机验收结果。
