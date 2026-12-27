# 公开发布前的人工审查

Beta 构建流水线只有仓库读取权限，不会创建 Release、签名、推送或公开上传源码。手动触发时仅保留七天的审核附件。维护者逐项记录独立复核结果后再决定是否发布。

- [x] **公开仓历史隐私清理**：保留本地完整研发历史，通过 [scripts/export_public.py](../scripts/export_public.py) 从零敏感工作树导出公开仓库快照（采用 GitHub noreply 提交身份，排除 `AGENTS.md`、内部开发计划、旧 RC 报告与生成提示词），并实测 `scripts/audit_release.py --history` 为 **0 命中**。
- [x] **素材授权复核**：[ASSETS.md](../ASSETS.md) 与 [third_party/CrossPet/LICENSE.md](../third_party/CrossPet/LICENSE.md) 已完整声明三位内置角色立绘及三套 24 动作透明 WebP 动作包改编自 CrossPet，采用 **CC BY-NC-SA 4.0**（与 MIT 源码许可分离）；外部白龙/鲸鱼高清包保持仅本机读取；第三方运行依赖由 `third_party/inventory.json` 自动核对。
- [ ] 核实 Windows Actions 实际执行结果及干净 Windows 10、11 全流程记录。在无本地素材、无 CLI 的环境验证安装、引导、真实登录自启、升级、恢复、保留与清除两种卸载、重装。
- [ ] 校对 EXE、ZIP、校验文件与版本标签。公开提交通道使用审核过的公共仓库。按 [GitHub Releases API](https://docs.github.com/en/rest/releases/releases) 提供对应标签、版本说明、TriPet-Setup.exe 与 TriPet-Setup.sha256。预发布勾选 prerelease。Beta 示例标签为 v0.10.0-beta.1。
- [ ] 首版未签名。发布页必须附[校验命令与 SmartScreen 说明](release-checks.md)和可信摘要。评估 [SignPath Foundation](https://signpath.org/) 的开源项目申请，在代码与素材确认可公开且满足条件后再申请。签名后重新计算发布件的校验值并复核。当前未申请证书，未上传任何程序。
- [ ] 维护者明确批准后，由有发布权限的人员单独完成公开操作。
