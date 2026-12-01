# 实验室账号与模型

用户从 [Folio](https://summary.jingxugu.com/) 或实验室局域网 HTTPS 入口登录。网站支持直接注册。所有者继续使用原工作区，其他用户使用自己的账号和 QQ 登录态。

新账号第一次打开 Summaries 时创建空数据库，第一次打开 Connect QQ 时启动它自己的 NapCat 和 Koishi。使用对应用户的手机 QQ 扫码并选择群。不同账号的群配置、摘要、模型设置和登录态分别保存。Account 页面支持修改用户名、显示名称、密码和管理恢复码；修改密码后旧会话失效。

在 **Account → Summary model** 选择 Local Qwen 或填写兼容 Chat Completions 的公开 HTTPS API base URL、模型名和 API key。切换或更新从下一次生成生效。更换地址需要重填密钥。**Test saved model** 仅发送固定测试文本。Local Qwen 通过本机 New API 平台 `http://127.0.0.1:3001/v1` 使用 `qwen3.8-27b`。所有者可在 **Local Qwen access** 配置 New API 中名为 `qq_group_summary` 的项目令牌。GPU 被科研作业抢占时，模型暂不可用，待总结的消息保留。

## 实例维护

- `folio-portal.service` 提供 HTTPS 账号入口，`qq-summary-lan.service` 负责旧 HTTP 地址跳转。原后端由 `qq-group-summary.service` 和 `folio-owner.conf` drop-in 管理。
- `folio-provision.socket` 仅允许服务用户连接，激活 root 所有的 `/usr/local/libexec/folio-provision.py`。它通过固定镜像、回环端口和命名卷启动 `folio-qq-N`，启用 `folio-workspace@N` 与 `folio-bridge@N`。数字 N 来自登录会话绑定的账号。网页进程不持有 Docker socket。
- 私有状态包括 `data/accounts/`、原实例的 `data/`、`napcat/`、各 `folio-qq-N-config` 与 `folio-qq-N-session` 卷。备份 SQLite 时使用一致性快照。恢复加密配置还需要对应的 `encryption.key`，恢复 TLS 还需要私钥。不要提交这些文件。

截图在各自工作区内取回并使用 CPU 识别中英文文字。实验室系统依赖为 `tesseract-ocr`、`tesseract-ocr-eng`、`tesseract-ocr-chi-sim` 和 util-linux 的 `prlimit`。识别文字与原消息一同到期清理。话题模型可结合前一张配图判断同一人两分钟内紧接着发的文字是否在评论图片；摘要模型会收到识别文字。
