# 实验室部署与维护

公网请求从 Cloudflare Tunnel 到达 Folio 的 HTTPS 门户，再由门户按网站会话转发到对应工作区。用户可直接在[账号页面](https://summary.jingxugu.com/login)登录或注册。

| 组件 | 当前实验室配置 |
|---|---|
| 公网入口 | `summary.jingxugu.com`，通过 `jingxugu-api` 隧道发布 |
| 网站门户 | `folio-portal.service`，源站 `https://10.48.9.41:18766` |
| 源站信任 | 隧道通过 `/etc/folio/portal-ca.pem` 校验源站证书。更新源站证书时同步更新此文件 |
| 所有者工作区 | `qq-group-summary.service`，回环端口 18765 |
| 其他用户 | 由 `folio-provision.socket` 按需创建工作区和 QQ 桥接，详见[账号配置](ACCOUNTS.md) |

## 更新现有实例

项目目录为 `/home/jingxugu/qq-group-summary`。先对 SQLite 做一致性备份，并保留本机配置、账号加密密钥和 QQ 登录卷。运行 Python 测试和 Koishi 类型检查后，按改动范围更新门户、工作区或桥接服务。改动 Koishi 时先重新构建，再重启使用该代码的桥接实例。服务定义位于本目录，开发检查命令见[维护指南](../../AGENTS.md)。

## 验证与排障

```sh
systemctl is-active folio-portal qq-group-summary qq-summary-bridge new-api-cloudflared
curl --cacert /etc/folio/portal-ca.pem -fsS -o /dev/null https://10.48.9.41:18766/login
curl -sS -o /dev/null -w '%{http_code}\n' https://summary.jingxugu.com/login
curl -sS -o /dev/null -w '%{http_code}\n' https://summary.jingxugu.com/api/v1/summaries
```

公网登录页应返回 200，匿名摘要请求应返回 401。登录后用测试群验证扫码、订阅、接收消息和生成摘要。

仅原图返回 502 时，先检查对应账号在 **Connect QQ** 的实际登录状态。原图按需从 QQ 获取，容器运行正常时 QQ 会话仍可能离线。整个站点无法打开时，分别检查门户、隧道以及源站证书。
