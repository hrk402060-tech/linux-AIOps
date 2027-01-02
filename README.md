# Linux 智能综合运维平台

[新环境接入指南](docs/new-environment.md) · [中文使用手册](docs/user-guide.md) · [源码安装与维护](docs/platform-maintenance.md) · [数据库备份与恢复](docs/platform-snapshot.md)

[网络与旧站兼容](docs/source-lifecycle.md) · [综合站主备部署](docs/platform-ha.md) · [流程编排](docs/automation-workflows.md) · [补丁更新与回退](docs/patch-maintenance.md)

[集群恢复与多卷迁移](docs/continuity-run.md) · [原生 Helm Chart](docs/helm-native.md) · [分布式执行节点](docs/execution-nodes.md)

[域名及定时拨测](docs/probes.md) · [节点只读诊断](docs/kubernetes-node-diagnostics.md) · [备站自动接管](docs/continuity-takeover.md) · [多卷不停机迁移](docs/continuity-atomic.md)

[增量复制与回切](docs/continuity-cycle.md) · [在线磁盘迁移](docs/continuity-mirror.md) · [受信任务调度](docs/control-workers.md) · [SSH 文件续传](docs/terminal-operations.md)

This repository is the Linux Intelligent Integrated Operations Platform. Its current implementation is the Security Operations Center slice of the wider operations product, with reusable asset, credential, task, audit, Web SSH, vulnerability, knowledge, and controlled AI capabilities. Operations is the primary product line; security capabilities must remain reusable platform services rather than define the whole product.

## Status

The integrated platform runs on Linux with Docker Compose. Check the deployed database revision in the signed-in user's **平台状态** page.

## Product Scope

The web console covers the planned module groups:

1. Unified workspace
2. Asset and resource center
3. Vulnerability detection and governance
4. Baseline and compliance
5. Exposure surface and credential risk
6. Security events and alerts
7. Automated operations and Web SSH
8. Patch and change governance
9. Task scheduling
10. Reports and unified audit
11. Knowledge base and AI
12. System administration

The platform supports network discovery and authorized, read-only SSH assessment. It does not exploit vulnerabilities or modify target systems by default. AI data flow depends on the configured model endpoint. External models can receive redacted context.

## Security Requirements

- Vendor security advisories take precedence over generic version matching.
- Findings that cannot reliably account for vendor backports are marked for manual confirmation.
- CNVD and CNNVD data use signed offline packages as the primary ingestion path. Invalid signatures or checksums cause the entire import to be rejected.
- SSH credentials are encrypted at rest with AES-256-GCM. Keys remain server-side, and browsers receive masked values only.
- Knowledge base releases are versioned, observable, and reversible.
- Scan tasks follow an auditable state machine and support reruns without overwriting previous runs.
- Interactive users sign in with username and password. Passwords use Argon2id, browser sessions use HttpOnly cookies, and the legacy administrator token is reserved for break-glass operations.

## Planned Components

```text
frontend/   React and Ant Design web console
backend/    FastAPI management API
scanner/    Independent read-only scan worker
src/        Shared project entry and metadata
tests/      Project and integration tests
docs/       Product and architecture documentation
config/     Non-secret configuration templates
```

## 运行环境

新页面按[统一数据加载规范](docs/data-loading.md)接入，服务端读取遵循[条件请求与分页约定](docs/api.md)。前端构建会检查新增页面和数据钩子是否绕过公共读取路径。

- Linux servers
- Docker Engine and Docker Compose v2
- UTF-8 files with LF line endings
- Python 3.12 backend and scanner
- React 18 with TypeScript and Ant Design
- PostgreSQL

## Docker Deployment

### GitHub 源码安装

首次安装建议按[新环境接入指南](docs/new-environment.md#1-安装平台和检查网络)操作。在完整仓库根目录以 root 运行 `sh install.sh`，选择单机（默认）或外置 PostgreSQL 16。需要 Linux amd64、Python 3.11+、本机 Docker Engine 与 Compose v2，首次构建需联网获取依赖。安装目录应尚不存在。默认 `127.0.0.1:18163` 仅服务器本机可访问；远程使用 SSH 转发或安装时选服务器的私网 IPv4。要监控其他主机，单机后端网络选 `egress`。使用 `admin` 及安装目录 `initial-login.txt` 中的临时口令首次登录并改密。

仅预检：`sh install.sh single --home /opt/ops-new --check`。查询状态：`sh install.sh status --home /opt/ops-new`。外置数据库的准备要求见[多机准备](docs/unified-setup.md#多机准备)。带内置镜像的离线安装文件独立保管。

源码站维护仍用同一个脚本。运行 `sh install.sh versions --home /opt/ops-new` 比对当前站点与本地源码。升级、应用回退、保留数据卸载重装，以及单机 PostgreSQL 原生备份、候选库核验和切换见[源码站维护手册](docs/platform-maintenance.md)。

The current stage runs as a three-service Compose stack named `linux-aiops-platform`: React/Nginx, FastAPI, and PostgreSQL. See [docs/deployment.md](docs/deployment.md) for Docker Compose startup, backup, and Linux deployment instructions.

### Docker Compose 快速部署

以下是另一种新装方式，与 `install.sh` 二选一。运行环境为 Linux、Docker Engine 和 Docker Compose v2。下面的获取源码和随机值示例另用 Git、OpenSSL；已有完整源码可跳过前两行。新装显式使用 `-f compose.yaml`，避免自动加载 `compose.override.yaml`，把空的 `frontend/dist` 挂到镜像首页上。

此方式使用固定数据库卷 `linux-vuln-sentinel_postgres_data`。先用 `docker volume ls` 核对；已有同名卷时不要在这台机器上用此方式新装，改用 `sh install.sh` 创建独立站点。仅修改 Compose 项目名不会隔离这个卷。

```bash
git clone https://github.com/hrk402060-tech/linux-AIOps.git
cd linux-AIOps
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
```

编辑 `deploy/.env`，至少替换以下配置：

| 配置项 | 用途 |
| --- | --- |
| `POSTGRES_PASSWORD` | PostgreSQL 数据库密码 |
| `CREDENTIAL_MASTER_KEY` | AES-256-GCM 凭据加密主密钥，使用 `openssl rand -base64 32` 生成 |
| `API_ADMIN_TOKEN` | 部署校验和紧急恢复令牌，至少 32 个字符 |
| `AUTH_BOOTSTRAP_USERNAME` | 首次管理员账号 |
| `AUTH_BOOTSTRAP_PASSWORD` | 首次管理员临时密码，首次登录后必须修改 |
| `APP_PORT` | Web 端口，默认 `8080`；需要 `8088` 时填写 `8088` |
| `ALLOWED_ORIGINS` | IP 访问填写 `auto`；HTTPS 生产环境建议填写准确的 HTTPS 来源 |

生成随机值示例：

```bash
openssl rand -hex 32
openssl rand -base64 32
```

启动服务并检查状态：

```bash
docker compose --env-file deploy/.env -f compose.yaml up -d --build --wait
docker compose --env-file deploy/.env -f compose.yaml ps
docker compose --env-file deploy/.env -f compose.yaml port frontend 80
```

取最后一条命令返回的宿主机端口。例如输出 `0.0.0.0:8088` 时，在受控内网用浏览器访问 `http://服务器IP:8088/api/health`，确认 `status` 为 `ok`，再打开 `http://服务器IP:8088/`，使用 `deploy/.env` 中的初始管理员登录并改密。AI 服务地址、模型和 API 密钥由管理员登录后在右上角齿轮“系统设置 → AI 设置 → 模型连接”中维护。`deploy/.env` 只保留在服务器，不能提交到 GitHub。

### 服务器监控开发验收

正式“服务器监控”页面使用新版卡片与详细监控。独立开发构建可设置 `VITE_SERVER_MONITOR_PREVIEW=true`，登录后访问 `/?view=server-monitoring-preview`。
验收环境使用隔离数据库，后台调度关闭；只有点击“重新采集”才执行真实 SSH 只读采集。规则修改只写验收数据库。
`scripts/start_monitoring_preview.sh` 用于已授权服务器的隔离候选目录：内部流式复制已有记录、不生成备份文件、不修改正式容器。
CPU、内存趋势分别按有效服务器等权平均；离线、过期和缺失指标不补 0。资源分级规则与现有告警通知策略分别保留，旧快照缺少核数、网卡或容量时显示未知，需要重新采集。
