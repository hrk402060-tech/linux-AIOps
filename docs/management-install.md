# 独立管理站离线安装与恢复

本包提供本地账号、权限、业务目录、登录与变更审计、平台设置、状态和备份。独立建库，不连接现有部署或外部资产。只在新的安装目录使用，不是原站升级包。主机要求 Linux x86_64、本机 Docker Engine 和 CLI、Python 3.11 或更高版本、root、可用的本地持久磁盘。单机镜像随包提供，无需联网拉取。为数据库、备份及第二套恢复卷预留空间。

## 首次安装

使用受信渠道单独核对压缩包的 SHA-256。以下命令从存放交付文件的受限目录执行，示例名称 `management-linux-amd64.tar.gz`。每步成功后再继续。

```bash
sha256sum -c management-linux-amd64.tar.gz.sha256
mkdir -m 700 ./management-bundle
tar -xzf management-linux-amd64.tar.gz -C ./management-bundle
instance=/opt/management-local
python3 -B ./management-bundle/scripts/management_install.py install --home "$instance" --bind 127.0.0.1 --port 18088 --api-replicas 2
tool="$instance/scripts/management_install.py"
python3 -B "$tool" status --home "$instance"
```

输出应为 `phase=ready`、`active=a`。默认入口只在服务器本机 `http://127.0.0.1:18088`，通过已批准的管理通道以同一地址访问。登录账户 `admin`，临时密码由服务器现场随机生成，仅管理员在受信终端查看 `$instance/initial-login.txt`。首次进入必须修改密码；验证能再次登录后由管理员移除该临时文件。安装器不覆盖已有目录，不绑定全部网卡。此 HTTP 入口不直接发布到公网。

安装目录为 0700。限制访问并分别保管 `private.json`、`state.json`、对应版本的离线包及存储卷。密钥丢失会导致加密文件无法复验。维护请使用已安装目录下的工具，避免在同一个实例并行运行。安装命令失败时保留失败状态供检查，勿在原路径再次覆盖。

`--api-replicas 2` 创建两个共享同一数据库和备份卷的管理服务，网关自动选择可用副本。读取可尝试另一副本，写入不重放；若页面未确认写入结果，请先核对实际记录。管理服务连接只读库时不通过健康检查。`status` 检查两个副本，单个副本故障时即使页面仍可访问也应修复。省略参数时沿用单副本安装。单机的网关、数据库与宿主机仍为单点。多节点交付另见 [高可用部署](management-ha.md)。

重建或迁移的独立离线命令和输入结构见 [跨集群业务迁移与隔离重建](continuity.md)。它们不在单机安装时自动执行。

已有独立管理站需要更换主机时，使用 [异机迁移](management-transfer.md) 迁入数据库及已登记的加密备份。目标目录应为空缺状态，请勿提前执行新装命令。

## 备份与回切

在维护窗口确认管理页面没有未完成的操作或数据作业。以下变量沿用上节。原生备份会短暂停止网关及管理 API，完成后重启。选择受保护、空间充足的存储，目标目录必须尚不存在，上级目录应已存在。

```bash
backup_dir=/var/backups/management-point-01
python3 -B "$tool" backup --home "$instance" --directory "$backup_dir"
```

成功后将输出的 `last_backup.manifest_sha256` 独立保存为 `digest`。原生归档包含账号和业务数据，必须使用受控加密存储。它不包含单独存储的应用备份文件、实例密钥或其他主机的数据。页面的加密备份及复验不能直接作为原生数据库恢复输入。

```bash
python3 -B "$tool" restore --home "$instance" --directory "$backup_dir" --manifest-sha256 "$digest"
python3 -B "$tool" status --home "$instance"
```

恢复在新的卷中进行，原库继续服务。检查 `pending` 和备份时间，把已核对的目标编号赋给 `pending`。切换后只会看到备份时的数据，备份之后的修改留在原库；不会双写或自动合并。确认维护窗口、选定恢复点并停止写入后执行：

```bash
python3 -B "$tool" activate --home "$instance" --confirm "$pending"
```

核对 `active`，重新登录核对关键记录。切换启动失败会尝试重新启动原服务。需切回时先保留新库上的必要修改，取状态中 `previous` 作为 `previous` 变量：

```bash
python3 -B "$tool" rollback --home "$instance" --confirm "$previous"
```

备份或切换意外中断且阶段为 `backing_up` 或 `switching` 时，核对已记录的 `active`。确认先前维护进程已结束，并确认恢复到该库后，执行 `python3 -B "$tool" recover --home "$instance" --confirm "$active"`，再查状态。切勿手改状态文件或删除旧卷。各实例的数据库单独维护，当前操作不提供多主机选主或数据自动合并。底层校验、目录权限和范围见 [备份说明](management-backup.md)。
