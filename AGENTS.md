# QQ Group Summary 维护指南

后续直接在实验室 Linux 主机 `lab-server-jingxugu` 的项目根目录 `/home/jingxugu/qq-group-summary` 维护。该目录也是运行实例的工作目录。先读根目录 `README.md` 和 `design.md` 了解工作流与架构。用户后来明确的产品决定以本文和当前实现为准。

## 产品约定

- 每个网站账号通过自己的 NapCat 会话收取已订阅群的消息。用户在英文 WebUI 的 **Connect QQ** 扫码、按最近活动查找群、选择订阅群并指定摘要模式（Brief 或 Detailed）。新增用户功能时保留这条操作路径。
- Koishi 为未选中的群同步群信息与活动时间，仅转发选中群的消息正文。消息先落 SQLite，再由本地 Qwen 按群内话题归类，优先跟随 QQ 引用。明确收尾后等待 3 分钟，否则话题静默 20 分钟生成摘要。总结模型按账户设置选择。后续补充更新原条目，实质变化恢复未读。模型失败要保留待处理消息。
- 首页仅展示项目介绍。Summaries 栏目按群、已读状态和生成时的模式筛选。打开摘要后记录已读，原消息只查该账号数据库中同一 summary_batch_id 的记录。旧版没有模式字段的分节摘要归入 Detailed。邮件不再是投递渠道。

## 从哪里改

| 任务 | 入口 |
|---|---|
| QQ 扫码、群同步、消息转发 | `app/qq_login.py`、`koishi/src/runtime.ts`、`koishi/src/index.ts` |
| 消息过滤、持久化与数据库升级 | `app/ingestion/`、`app/storage/database.py` |
| 话题判定、每群自然语言偏好和摘要内容 | `prompts/{brief,detailed}.txt`、`app/summarizer/`、`config.example.yaml` 的 `topics` |
| 模型与定时任务 | `app/llm/`、`app/jobs/scheduler.py` |
| 摘要阅读、接口与英文界面 | `app/api.py`、`web/` |

公网账号由 `app/portal.py` 鉴权，`app/workspaces.py` 选择账号工作区，`app/account_models.py` 选择该账号的摘要模型并处理本地回退。可提交的模板是 `config.example.yaml` 和 `.env.example`。不要将实际配置、SQLite 数据、群消息、二维码、NapCat 登录态或凭据写入提交、测试样本和诊断输出。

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

如果 Koishi 依赖尚未安装，先执行 `npm --prefix koishi ci`。验证 SQLite 和摘要逻辑时使用测试数据库。

## 实验室实例

- SSH 别名为 `lab-server-jingxugu`，SSH 端口为 `2223`。工程目录为 `/home/jingxugu/qq-group-summary`。实验室的服务定义见 `deploy/lab/`；`deploy/linux/supervisor/` 是另一套部署方案。
- 后端由 systemd 的 `qq-group-summary` 管理，监听回环端口 `18765`。桥接由 `qq-summary-bridge` 管理，通过 `127.0.0.1:13001` 接收 OneBot 事件。NapCat 容器名为 `qq-summary-napcat`，管理端口是回环地址的 `6099`。
- 更新时保留服务器的 `.env`、`config.yaml`、`data/` 和 `napcat/`。数据库升级前做一致性备份。修改 Koishi 源码后重新构建并重启桥接；修改环境变量后重启读取它的服务。

用户从 [Folio](https://summary.jingxugu.com/) 登录。回环后端供门户和桥接使用。公网入口与原图故障排查见 [deploy/lab/README.md](deploy/lab/README.md)。

在服务器上做只读检查：

```sh
systemctl is-active qq-group-summary qq-summary-bridge
sudo docker inspect -f '{{.State.Status}}' qq-summary-napcat
curl -fsS http://127.0.0.1:18765/health/ready
```

端到端验收依次验证 **Connect QQ 能扫码 → 已登录并同步群列表 → 保存测试群 → 另一账号发的新消息出现在 Messages → Summarize now 生成摘要 → 网页按群和已读状态显示，可筛选并对照原文**。分别记录验证到哪一步，服务进程存活只能说明启动成功。调查扫码问题时检查 WebUI 凭据是否匹配；群消息断流时检查 OneBot 端口、token、小号和选群状态。分享日志前删去登录链接、账号与消息正文。

## 协作与交付

遵照用户约定，不自动使用 Superpowers。每完成一个大功能，单独询问是否提交。用户说“提交”即授权将该功能提交并推送 GitHub。提交前检查暂存差异，保留工作区内其他未提交功能，避免混入同一提交。
