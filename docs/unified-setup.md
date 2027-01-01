# Linux 运维平台统一安装

在应用服务器上，核对交付方提供的 SHA-256 后直接运行 `linux-ops.zip`。无需解压或再选安装包。

```bash
sha256sum -c linux-ops.zip.sha256
python3 -B linux-ops.zip
```

使用 Linux amd64、Python 3.11 或更高版本、本机 Docker Engine 和 Compose v2（支持 `up --wait`）。使用主机管理员身份。为临时展开预留至少 1 GiB 空间；另为镜像、数据库、文件及备份预留足够空间。请使用新目录，勿覆盖已有实例。

| 终端选项 | 适用情况 | 执行结果 |
| --- | --- | --- |
| 1 单机（直接回车） | 一台服务器 | 安装综合站的网页、应用、PostgreSQL 16 及独立数据卷。默认入口 `127.0.0.1:18163`。数据库不映射宿主机端口，后端默认使用内部网络。 |
| 2 多机 | 应用和数据库分开部署 | 安装综合站的网页和应用，连接已有的独立 PostgreSQL 16 空库，要求校验服务端证书与主机名。数据库故障切换由数据库服务负责。 |
| 3 独立管理版 | 只需要账号、授权、业务目录、设置、审计、备份等管理功能 | 再选单机，默认双 API 副本、`127.0.0.1:18088`；选多机则按站点配置生成 Kubernetes 部署清单，由运维在目标集群执行。 |

按提示填写新目录和本机监听地址。默认使用回环地址；可指定本机 RFC 1918 私网地址，端口 1024 至 65535。预检后核对安装方式和路径，输入 `yes` 才执行；回车取消。预检只检查介质和参数，实际安装时才核对端口、Docker 和数据库。

## 多机准备

综合站要求新建的数据库由专属登录角色持有，非超级用户，无其他角色或提升权限，无其他连接。请数据库管理员独立确认库名和 OID。证书包含对应 DNS 名称。把数据库公开 CA 放在 `/etc/ops/postgres-ca.pem`，连接文件 `/etc/ops/database.json` 由管理员持有、权限 `0600`，不要把密码放进命令行或向导。以下仅示例，使用真实的独立空库信息替换各字段。

```json
{"host":"pg.example.internal","port":5432,"database":"ops_site","user":"ops_owner","database_oid":16500,"password":"<由管理员在主机上填写>"}
```

用户名、库名为 3 到 48 位小写字母、数字或下划线，以字母开头。口令为 20 到 128 位随机字符，限英文、数字与 `._@!+=/-`。保持建站窗口独占。不能把现有综合站数据库或独立管理版数据库作为新装目标。

独立管理版多机需要集群配置、批准的镜像、站点 HTTPS 入口和共享存储。解压后参照 `runtime/management/docs/management-ha.md`，其构建步骤以 `runtime/management/` 为工作目录。渲染成功不表示已部署。

## 状态与维护

安装成功后用 `admin` 和安装目录下 `initial-login.txt` 中的随机初始口令在受控通道首次登录，修改密码并验证重登，再移除临时口令文件。保管安装目录、密钥和数据库备份。已有站点使用状态查询，不要重跑新装。

```bash
python3 -B linux-ops.zip status --home /opt/ops-new
python3 -B linux-ops.zip status --edition management --home /opt/management-local
```

要提前生成命令，在电脑上解压一次，打开根目录 `index.html`。对应的 Linux 解压目录根命令为 `python3 -B setup.py`。若解压工具限制了文件权限，多机综合站需确保 `runtime/platform/scripts/platform_preflight.py` 可被容器中的非 root 用户读取（文件 `0644`）。显式子命令直接执行；附加 `--check` 只预检。不要把配置、密钥、输出或安装目录放入解压目录。

卷文件迁移须先停写，详见[单卷迁移](continuity-volume.md)。备份复验、迁移和日常维护按相应运行目录下的手册操作。软件新装不自动复制旧站业务数据，也不导入原站身份。
