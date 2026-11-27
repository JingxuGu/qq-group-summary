# QQ Group Summary 维护指南

后续直接在实验室 Linux 主机 `lab-server-jingxugu` 的项目根目录 `/home/jingxugu/qq-group-summary` 维护。该目录也是运行实例的工作目录。先读根目录 `design.md` 了解业务目标。用户后来明确的产品决定以本文和当前实现为准。

## 产品约定

- 使用一个 QQ 小号通过 NapCat 的电脑端会话收消息。用户在英文 WebUI 的 **Connect QQ** 扫码、按最近活动查找群、选择订阅群并指定群类型。新增用户功能时保留这条操作路径。
- Koishi 为未选中的群同步群信息与活动时间，仅转发选中群的消息正文。消息先落 SQLite，再按群生成阶段摘要。模型失败要保留待处理消息，投递成功后才推进日报游标。
- 用户在 **Delivery** 明确勾选默认未选中的同意框后才启用邮件订阅。保留同意记录、确认邮件和退订入口。日报默认每天 22:30（UTC+8），以实例配置及数据库中的订阅时间为准。

## 从哪里改

| 任务 | 入口 |
|---|---|
| QQ 扫码、群同步、消息转发 | `app/qq_login.py`、`koishi/src/runtime.ts`、`koishi/src/index.ts` |
| 消息过滤、持久化与数据库升级 | `app/ingestion/`、`app/storage/database.py` |
| 三类群的摘要内容与触发条件 | `prompts/{course,academic,casual}.txt`、`app/summarizer/`、`config.example.yaml` 的 `summary_policy` |
| 模型、日报、定时任务与邮件投递 | `app/llm/`、`app/digest/`、`app/jobs/scheduler.py`、`app/mail/` |
| 订阅同意、接口与英文界面 | `app/subscription.py`、`app/api.py`、`web/` |

摘要使用 Token Link 的 OpenAI 兼容接口，当前配置模型为 `deepseek-v4.1-flash-1017`。模型和地址放在 `config.yaml`，密钥通过 `TOKEN_LINK_API_KEY` 从同目录的 `.env` 读取。Mailjet 凭据也在 `.env`。可提交的模板是 `config.example.yaml` 和 `.env.example`。不要将实际配置、SQLite 数据、群消息、二维码、NapCat 登录态或凭据写入提交、测试样本和诊断输出。

## 开发与验证

在服务器项目根目录运行以下检查。首次运行 pytest 如缺少测试依赖，先在独立测试环境安装 `.[test]`。

```sh
.venv/bin/python -m pytest
export PATH="$PWD/tools/node/bin:$PATH"
node --check web/assets/app.js
(cd koishi && node ../tools/npm/bin/npm-cli.js run check)
```

如需在 Windows 上复现，从仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -m pytest
node --check web/assets/app.js
npm --prefix koishi run check
npm --prefix koishi run build
```

如果 Koishi 依赖尚未安装，先执行 `npm --prefix koishi ci`。验证 SQLite、摘要或投递逻辑时用测试数据库和测试邮件发送器。生产环境的 `send-digest` 会触发真实投递。

## 实验室实例

- SSH 别名为 `lab-server-jingxugu`，SSH 端口为 `2223`。工程目录为 `/home/jingxugu/qq-group-summary`。实验室的服务定义见 `deploy/lab/`；`deploy/linux/supervisor/` 是另一套部署方案。
- 后端由 systemd 的 `qq-group-summary` 管理，监听回环端口 `18765`。桥接由 `qq-summary-bridge` 管理，通过 `127.0.0.1:13001` 接收 OneBot 事件。NapCat 容器名为 `qq-summary-napcat`，管理端口是回环地址的 `6099`。
- 更新时保留服务器的 `.env`、`config.yaml`、`data/` 和 `napcat/`。数据库升级前做一致性备份。修改 Koishi 源码后重新构建并重启桥接；修改环境变量后重启读取它的服务。

从开发机打开 SSH 隧道，然后访问 `http://127.0.0.1:18765/ui`：

```sh
ssh -L 18765:127.0.0.1:18765 lab-server-jingxugu
```

在服务器上做只读检查：

```sh
systemctl is-active qq-group-summary qq-summary-bridge
sudo docker inspect -f '{{.State.Status}}' qq-summary-napcat
curl -fsS http://127.0.0.1:18765/health/ready
```

端到端验收依次验证 **Connect QQ 能扫码 → 已登录并同步群列表 → 保存测试群 → 另一账号发的新消息出现在 Messages → Summarize now 生成摘要 → 已同意订阅的邮箱收到邮件**。分别记录验证到哪一步，服务进程存活只能说明启动成功。调查扫码问题时检查 WebUI 凭据是否匹配；群消息断流时检查 OneBot 端口、token、小号和选群状态。分享日志前删去登录链接、账号与消息正文。

## 协作与交付

遵照用户约定，不自动使用 Superpowers。每完成一个大功能，单独询问是否提交。用户说“提交”即授权将该功能提交并推送 GitHub。提交前检查暂存差异，保留工作区内其他未提交功能，避免混入同一提交。
