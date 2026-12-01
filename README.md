# Folio · QQ Group Summary

Folio 把已订阅的 QQ 群聊按话题整理成网页摘要。打开一条摘要，左侧阅读讨论要点，右侧对照 QQ 原消息、头像和配图。[打开 Folio](https://summary.jingxugu.com/)

## 开始使用

1. [注册网站账号](https://summary.jingxugu.com/register)并登录。进入 **Connect QQ**，用自己的手机 QQ 扫码，在群列表中订阅要总结的群。
2. 为每个群选择 **Brief** 或 **Detailed**。有明确结论的话题默认等待 3 分钟，其他话题静默 20 分钟后生成摘要。后续讨论可以追加到同一条摘要。
3. 在 **Summaries** 按群和模式筛选，展开未读或已读列表。打开条目后可以追问、定位引用的原文，也可以在同一对话框中告诉模型以后应如何总结这个群。
4. 在 **Account** 修改个人信息、密码和恢复码，或设置摘要模型。可以使用站点提供的本地 Qwen，也可以填写自己的兼容 API。自定义 API 生成摘要失败时会尝试本地模型，页面会标记回退来源。本地模型也不可用时会显示错误并保留待处理消息。

每个网站账号独立连接 QQ 并保存自己的订阅、原文和摘要。群截图通过本地中英文 OCR 提取文字；分类时会结合紧随图片的同人短评。点开原图时会通过当前 QQ 会话取回，QQ 离线时请到 **Connect QQ** 重新扫码。已总结的原消息默认保留 14 天。

公网多用户部署和运维见[实验室部署说明](deploy/lab/README.md)及[账号与工作区说明](deploy/lab/ACCOUNTS.md)。下面的 Windows 启动步骤适用于本地单工作区。

## Windows 首次启动

要求 Python 3.11+、Node.js 20+、Windows 版 QQ、NapCat 和 Koishi。

1. 在 PowerShell 中运行：

   ```powershell
   .\scripts\windows\start.ps1
   ```

2. 打开 `http://127.0.0.1:8765/ui`。首次运行会自动生成 `config.yaml` 和带随机入口 Token 的 `.env`。
3. 在 `config.yaml` 配置模型，在 `.env` 填写模型和 QQ 接入所需凭据。
4. 用户在 WebUI 中连接自己的 QQ；系统会同步全部群组，并按连接后观测到的最近消息时间排序。用户选择需要总结的群并分别选择 Brief 或 Detailed。
5. 打开 Summaries 查看阶段摘要，在 Messages 中搜索原消息。
6. 另开 PowerShell 检查服务：

   ```powershell
   .\scripts\windows\health.ps1
   ```

## Koishi 与真实 QQ

`koishi/` 是只读转发插件。先在该目录执行 `npm install` 和 `npm run build`，再把这个本地插件加入你的 Koishi 项目。插件配置中：

- `endpoint` 使用 `http://127.0.0.1:8765/api/v1/messages`；
- `token` 必须与 Python `.env` 的 `MESSAGE_INGEST_TOKEN` 完全一致；
- `retries` 默认 3。

插件连接成功后会自动同步 QQ 群列表。它只为未订阅群上报群名、群号和最新活动时间；只有用户在 WebUI 中选中的群才会转发并保存消息内容。

在 NapCat WebUI 中启用 OneBot 11 WebSocket 服务，并让 Koishi 的 OneBot 适配器连接它。NapCat、QQ 和 Koishi 的版本需要彼此兼容；升级 QQ 或 NapCat 前先备份登录态和配置，并在测试群验证。

## 管理命令

使用项目虚拟环境的 Python 执行：

```powershell
python -m app.cli --config config.yaml init-db
python -m app.cli --config config.yaml summarize --force
python -m app.cli --config config.yaml cleanup
```

`summarize --force` 会立即处理待总结的话题，跳过静默等待。

## 测试

```powershell
python -m pip install -e ".[test]"
python -m pytest
```

Koishi 插件检查：

```powershell
cd koishi
npm install
npm run check
```

## Debian ARM64 chroot 迁移

Python 业务代码没有 Windows 专用依赖。设备完成 root 和 Debian ARM64 chroot 后：

1. 安装 Python 3.11+、Node.js LTS、SQLite、Git、supervisor 和 NapCat 官方 Linux ARM64 运行包。
2. 把项目复制到 `/opt/qq-group-summary`，运行 `sh deploy/linux/install-app.sh`。
3. 把 Koishi 主项目放到 `/opt/koishi`，安装并启用本仓库的转发插件。
4. 先在终端分别验证 NapCat、Koishi、`python -m app.main`，确认 QQ 登录态可复用。
5. 复制 `deploy/linux/supervisor/*.conf` 到 `/etc/supervisor/conf.d/`；NapCat 的启动命令以当时官方 ARM64 安装包实际生成的命令为准，验证后再加入 supervisor，不能猜测安装路径。
6. 执行 `supervisorctl reread`、`supervisorctl update`，再重启手机验证 chroot 与三个服务自动恢复。
7. 测试屏幕关闭 12 小时的 Wi-Fi/QQ 保活，最后连续运行 72 小时，记录掉线、温度、内存、磁盘和网页摘要结果。

`deploy/linux/logrotate/qq-group-summary` 可安装到 `/etc/logrotate.d/qq-group-summary`。SQLite、`config.yaml`、Prompt 和 `.env` 需要备份；`.env` 权限应设为 600，SSH 不允许 root 密码直接登录。
