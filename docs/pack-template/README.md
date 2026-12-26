# TriPet 开放角色包制作模板（`tripet.pack.v1`）

本目录提供最小可用的角色动作包清单模板，详细协议与编码规范见 [packs.md](../packs.md)。

## 快速开始

1. 使用内置脚手架生成新角色目录：

```powershell
uv run --locked python scripts/validate_pack.py --init my-pet --name "我的伙伴"
```

2. 将透明背景的动画 WebP（或序列帧目录 `f_0001.webp` …）放入目录中，至少包含 `idle`。
3. 校验动作包并写入 SHA-256 校验清单：

```powershell
uv run --locked python scripts/validate_pack.py my-pet --write-checksums
```

4. 打包为可分发、可直接拖入 TriPet 导入的 `.zip`（附带 `.sha256`）：

```powershell
uv run --locked python scripts/validate_pack.py my-pet --pack dist-my-pet.zip
```

5. 在 TriPet 的「换宠」或「设置 → 动画管理」中直接拖放 `.zip` 或本地目录即可完成导入与单动作预览。
