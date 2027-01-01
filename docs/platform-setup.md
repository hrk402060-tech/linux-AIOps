# 综合站离线新装

适用于全新部署。应用采用原综合站 `cf889a5` 的前后端和迁移，运行依赖随镜像交付。Linux amd64、Python 3.11+、Docker Engine、本地 Unix 套接字和 Compose v2（支持 `up --wait`）。使用管理员身份，预留镜像、数据库、备份与恢复所需磁盘。旧站升级、独立管理站及持久卷迁移均为独立流程。

1. 使用交付方单独提供的 SHA-256 校验安装包；在仅管理员可写的目录解包。
2. 可在电脑端直接打开本包的 `setup.html`，选择单机或多机，生成对应命令。无需联网，不在向导里输入密码。
3. 在应用主机的解包目录执行。`--check` 核对本地文件和输入，不连接 Docker 或数据库，不建立安装目录。正式命令还会检查引擎和端口。使用全新路径，切勿在已有站点中解包。

```bash
sha256sum -c platform-linux-amd64.tar.gz.sha256
mkdir -m 700 platform-bundle
tar -xzf platform-linux-amd64.tar.gz -C platform-bundle
cd platform-bundle
```

## 单机

```bash
python3 -B scripts/platform_setup.py single --home /opt/ops-new --bind 127.0.0.1 --port 18163 --check
python3 -B scripts/platform_setup.py single --home /opt/ops-new --bind 127.0.0.1 --port 18163
```

在同一台主机创建独立项目、前端、后端、PostgreSQL 16、数据库卷与文件卷。数据库不映射宿主机端口。默认单机后端在内部网络中，离线站不提供外部连接。单机不承担宿主机故障接管。

## 多机

应用主机运行前端和一份后端，数据库在独立 PostgreSQL 16 服务。数据库由数据库管理员准备，适用于已有稳定读写入口的环境。此方式不自动创建数据库集群、自动选主或多份任务调度器。

准备新的空数据库和仅拥有该数据库的登录角色，非超级用户，无建库、建角色、复制、绕过行策略和额外角色权限。清空其他会话。由管理员独立核对库名、所有者和 `pg_database.oid`。数据库必须支持 TLS，证书覆盖配置中的完整域名；将用于验证的公开 CA 保存在应用主机上。保持前置检查和建表期间的独占维护窗口。

在包外由管理员准备权限 `0600` 的 JSON 文件，只有以下字段。示例是占位符。数据库和角色名为 3 到 48 位小写字母、数字或下划线，以字母开头。使用专属随机密码，20 到 128 位，限英文、数字与 `._@!+=/-`。

```json
{"host":"pg.example.internal","port":5432,"database":"ops_site","user":"ops_owner","database_oid":16500,"password":"<由保管方在主机内填写>"}
```

```bash
python3 -B scripts/platform_setup.py multi --home /opt/ops-new --db-config /etc/ops/database.json --db-ca /etc/ops/postgres-ca.pem --check
python3 -B scripts/platform_setup.py multi --home /opt/ops-new --db-config /etc/ops/database.json --db-ca /etc/ops/postgres-ca.pem
```

正式安装使用 `verify-full`，只读查询确认外部库身份、所有权、版本、可写状态及空库条件后才启动迁移。数据库应只允许指定应用主机访问。内部测试使用的 `lab_link` 仅适用于隔离演练，不写入现场配置。

## 验收与维护

```bash
python3 -B scripts/platform_setup.py status --home /opt/ops-new
```

要求显示 `phase=ready`，每个服务 `healthy`，镜像与清单一致。默认通过受控管理通道访问 `http://127.0.0.1:18163`；内网地址只允许回环或 RFC1918 地址，HTTP 不直接面向公网。首次使用 `admin` 登录；由安装人现场读取安装目录下的 `initial-login.txt` 并完成首次改密，验证重新登录，移除该临时文件。确认设置、业务目录、审计和文件存储。全新站不自动导入旧站数据、身份、外部配置和其他系统的授权。

安装目录权限 0700，`backend.env`、`database.env`（单机）含站点专用秘密，只能由运维保管，归档和密钥分开备份。核对 `state.json` 中的项目编号。维护使用该目录的 `compose.json`，例如 `docker compose --env-file /dev/null -f /opt/ops-new/compose.json ps`。停用用 `stop`，恢复用 `start`。不要删除数据卷。若安装失败，查看 `state.json` 中的阶段，核对引擎、端口、数据库和存储；不要对已迁移数据库重跑新装。保留原目录及卷供排查。
