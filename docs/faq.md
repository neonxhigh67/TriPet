# TriPet 常见问题

### 双击没有窗口，或安装器提示正在运行

先在托盘查看已运行的桌宠。退出后等后台任务结束。异常断电留下锁时，重新启动原版再正常退出。不要在任务管理器中批量结束 Codex、agy 或其他同名进程。

### 无法查询额度

在「设置 → 系统与诊断 → 一键诊断」查看当前平台。Codex、Antigravity 分别检查本机 CLI 和登录状态，DeepSeek 检查所选凭据。没有连接时可跳过引导，使用本地互动。

### 为什么升级后仍启动旧版

关闭旧版，手动打开想保留的版本，在「启动与更新」检查路径是否指向其他程序并确认切换。启动项仅影响当前 Windows 用户。卸载只清理由本安装位置拥有的自启项。

### 更新源为空、无法下载或校验失败

本地 Beta 没有预设公开仓库。请勿猜测更新源。确认仓库维护者、发布渠道和网络，校验失败时保留原程序。只支持公开 Releases，未配置私有仓库授权。仅有 Git 标签或没有安装包及对应摘要时不能自动下载安装。

### 升级后打不开，如何恢复

查看[恢复指南](../installer/Recovery.txt)，备份现有数据后打开上一个兼容的程序。备份目录在 %LOCALAPPDATA%\TriPet\backups。若选了彻底卸载，个人目录中的快照也会删除。

### Can I use TriPet without cloud accounts?

Yes. Skip the provider setup and use local interactions. If the app appears missing, check the tray. Only one instance can use the profile at a time. Leave the update source blank if no trusted repository has been provided. For rollback, follow [Recovery.txt](../installer/Recovery.txt).
