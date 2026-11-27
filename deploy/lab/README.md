# lab-server-jingxugu 部署

在服务器准备一个新的 /home/jingxugu/qq-group-summary 目录，归运行服务的普通用户所有。部署当前工作区的 app、web、prompts、deploy、pyproject.toml、.env.example、config.example.yaml 和 koishi 的 src、package*.json、tsconfig.json。不要复制 Windows 的 .env、config.yaml、数据库或 QQ 登录目录。

安装 Python 3.11+（含 venv）、Node 22、npm 和 Supervisor 后，以服务用户在该目录执行：

```sh
QQ_GROUP_SUMMARY_APP_DIR="$PWD" sh deploy/linux/install-app.sh
(cd koishi && npm ci && npm run build)
```

在生成的 .env 中填写 TOKEN_LINK_API_KEY、MAILJET_API_KEY、MAILJET_SECRET_KEY 和小号的 QQ_ACCOUNT_ID。用 openssl rand -hex 32 生成 MESSAGE_INGEST_TOKEN 替换模板值。在服务器的 NapCat 中登录已加入目标群的小号，启用监听 127.0.0.1:3001 的 Universal 正向 WebSocket，将其 token 填入 ONEBOT_ACCESS_TOKEN。按需填写 NAPCAT_WEBUI_TOKEN。模型名取自服务商截图，可在 config.yaml 中按实际可用模型修改。

确认 NapCat 在线后，将 deploy/linux/supervisor 下的两个配置装入本机 Supervisor 的 include 目录，在两个 program 段中设置 user 为上述服务用户，再运行 supervisorctl reread 和 supervisorctl update。两个进程均应显示 RUNNING。

从自己的电脑运行 ssh -L 8765:127.0.0.1:8765 lab-server-jingxugu，打开 http://127.0.0.1:8765/ui，选择群及类型并保存。在 Delivery 填写收件邮箱、勾选订阅并保存。检查确认邮件，再用一条新群消息测试立即总结。默认每天 22:30（UTC+8）发送有新内容的日报。使用本地转发时，邮件中的本机退订链接也需要打开隧道。若已有可用的 HTTPS 服务入口，在 app.public_base_url 设置其地址。
