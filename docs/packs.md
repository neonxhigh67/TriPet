# TriPet 动作包管理与开放角色制作规范（`tripet.pack.v1`）

本文档说明 TriPet 的角色动作包管理方式以及面向创作者的开放角色制作规范。`tripet.pack.v1` 保持向后兼容，旧版只包含 `schema`、`name`、`clips`、`actions` 的动作包无需修改即可继续使用。

## 一、动作包管理中心（v0.9.5）

在主面板「换宠」或「设置 → 动画管理」中可以完成全部角色与资源管理：

- **统一列表与信息**：同时展示三位内置伙伴（GPT、Gemini、DeepSeek）与所有已导入角色，标明来源（内置动作包 / 本地目录 / 已导入 / 内置立绘）、动作数量、版本号、磁盘占用与 SHA-256 指纹。
- **单动作动态预览**：在「换宠」和「动画管理」中均可点击「预览」打开独立单动作预览窗，在不切换桌面当前角色的前提下浏览任意动作；关闭预览窗时立即停止定时器并释放解码资源。
- **拖放导入与智能识别**：支持直接拖放 `.zip` 动作包、`.png`/`.gif`/`.webp` 图像或本地文件夹。拖放或选择本地文件夹时会自动识别为 GPT（白龙增强版）、DeepSeek（鲸鱼女仆 `frameseq`）、Gemini（星猫动作包）或通用 `tripet.pack.v1` 自定义角色包。
- **SHA-256 完整性校验**：导入时校验可选 `checksums` 并自动记录已安装文件的 SHA-256；随时可在「动画管理」点击「校验」复核文件可读性与哈希一致性。
- **更新、恢复内置与卸载**：
  - 已导入角色支持「更新」。更换素材时保留原有安装 ID、角色排序与待机轮播编排。
  - 已导入角色支持「卸载」，自动回切桌面与副宠引用后清理本地目录及失效编排键；
  - 内置角色支持一键恢复默认（Gemini 恢复内置动作包或切换立绘；GPT / DeepSeek 支持自动查找本地或恢复内置立绘）。
- **异常资源隔离与缓存清理**：清单损坏或待机帧不可读的已导入目录会自动隔离显示在「异常资源隔离」区，不拖垮主程序，可一键重新导入或清理；「清理缓存」可释放临时帧缓存（LZ4）、内存循环、缩略图缓存及残留临时目录。

### 更新失败时如何恢复

更新前会校验新素材。替换失败时程序尝试还原旧包。如果还原也失败，请保留提示中的 `%LOCALAPPDATA%\TriPet\tripet-recovery-<安装 ID>-<随机编号>`。该目录不参加缓存清理。退出桌宠并备份数据后，若 `characters\<安装 ID>` 为空缺，可将恢复目录复制回该位置。若已有同名目录，先保留两个副本，检查素材后再决定用哪份。

校验时会对照安装时记录和当前清单。如果二者冲突，请从可信来源重新导入。SHA-256 能帮助发现文件变化，不能证明素材来源或使用授权。清单中的 `checksums` 仅填写动作实际引用的文件。删除异常包前请确认本地已备份，移除操作会删除该安装目录下的全部文件。

## 二、`tripet.pack.v1` 开放规范

### 目录与 ZIP 结构

把 `manifest.json` 和对应的 `.webp` 动作文件放在 ZIP 根目录或同一子目录内（单层子目录即可）。标准模板见 [pack-template/manifest.json](pack-template/manifest.json)。

```json
{
  "schema": "tripet.pack.v1",
  "version": "1.0.0",
  "name": "绒球",
  "author": "Creator",
  "license": "CC-BY-4.0",
  "clips": [
    {
      "id": "idle",
      "name": "日常待机",
      "category": "待机与互动",
      "file": "idle.webp",
      "fps": 24
    },
    {
      "id": "typing",
      "name": "专注打字",
      "category": "任务",
      "dir": "work",
      "frames": 24,
      "fps": 24
    },
    {
      "id": "thinking",
      "name": "托腮思考",
      "category": "任务",
      "file": "thinking.webp",
      "enter": "thinking-in.webp",
      "leave": "thinking-out.webp",
      "fps": 24
    }
  ],
  "actions": {
    "idle": ["idle"],
    "thinking": ["thinking"],
    "working": ["typing"],
    "happy": ["idle"],
    "touch": ["idle"]
  },
  "checksums": {
    "idle.webp": "<64 位小写 SHA-256>"
  }
}
```

### 字段说明

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `schema` | 是 | 固定为 `"tripet.pack.v1"` |
| `name` | 建议 | 角色显示名称（最长保留 24 字符；重名时自动追加 `✦`） |
| `version` | 可选 | 动作包版本号，例如 `"1.0.0"`（最长 32 字符） |
| `author` | 可选 | 作者署名（最长 64 字符） |
| `license` | 可选 | 素材许可说明，例如 `"CC-BY-4.0"`（最长 120 字符） |
| `clips` | 是 | 动作数组（1–256 项），`id` 唯一，**必须包含 `id == "idle"`** |
| `clips[].file` | 二选一 | 相对路径动态 WebP（须为包内 `.webp` 文件） |
| `clips[].dir` | 二选一 | 相对路径序列帧目录，配合 `frames`（1–600）与 `fps`（1–60），目录内须含连续编号静态 WebP：`f_0001.webp` … `f_NNNN.webp` |
| `clips[].enter` / `leave` | 可选 | 进场与收尾过渡 WebP（仅用于 `file` 动图，单段不超过 30 帧） |
| `clips[].name` / `category` | 可选 | 图鉴与右键菜单显示名称及分类（默认分类 `待机与互动`） |
| `actions` | 可选 | 任务/互动状态到动作 ID 列表的映射；多个候选随机选取 |
| `checksums` | 可选 | 包内相对路径到 64 位十六进制 SHA-256 的映射；导入和校验时自动核对 |

### 标准动作 ID 与自动回退表

| 状态键 | 触发场景 | 缺失时自动回退顺序 |
| --- | --- | --- |
| `idle` | 默认待机（必填） | — |
| `started` | 收到新任务 | `working` → `happy` → `idle` |
| `thinking` | AI 思考 | 同名 clip → `idle` |
| `working` | 执行命令、运行工具 | 同名 clip → `idle` |
| `editing` | 编辑代码或文件 | `working` → `thinking` → `idle` |
| `replying` | 输出回复 | `thinking` → `working` → `idle` |
| `reading` | 阅读项目或文件 | `thinking` → `working` → `idle` |
| `searching` | 检索代码或网页 | `working` → `thinking` → `idle` |
| `compacting` | 压缩上下文 | `thinking` → `working` → `idle` |
| `delegating` | 委派子任务 | `working` → `thinking` → `idle` |
| `waiting` | 等待用户审批/输入 | `warning` → `thinking` → `idle` |
| `error` | 任务异常或报错 | `warning` → `idle` |
| `warning` | 额度偏低或警告提醒 | 同名 clip → `idle` |
| `happy` | 任务完成 | 同名 clip → `idle` |
| `touch` | 单击摸头互动 | 同名 clip → `idle` |
| `drag` | 拖拽桌宠 | 同名 clip → `idle` |
| `landing` | 拖拽落地（可选单次） | 无（直接回待机） |
| `sleep` | 长时间空闲或休眠 | 同名 clip → `idle` |
| `quota` / `balance` | 查看额度 / 余额反馈 | 同名 clip → `idle` |
| `music` | 本机媒体播放联动 | `happy` → `idle` |
| `random` | 待机期间随机日常动作 | 不触发，保持 `idle` |

### 透明 WebP 编码建议与安全上限

- **推荐画布**：透明背景 RGBA，方形 `512 × 512`（主宠常用显示高度约 175–262 px，512 px 可兼顾 150%–200% DPI 清晰度）。
- **推荐帧率与循环**：动态 WebP 建议 `24 fps`（帧时长 41–42 ms）、循环次数 `0`（无限循环），尽量使用无混合全帧覆盖（`dispose` / 整帧替换）以获得更低的流式解码 CPU 占用。
- **单帧画质**：推荐有损 WebP `quality=85–90` + `alpha_quality=95`（或小尺寸无损），避免过大单文件导致解码延迟。
- **硬性安全限制**：
  - ZIP 压缩包 ≤ `256 MiB`，解压总大小 ≤ `512 MiB`，文件总数 ≤ `6000`；
  - 单文件 ≤ `80 MiB`，单段动画 ≤ `600` 帧，总解码像素预算 ≤ `1.2 × 10^9`；
  - 包内**仅允许** `manifest.json` 与 `.webp`，严禁包含脚本、可执行文件、绝对路径、`..` 越界或符号链接。

### 本地校验与打包工具

使用 [scripts/validate_pack.py](../scripts/validate_pack.py) 可在导入或发布前完成全量校验、生成 SHA-256 与打包：

```powershell
# 1. 创建最小模板
uv run --locked python scripts/validate_pack.py --init my-pet --name "我的伙伴"

# 2. 校验目录或 ZIP（包含清单结构、帧解码、像素预算、回退提示与 SHA-256）
uv run --locked python scripts/validate_pack.py my-pet

# 3. 自动计算并写入 manifest.json 的 checksums
uv run --locked python scripts/validate_pack.py my-pet --write-checksums

# 4. 校验并导出干净的 .zip 与 .sha256
uv run --locked python scripts/validate_pack.py my-pet --pack MyPet.zip
```

## 三、三位默认角色与外部动作包

- **GPT（白龙娘）/ Gemini（星猫娘）/ DeepSeek（鲸鱼女仆）**：三位均内置基于 CrossPet 适配的 24 动作透明 WebP 动作包（`src/tripet/assets/dragon_pack`、`starcat_pack`、`whale_pack`，带 `version` 与 27 项 SHA-256 校验清单，按 CC BY-NC-SA 4.0 许可），无外部依赖即可开箱运行；同时仍优先支持本机外部白龙、鲸鱼或 `%LOCALAPPDATA%\TriPet\packs\starcat` 高清目录覆盖。
- **GPT（白龙娘）与 DeepSeek（鲸鱼女仆）**：内置默认立绘，同时保留本机外部高清目录只读适配（不随程序分发第三方素材）。用户可在「设置 → 动画管理」随时通过「识别本地目录」绑定本机目录，或一键「恢复内置立绘」。

## 四、桌面偏好与播放说明

- **贴边收纳**：拖到左右屏幕边缘后收起为标签，收纳期间自动停止动画播放以节省 CPU，额度和任务监控继续运行。
- **全屏让位**：前台应用覆盖桌宠所在屏幕时自动暂停渲染与自动查询，退出后平稳恢复。
- **缓存策略**：主宠与副宠按当前 DPI 缓存循环帧并限定临时 LZ4 文件上限（192 MiB，随机日常 64 MiB），可在「设置 → 动画管理」随时一键释放。
