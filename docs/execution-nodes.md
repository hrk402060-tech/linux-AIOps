# 独立 Linux 执行节点

入口：**自动化任务 → 执行节点**。适用于一个或多个独立的 Linux 主机。节点主动访问管理端，无需入站端口、平台数据库、SSH 账号或容器管理权限。新任务使用独立队列，不接手旧版扫描、补丁更新或集群写入任务。

管理员可在本页打开“受信任务记录”。独立的[受信工作进程](control-workers.md)负责已有扫描任务的授权范围和报告核验，以及多机补丁的预检和分批变更。普通节点不能领取这类任务。

## 部署

1. 在平台以管理员账号登录，填写节点名称和节点池，点“登记节点”。名称全局唯一，支持英文字母、数字、下划线和短横线，以字母或数字开头。相同职责的节点可使用相同池名，例如 `east`。每个进程只用自己的凭据；一次性显示后通过受信渠道交给该节点管理员，点击“已保存凭据”。
2. 节点使用 Linux 和 Python 3.11 或更新版本，不需要安装第三方 Python 包。准备一个普通服务账号，例如 `opsnode`。从完整源码仓库安装脚本。下面命令由节点管理员从源码根目录运行，先确认服务账号存在，且目标路径未被其他应用使用。

```bash
id opsnode
install -d -o opsnode -g opsnode -m 0700 /etc/linux-ops-node
install -o root -g root -m 0755 scripts/execution_node.py /usr/local/bin/linux-ops-node
sudo -u opsnode python3 -I -B -c 'import getpass,os,pathlib; os.umask(0o077); p=pathlib.Path("/etc/linux-ops-node/token"); f=p.open("x"); f.write(getpass.getpass("节点凭据：").strip()); f.close()'
```

3. 在 `/etc/linux-ops-node/node.json` 填写配置，文件所有者为 `opsnode`，权限 `0600`。将 URL 替换为**节点可访问、证书受信的 HTTPS 站点来源**，不加路径、查询串、末尾斜线或凭据。使用私有 CA 时添加 `"ca": "/etc/linux-ops-node/ca.crt"`；仅在同机回环测试时接受 `http://127.0.0.1:端口`。不跟随代理或重定向。

```json
{
  "url": "https://ops.example.org",
  "token_file": "/etc/linux-ops-node/token",
  "services": {"web": "nginx.service"},
  "archives": {}
}
```

不检查服务时 `services` 用 `{}`。归档任务在 `archives` 中填写由运维批准的本地普通文件及独立 SHA-256，例如 `"daily":{"path":"/srv/archive/daily.dump","sha256":"这里替换为独立核验的64位小写十六进制摘要"}`。每类最多 32 个别名，节点管理员只授予这些文件的只读权限。相同节点池使用相同含义的别名。不要将业务密钥、路径或命令作为任务参数。

4. 先测试，再使用服务管理器托管。`--check` 只检查本机配置，`--once` 连接平台并领取至多一条任务。运行后在页面刷新节点，确认心跳和可用别名。

```bash
chown opsnode:opsnode /etc/linux-ops-node/node.json
chmod 0600 /etc/linux-ops-node/node.json
sudo -u opsnode /usr/bin/python3 -I -B /usr/local/bin/linux-ops-node --config /etc/linux-ops-node/node.json --check
sudo -u opsnode /usr/bin/python3 -I -B /usr/local/bin/linux-ops-node --config /etc/linux-ops-node/node.json --once
install -o root -g root -m 0644 deploy/linux-ops-node.service /etc/systemd/system/linux-ops-node.service
systemctl daemon-reload
systemctl enable --now linux-ops-node.service
systemctl is-active linux-ops-node.service
```

## 派发与核对

业务节点还可在 `node.json` 顶层加入以下两项，检查配置并重启节点服务，等新心跳上报别名。同池同名别名须对应同一项业务。

```json
{
  "businesses": {"orders": "/run/orders/health.sock"},
  "batches": {"billing": {"path": "/var/lib/opsnode/billing.json", "max_age_seconds": 3600}}
}
```

- **业务健康**：只连接节点本机登记的 Unix 套接字，服务只提供无副作用的 `GET /health`，Host 为 `localhost`。授予节点账号连接权限。返回 2xx 通过，其余状态失败，结果记录状态码与耗时，不读取业务正文。
- **业务批次**：业务完成后原子发布一份仅含 `{"status":"ok","finished_at":"2027-01-02T08:00:00Z"}` 的 JSON，时间换为实际带时区完成时间，状态仅 `ok` 或 `failed`。文件由 root 或节点账号持有，权限 0600，节点需可读。最多接受 604800 秒的有效期；过期、失败、格式错误或未来时间均不通过。在[流程编排](automation-workflows.md)中可将两种业务任务设为后续步骤的前置检查。

- **主机资源**：选择节点或同池任一节点，读取执行机内存、根分区使用率、一分钟平均负载。此结果独立于服务器资产的定时监控。
- **服务状态**：选择节点已上报的服务别名，只读查询本机 systemd。非 `active` 为未通过。
- **归档校验**：复读节点本地已批准的文件，返回是否一致和字节数。拒绝链接、非普通文件与读取期间变化；这不是数据库还原演练。

查看任务状态、接单节点和执行次数。节点空闲时每 10 秒轮询；60 秒内有心跳视为在线。每节点一次只能领取一项。长任务每 15 秒续租，本机校验最多约 15 分钟。活动任务上限 256，登记节点上限 128。60 秒租约失效后，下次轮询释放旧任务；池任务可由同池的其他合格节点接手，指定节点的任务只交给该节点。最多领取 3 次，排队与执行总时限 1 小时，超时状态由节点轮询结算。多次执行只读检查是可能的，但只有有效租约可提交结果。

“取消”撤销结果提交资格，不强制结束主机上已经开始的系统调用。轮换立即撤销旧凭据并释放已领取任务，节点需更新凭据文件并重启。停用时取消该节点专属任务，池任务可接管。节点返回 401/403 时退出；网络中断不自动重放未确认的结果。先核对平台任务状态，再决定是否新建。停用节点后执行 `systemctl disable --now linux-ops-node.service` 即可停止本机进程。
