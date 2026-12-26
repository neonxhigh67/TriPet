# TriPet 隐私说明

桌宠将偏好、任务记录、聊天、手账、用量、角色和备份保存在当前用户的 %LOCALAPPDATA%\TriPet。数据库与本机备份含个人数据，应限制访问。凭据使用环境变量或 Windows 凭据管理器。偏好导出不包含密钥。

- 启用平台功能后，TriPet 读取获准的本机日志或调用对应 CLI 和服务查询额度。使用云端聊天时，会向所选模型服务发送对话与该功能所需的上下文。可在首次引导跳过连接，在设置中管理日志读取、保存期限和清理。
- 只有点击检查更新才会访问所选 GitHub 公共仓库。请求携带程序版本，网络服务可见连接 IP。确认下载后从 GitHub 获取安装包和校验文件。不会为检查更新上传账号、任务、聊天、诊断或密钥。
- 诊断报告需用户主动导出与分享，分享前请自行检查。卸载默认保留本地数据，选择清除会删除本地备份和导入包。外部素材原目录、系统凭据、环境变量和平台登录独立管理。详见 Recovery.txt。

## Privacy summary

Settings, activity, messages, usage, artwork and backups stay in the current Windows profile. Keep backups private. Platform connections and cloud chat send requests to the selected services. Control logging and retention in Settings. Update checks contact your chosen public GitHub repository only on request, sending the app version and exposing the connection IP. Downloading requires confirmation. Review diagnostics before sharing. Uninstall retains data by default. Manage Windows credentials and environment variables separately.
