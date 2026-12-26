# TriPet 素材来源与许可声明

本文件适用于 TriPet v0.10.0 Beta 及后续公开仓库与官方发行包（`TriPet-Setup.exe`、`TriPet-Windows-x64.zip`、`TriPet-StarCat.zip`）。

TriPet 的程序源代码采用 [MIT 许可](LICENSE)；以下角色立绘、动画包与界面截图实行**代码与素材分离许可**，不纳入代码的 MIT 许可范围。

## 一、随仓库与发行包分发的资源

| 资源 | 路径 | 来源与权属 | 分发许可 |
| --- | --- | --- | --- |
| 白龙、鲸鱼默认立绘 | `src/tripet/assets/dragon.png`、`whale.png` | 本项目原创提示词生成，维护者持有项目分发权 | **CC BY-NC-ND 4.0**（允许随 TriPet 非商业原样分发与个人使用，禁止商业利用与未经授权的二次演绎） |
| Gemini 星猫立绘与内置 12 动作 WebP 包 | `src/tripet/assets/cat*.png`、`src/tripet/assets/starcat_pack/*` | 维护者确认拥有原画及衍生透明 WebP 动画的再分发授权 | **CC BY-NC-ND 4.0**（授权随 TriPet 源码仓库、安装包、便携包及独立星猫包分发） |
| 界面演示截图 | `docs/*.png` | 本项目使用虚拟演示数据渲染，不含真实账号、密钥或本机日志 | **CC BY-NC-ND 4.0**（随仓库文档分发） |
| 服务平台矢量图标 | `src/tripet/ui/icons.py`（代码绘制） | 项目原创抽象图形（括号、三角轨迹、水波），不含三家官方 PNG 标识 | **MIT**（随源码许可） |
| 启动自检格式测试小样 | `src/tripet/assets/sample.*`、`static.webp` | 本项目程序生成的极小像素测试样本 | **MIT**（随源码许可） |

## 二、不随仓库或发行包分发的外部资源

| 资源 | 处理方式 | 许可说明 |
| --- | --- | --- |
| 白龙增强版外部高清动作 | 仅支持用户在本机手动选择已有目录只读加载 | 归原项目及对应权利人所有，**不进入**源码仓库与任何发行包 |
| 鲸鱼女仆外部 `frameseq` 高清动作 | 仅支持用户在本机手动选择已有目录只读加载 | 归原项目及对应权利人所有，**不进入**源码仓库与任何发行包 |
| 用户自行导入的图片与自定义角色包 | 保存在用户本机 `%LOCALAPPDATA%\TriPet\characters` | 由导入者自行确保素材合规并独立管理 |

## English Summary

TriPet's source code is licensed under MIT (`LICENSE`). Built-in character illustrations (`dragon.png`, `whale.png`, `cat*.png`), the bundled StarCat WebP animation pack (`src/tripet/assets/starcat_pack/*`), and documentation screenshots (`docs/*.png`) are distributed separately under **CC BY-NC-ND 4.0** (Attribution-NonCommercial-NoDerivatives 4.0 International) with maintainer-confirmed redistribution rights for TriPet releases. Code-drawn neutral service icons and tiny programmatic format test samples follow the MIT code license. Optional third-party HD packs remain strictly local read-only and are never bundled or redistributed.
