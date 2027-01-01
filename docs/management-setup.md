# 独立管理站安装方式

从受信渠道核对交付包的 SHA-256，将包解到新的受限目录。以下命令在**解包根目录**执行，使用 Python 3.11 或更高版本。可用 `python3 -B scripts/management_setup.py --help` 查看选项。

| 选择 | 适用条件 | 去掉 `--check` 后的结果 |
| --- | --- | --- |
| `single` | 一台 Linux x86_64 服务器，本机 Docker Engine 和 CLI，管理员权限 | 在本机实际安装独立站，健康检查通过后返回 `installed` |
| `multi` | 已规划 Kubernetes 多节点、HTTPS 入口、共享备份存储和高可用 PostgreSQL | 在本地生成三份部署清单，返回 `rendered`、`deployed=false` |

先加 `--check` 校验包内文件与摘要、基础镜像元数据、空库格式、输入和目标路径。成功返回 `status=checked`，不创建目录、容器、卷或网络，不访问 Docker、Kubernetes 或数据库。预检不测试端口占用、可用磁盘、现场存储、证书或集群准入。每次实际执行都重新校验。

`--home`、`--config`、`--output` 均使用包外绝对路径，上级目录必须已存在。禁止链接、`..`、逗号、双引号和换行。安装目录及清单目录必须尚不存在，空目录也不能复用。不同模式的选项不能混用，不能缩写或重复。

## 单机安装

```bash
python3 -B scripts/management_setup.py single --home /opt/management-local --check
python3 -B scripts/management_setup.py single --home /opt/management-local
```

示例默认使用 `--bind 127.0.0.1 --port 18088 --api-replicas 2`。需要修改时，在预检和实际安装命令中使用相同参数。绑定地址须为本机单个 IPv4 地址，不能使用 `0.0.0.0`、多播地址或 `255.255.255.255`。端口范围为 1024 至 65535。副本数只能是 `1` 或 `2`。两个副本仍共享一台主机、一个网关和一个数据库。

确认输出包含 `status=installed`、`phase=ready`、访问地址和副本数。使用 `admin` 和现场生成的临时密码首次登录；临时密码仅在安装目录的 `initial-login.txt`，不出现在命令输出。首次改密、权限、备份和恢复见[单机维护手册](management-install.md)。统一入口默认双副本，旧的 `management_install.py install` 保留原单副本默认值。

## 多机清单

按[多节点部署手册](management-ha.md)先准备并批准三个应用镜像的仓库摘要。在包外创建 UTF-8 站点配置文件，示例为 `/opt/management-config/site.json`。文件必须为小于 16 KiB 的常规 JSON 文件，只包含手册定义的字段，不得有重复键、口令、密钥、连接串或集群凭据。

- `database.mode=cnpg`：指定存储类及受信 PostgreSQL 16 镜像摘要，生成三实例 CloudNativePG 配置。
- `database.mode=external`：指定高可用数据库的读写 DNS 名及 `failover_confirmed=true`。不创建数据库集群，须自行核实外部接管能力。

```bash
python3 -B scripts/management_setup.py multi --config /opt/management-config/site.json --output /opt/management-manifests --check
python3 -B scripts/management_setup.py multi --config /opt/management-config/site.json --output /opt/management-manifests
python3 -B scripts/management_ha.py check --config /opt/management-config/site.json --output /opt/management-manifests
```

前两条命令输出相同的三份 `sha256` 摘要，只有第二条创建目录。第三条逐字节复核已生成的文件。`01-storage.json` 用于存储和数据库，`02-init.json` 用于空库初始化，`03-app.json` 用于管理应用。**生成清单后还没有上线。** 由管理员按多节点手册核对目标集群、命名空间、Secret 和存储后逐阶段准入、应用和验收。

## 失败处理

退出码 `2` 表示命令行参数不正确，`1` 表示包、输入或执行阶段失败。包验证失败时重新核对外部摘要和解包内容；将配置、清单、日志和临时文件移出解包目录。单机执行失败时先检查本机 Docker 套接字、管理员权限、绑定地址和端口，并保留已有失败状态用于排查。多机配置失败时先复查必填项、完整镜像摘要、存储类、数据库模式与新输出目录。已有实例的状态查询和维护继续使用安装目录里的管理工具。
