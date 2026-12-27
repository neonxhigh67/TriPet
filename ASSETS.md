# TriPet 素材来源与许可声明

本文件适用于 TriPet v0.10.0 Beta 及后续公开仓库与官方发行包（`TriPet-Setup.exe`、`TriPet-Windows-x64.zip`、`TriPet-StarCat.zip`）。

TriPet 的程序源代码采用 [MIT 许可](LICENSE)；内置的三位角色立绘与透明 WebP 动作包采用**代码与素材分离许可**，遵循上游 **[CC BY-NC-SA 4.0（署名-非商业性使用-相同方式共享 4.0 国际）](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans)**，不纳入代码的 MIT 许可范围。

## 一、随仓库与发行包分发的资源

| 资源 | 路径 | 来源、原作者与改动说明 | 分发许可 |
| --- | --- | --- | --- |
| **GPT（白龙娘）**立绘与内置 24 动作包 | `src/tripet/assets/dragon.png`、`src/tripet/assets/dragon_pack/*` | 原画改编自 [CrossPet](https://github.com/lokicorvus/crosspet/tree/43eaeffad8463bcdb19f186603ac87cd35975e2a/characters/gpt)（作者 `lokicorvus` and CrossPet contributors；「御姐白龙」设定：B 站 **ZipZipPipe**）。TriPet 离线适配其网页姿态与 `MOTION` 缓动为 `tripet.pack.v1` 透明 WebP 动作包与过渡帧。 | **CC BY-NC-SA 4.0**（须署名、非商业使用、衍生素材以相同方式共享；完整上游许可见 [third_party/CrossPet/LICENSE.md](third_party/CrossPet/LICENSE.md)） |
| **Gemini（星猫娘）**立绘与内置 24 动作包 | `src/tripet/assets/cat*.png`、`src/tripet/assets/starcat_pack/*` | 原画改编自 [CrossPet](https://github.com/lokicorvus/crosspet/tree/43eaeffad8463bcdb19f186603ac87cd35975e2a/characters/gemini)（作者 `lokicorvus` and CrossPet contributors；社区 Gemini 娘设定）。TriPet 离线适配其网页姿态与 `MOTION` 缓动为 `tripet.pack.v1` 透明 WebP 动作包与过渡帧。 | **CC BY-NC-SA 4.0**（须署名、非商业使用、衍生素材以相同方式共享） |
| **DeepSeek（鲸鱼女仆）**立绘与内置 24 动作包 | `src/tripet/assets/whale.png`、`src/tripet/assets/whale_pack/*` | 原画改编自 [CrossPet](https://github.com/lokicorvus/crosspet/tree/43eaeffad8463bcdb19f186603ac87cd35975e2a/characters/deepseek)（作者 `lokicorvus` and CrossPet contributors；原型「溟月」：**上善无形**，2025-06，CC BY-NC-SA 4.0；深蓝女仆鲸鱼娘设定：B 站 **ZipZipPipe**）。TriPet 离线适配其网页姿态与 `MOTION` 缓动为 `tripet.pack.v1` 透明 WebP 动作包与过渡帧。 | **CC BY-NC-SA 4.0**（须署名、非商业使用、衍生素材以相同方式共享） |
| 界面演示截图 | `docs/*.png` | 本项目使用虚拟演示数据渲染，不含真实账号、密钥或本机日志 | **CC BY-NC-SA 4.0**（随仓库文档分发） |
| 服务平台矢量图标 | `src/tripet/ui/icons.py`（代码绘制） | 项目原创抽象图形（括号、三角轨迹、水波），不含三家官方 PNG 标识 | **MIT**（随源码许可） |
| 启动自检格式测试小样 | `src/tripet/assets/sample.*`、`static.webp` | 本项目程序生成的极小像素测试样本 | **MIT**（随源码许可） |

可复现离线构建脚本见 [scripts/build_crosspet_packs.py](scripts/build_crosspet_packs.py)（锁定上游提交 `43eaeffad8463bcdb19f186603ac87cd35975e2a`）。如原作者对使用或署名方式有任何异议，请提 Issue，我们将第一时间修改或移除。

## 二、不随仓库或发行包分发的外部资源

| 资源 | 处理方式 | 许可说明 |
| --- | --- | --- |
| 白龙增强版外部高清动作 | 仅支持用户在本机手动选择已有目录只读加载 | 归原项目及对应权利人所有，**不进入**源码仓库与任何发行包 |
| 鲸鱼女仆外部 `frameseq` 高清动作 | 仅支持用户在本机手动选择已有目录只读加载 | 归原项目及对应权利人所有，**不进入**源码仓库与任何发行包 |
| 用户自行导入的图片与自定义角色包 | 保存在用户本机 `%LOCALAPPDATA%\TriPet\characters` | 由导入者自行确保素材合规并独立管理 |

## English Summary

TriPet's source code is licensed under MIT (`LICENSE`). All three built-in character illustrations and bundled 24-action animated WebP packs (`dragon.png`, `dragon_pack/*`, `cat*.png`, `starcat_pack/*`, `whale.png`, `whale_pack/*`) are adapted from [CrossPet](https://github.com/lokicorvus/crosspet/tree/43eaeffad8463bcdb19f186603ac87cd35975e2a/characters) (by `lokicorvus` and CrossPet contributors, with community character designs credited to **ZipZipPipe** and **上善无形** as documented in [third_party/CrossPet/LICENSE.md](third_party/CrossPet/LICENSE.md)). TriPet converts CrossPet's transparent pose assets and `MOTION` timings offline into `tripet.pack.v1` animated WebP loops and transition bridges. These derived character assets and documentation screenshots are licensed separately under **CC BY-NC-SA 4.0** (Attribution-NonCommercial-ShareAlike 4.0 International). Code-drawn neutral service icons and tiny programmatic format test samples follow the MIT code license. Optional third-party local HD packs remain strictly read-only on the user's machine and are never bundled or redistributed.
