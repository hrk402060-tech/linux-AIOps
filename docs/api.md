# 管理界面读取接口

`GET /api/v1/dashboard`、`/api/v1/dashboard/attention`、`/api/v1/assets`、`/api/v1/events`、`/api/v1/alerts`、`/api/v1/monitoring/summary`、`/api/v1/incidents` 支持私有条件请求。

客户端可带上相同身份及完整 URL 上次收到的 `ETag` 作为 `If-None-Match`。服务端先校验身份、权限、资产范围和查询参数，再用身份、角色、有效权限、请求路径、查询串和响应内容计算标识。用户会话还绑定已验证的会话 ID、资产范围模式和授权版本。重新登录或授权范围变化后，即使结果仍为空，也会返回新的 `200` 响应。标识为摘要，不包含明文令牌。校验通过且标识匹配时返回 `304` 和空响应体。错误状态按原接口返回。响应设置 `Cache-Control: private, no-store`，并区分认证头与 Cookie。

前端仅为上述接口中除原始 `/alerts` 和 `/dashboard/attention` 外的五类读取暂存校验副本。最多保留 16 条，复用窗口为 60 秒。每条限制 512,000 字节，未声明长度或使用压缩时也按解压后的实际字节数限制。超限时停止复制，原响应继续交给页面。收到有效 `304` 才能复用该 URL 的副本。切换会话清空副本。条件请求减少重复传输，服务端依然要处理查询和鉴权。记录级变化由前端合并。

## 资产分页

`GET /api/v1/assets?offset=0&limit=10` 用于服务器资产管理，要求资产读取权限。`limit` 为 1 至 100，`offset` 从 0 开始。未传 `limit` 时沿用旧版数组、生命周期和选择器权限，已打开的旧工作台与其他模块无需同时切换。

- `lifecycle` 默认 `active`（启用和停用），也可指定 `enabled`、`disabled`、`archived`、`all`。`metrics` 中 `total`、`online`、`production`、`unknown` 仅统计当前账号可见且符合生命周期的资产。
- 可选 `query`（最多 1200 字符，去除首尾空白，在名称、地址、分组和按原顺序拼接的标签中按字面子串搜索）、`status`（`online`、`offline`、`unknown`）、`os_family`、`asset_id`。旧记录中非在线且检查信息包含“认证失败”或“凭据”的归入 `unknown`，不当作网络离线。
- `total` 是应用全部筛选后的匹配数，`items` 按更新时间、ID 降序返回当前页的资产及凭据摘要。空页仍提供统计。权限范围、聚合、分页和页记录使用同一条数据查询；不按页重复传输全部记录。精确统计仍需处理授权范围，条件命中 `304` 也不省略鉴权和查询。

## 故障和工单

故障列表支持 `query` 标题筛选，最大 160 字符，可与 `status`、`severity`、`asset_id`、`offset` 和 `limit` 组合。`limit` 允许 1 至 100，默认 50，管理页面每次取 20 条。服务端在授权范围内完成筛选，`total` 统计所有匹配记录，`items` 只返回当前页。

工单的 `due_at` 必须有时区偏移，管理界面按平台时区输入并以 UTC 提交。`PATCH /api/v1/incidents/tickets/{id}/status` 支持 `expected_status`、`expected_updated_at`，界面原样回传打开操作框时读取的状态和版本。版本不符、流转非法或并发更新失败返回 409，不写入时间线。待处理只能开始或关闭；已解决可重新处理或关闭。重开清除解决时间，SLA 按原截止时间重新评估。再次解决采用最新解决时间；关闭时保留解决时间，未解决直接关闭按 `closed_at` 判定。

`GET /api/v1/alerts?summary_only=true` 批量读取列表摘要，详情按需读取。省略参数仍可读取原列表结构。摘要和详情采用相同的授权范围。

## 审计和报告

`GET /api/v1/audit-log` 支持 `source`、`operator`、`action`、`since`、`until`、`page` 和 `page_size`。操作人按包含匹配，`%` 和 `_` 作为普通字符。指定 `client_ip`、`failure_reason` 或 `login_success` 时只查询登录审计。时间按 UTC 闭区间过滤。客户端分别解析平台时区中首日零点和末日次日零点，结束时间取后者前一微秒。无时区的历史记录按 UTC 读取，缺失时间排在末尾，沿用原接口最小时间值，页面显示“时间未知”。

服务端先依据可见资产和来源选表，按时间及唯一标识降序分页。`total` 和登录 `summary` 基于同一语句的全部匹配结果，即使请求的页码超出末页仍返回准确统计。Kubernetes 审计只允许管理员会话查看。受限账号须有全部关联资产的查看权限才能读取报告审计。业务服务关联变更按快照中变更前后的资产范围过滤。旧版事件列表、处置及历史也按授权资产过滤。

`POST /api/v1/reports` 返回 201，`POST /api/v1/reports/{id}/retry` 返回 200。两者的 `status=failed` 均表示生成失败，只有 `completed` 表示文件已生成。重试在同一事务内核对旧状态和审计长度，只允许一个请求生成同一版本，竞争失败返回 409。操作中断会回滚本次领取。生成期间持有该报告的写锁。

`GET /api/v1/reports` 列表和 `GET /api/v1/reports/{id}` 预览均不读取二进制文件正文。`GET /api/v1/reports/{id}/download` 会读取正文并提交下载计数和对应审计。成功响应使用 `Cache-Control: no-store`。计数表示服务端已提供下载响应，无法证明浏览器已将文件写入磁盘。

`GET /api/v1/reports` 不带参数时兼容原数组。显式指定 `offset`、`limit` 或有效筛选 `q`、`asset_id`、`format`、`status` 时返回 `{items,total,summary,assets}`。`offset` 默认 0，`limit` 默认 10，范围 1 至 100。`total` 为筛选匹配数；`summary`（`total/pdf/docx/failed`）和 `assets` 为筛选前可见报告的统计和资产选项。权限按任务目标、任务与报告快照和关联证据的全部资产校验。分页仍需遍历授权和统计所需的索引字段，仅当前页加载报告明细。

## 调度状态

`GET /api/v1/system/status` 返回进程内的 `schedulers.monitoring` 和 `schedulers.knowledge`，含状态、`last_success_at`、`last_error_at`。等待首次执行为 `waiting`，成功为 `running`，异常为 `error`，调度任务退出为 `stopped`。跳过同步不算成功。队列统计失败时 `diagnostic_scheduler.counts_available=false`，四个计数为 `null`，平台状态降级。`GET /api/health` 仅在上述调度任务退出时返回 `{"status":"degraded"}`，不能代替完整状态检查。

`schedulers.knowledge.loop_status` 独立表示调度任务是否存在并运行（`running`、`stopped`、`unknown`）。调度存活不代表同步全部成功。除 `system:read` 外还具备 `knowledge:read` 才返回 `last_source_success_at`（最近在线单源成功，含手动）和 `round`：

- `basis=runtime`：本进程最近一轮，`status` 为 `running`、`succeeded`、`partial`、`failed`、`no_records` 或 `unknown`。`started_at`、`finished_at` 为轮次起止时间，`success_count`、`failed_count`、`unfinished_count` 分别为成功、失败和待处理数。跳过项不计成败，全部跳过时计数为 `null`。仅有成功且没有失败时更新整轮 `last_success_at`，部分失败仍保留 `status=error` 和健康降级。
- `basis=history`：进程尚未观测到轮次。按上海时间 02:00 锚点及配置周期汇总最近有记录的在线时段，排除离线导入、历史回填。历史可能含手动或重复记录，展示记录数而非独立来源数，不能推断整轮；没有证据的计数或时间为 `null`。无在线记录时为 `no_records`。
- `basis=unavailable`：统计读取失败且没有进程观测，结果为 `unknown`。有进程观测时保留该结果。统计失败或调度任务缺失使管理状态降级，不影响其他区块。

知识库历史回填按页提交发布、运行记录和游标。服务重启后中断的 `queued`、`running` 任务标记为可续跑的失败，须人工续跑。旧的后台执行不能领取取消后重新排队的任务。

`GET /api/v1/knowledge/coverage` 与综合总览按来源分别读取最近一次尝试和最近一次成功。尝试按 `started_at`、`id` 降序判定，不受 `/knowledge/sync-runs` 最近 100 条展示限制。新发生的官方同步失败在接口和运行记录中使用相同的固定分类，包括 HTTP 状态、域名解析、TLS、超时、连接、响应格式、大小和数据校验。内部异常使用通用中断提示，不返回原始异常或响应内容。历史记录不重写。

## 管理时间

总览、运营分区和全部待办的 `occurred_at`，以及故障列表、详情、时间线和工单的系统时间均返回带偏移的 ISO 8601 时间。仅对明确写入 UTC 而驱动返回无偏移的值补 UTC，保留原有时区偏移和空值。工单截止时间与并发校验输入仍须显式携带时区。

## Kubernetes 采集状态

`GET /api/v1/kubernetes/clusters` 的 `collection_state`、`collection_finished_at` 是当前配置与授权范围内最近一次采集的状态和结束时间，不表示连接测试结果。没有可用批次时为 `unobserved`、`null`。列表批量查询当前页的状态字段，不读取快照正文或凭据密文。

`GET /api/v1/kubernetes/clusters/{id}/overview` 的 `run_id`、`collection_finished_at` 和 `errors` 对应最近尝试；`snapshot_run_id`、`observed_at` 对应可用清单。失败时可保留旧清单，但不能用其错误列表代替本次错误。错误仅包含允许的资源类型、错误码和固定提示。原生 Metrics 和 Prometheus 均按快照时效及样本时间过期；已过期的用量为 `null`，不算作零。

## 监控和资产

总览在同一次请求中复用授权范围内的资产、最新监控快照和统计结果。明细最多展示 100 台，汇总仍覆盖全部符合条件的资产。`/dashboard` 和 `/monitoring/summary` 的 `resource_trends` 中，`cpu_percent`、`memory_percent`、`disk_percent` 允许为 `null`。缺失或无效的指标保持缺口，实际采集的零值保留为 `0`。

`GET /api/v1/dashboard` 不传参数时保留完整响应。首页并行请求下列分区，分别鉴权、判断可见资产和校验 ETag。无效的 `section` 返回 422。不同分区可能在不同时刻完成读取，需要一次读取完整结果的调用方继续使用无参数接口。

| 查询参数 | 响应字段 |
| --- | --- |
| `section=operations` | `operations`、`attention_total`、`attention_items`、`active_alerts` |
| `section=services` | `assets`、`service_health`、`catalog`、`vulnerabilities`、`resource_trends` |
| `section=history` | `knowledge`、`recent_scans` |

`backend/tests/test_dashboard_sections.py` 的独立 SQLite 样本含 103 台资产、一个失败任务、一条漏洞、一次采样和一条资源告警。完整响应为 22 次读取、33,785 字节。三次分区响应依次为 8、6、4 次读取，959、539、431 字节。总计 18 次读取、1,929 字节，不含请求和响应头。分区减少了未展示的监控明细，增加了两次 HTTP 请求。这组数据仅用于同一测试夹具的对照，不代表生产时延或并发容量。

完整总览及 `section=operations` 中的 `attention_total` 为授权范围内全部待办数，`attention_items` 是同一查询的前 12 条预览。`GET /api/v1/dashboard/attention?offset=0&limit=20` 返回 `{items,total}`。`offset` 默认 0，`limit` 默认 50、范围 1 至 100。`kind` 省略表示全部，可选 `alert`、`monitoring`、`incident`、`task`、`probe`，传入时 `total` 为分类总数。超出末页返回空数组及实际总数。参数无效返回 422。

待办要求 `dashboard:read`，资产范围、任务证据和拨测历史权限与总览一致。同一资产和指标已转为平台活动告警时，不再把原始触发状态重复计入 `monitoring`。外部告警独立计数。拨测仅计启用目标最近一次可见结果异常的记录，未执行不计入待办。预览和列表均先按严重程度（严重、高危、中危、低危、其他），再按时间倒序（空值在后）、来源及 ID 排序。单次请求的总数和明细共用数据库快照；不同请求之间新增、关闭或更新事项可能改变分页位置。

拨测待办和失败数在分页前核对最近一次结果的可见范围、启用状态、时效、服务上下文与配置。失效的历史结果仍可查看，但不再代表当前异常。

`GET /api/v1/monitoring/overview` 批量读取可见资产、监控策略、最新快照和已触发的告警计数。`stale` 与 `/monitoring/fleet`、综合总览共用时效规则，过期快照不计入当前在线或离线。缺少策略时共用默认值，`updated_at` 为 `null`，读取不会创建策略或提交事务。资产列表只关联凭据摘要，查询不取密文和随机数。

超出时效的采样间隔、维护窗口和相关阈值变更会中断待确认计时，既有活动告警不因此自动解除。内存和交换空间缺测不按满载或零使用率处理。资产连接检查需结合返回的业务结果判断，认证失败或缺少凭据不等同于网络离线。

监控采集遇到 SSH 握手中断时关闭连接并按既有失败格式记录快照，`status` 为 `offline`，`metrics` 为空对象。该状态表示本次 SSH 采集无法取得指标，不能据此认定机器已经关机。定时任务按资产隔离异常。单台资产发生意外错误时，未提交的事务随会话关闭回滚，日志仅记录资产 ID 和异常类型。同轮其余资产与下一轮仍可执行。停机与取消信号保持有效。

`GET /api/v1/monitoring/fleet` 在每个资产行返回 `failure_kind`：`ssh` 表示 SSH 连接失败，`authentication` 表示凭据不可用或认证失败，`collection` 表示只读采集失败，`null` 表示无失败或缺少可判定的标准错误。该字段描述最近快照，不覆盖停用、未采集及过期状态。页面的上次刷新取成功读取时间，主机的最近采集取 `latest_snapshot.collected_at`，刷新不会执行 SSH 采集。

新监控快照仅在端口、超时、网络不可达或握手连接中断时以 `offline` 计入持续离线。认证、密钥、其他 SSH 协议及连接后命令错误以 `failed` 记录，资产可用性为 `unknown`。这类样本打断待确认时长，不触发或解除已有离线告警。历史快照不重写。

监控指标缺失、非法或未观测时，不使用占位零值判断告警或恢复。部分分区未观测到 inode 时，已知超限可触发，但不足以确认整体恢复。有效采样确认恢复后，`recovery_notify=false` 只关闭恢复通知投递；保留恢复事件、时间线及原有人工处置流程。

监控采集在网络读取完成后按资产串行提交，重新核对资产状态、地址、端口、凭据和策略。相同或更早时间的样本复用已提交的最新快照，不新增恢复事件或通知。服务器监控的持续超限判定按各资产最新有效样本向前取证，真实断档仍中断持续时间。

`PATCH /api/v1/monitoring/assets/{asset_id}/policy` 可只提交变更字段。维护窗口 `maintenance_start` 和 `maintenance_end` 合并后需同时有值或同时为空，结束必须晚于开始；传两个 `null` 取消窗口。时间转换为 UTC，无偏移按 UTC 解释，起止均包含。维护期抑制新告警，不删除已有告警。服务器监控按 `generated_at` 加接收后经过的时间判断维护状态，不将维护中的主机计入“需要关注”；仍可按“维护中”筛选并查看实际指标和活动告警。

`GET /api/v1/monitoring/fleet/trends` 使用筛选后的资产 ID，按当前启用、在线、有有效 CPU 或内存数据的服务器聚合。每台在每个时段只取末次采样，CPU、内存分别按有效值等权平均；末次离线或缺值不向前补值、不补零。实际参与台数以每个时段的 `cpu_asset_count`、`memory_asset_count` 为准。

## 本地回归

在 `backend` 目录运行 `python -m pytest -q -s tests/test_management_reads.py`。测试使用 SQLite 和本地 TestClient，以测试管理员令牌统计请求期间的 `SELECT`。授权会话另有身份和权限查询。

审计对照可运行 `python -m pytest -q -s tests/test_audit_log_queries.py`。固定管理员身份、501 条主机密钥审计、40 份报告共 80 条历史，查询 `source=report&operator=absent`。同一 SQLite 路由样本在 `3a947b6` 执行 17 条查询，12 条无 LIMIT，数据库返回 540 行。调整后执行 1 条带分页的 SQL，只返回 1 行计数，不读取主机密钥表或报告文件正文。此对照不计登录鉴权开销。精确统计仍需数据库处理匹配行，报告和漏洞历史仍需展开 JSON，生产时延需单独测量。

| 场景 | 调整前 | 调整后 |
| --- | ---: | ---: |
| 综合总览，103 台资产，含 1 台归档、1 台停用、1 条 CPU 采样 | 39 | 31 |
| 服务器监控 `/monitoring/fleet`，12 台均有过期快照 | 30 | 6 |
| 监控概况 `/monitoring/overview`，12 台中仅 1 台有策略 | 37 | 4 |

上述总览样本首个 JSON 响应体为 32,811 字节，条件请求命中后响应体为 0 字节，两次请求仍分别执行 31 条查询。字节数不含响应头，随内容变化。这些结果仅代表本地样本。监控快照、漏洞记录和故障列表已有单列索引。分组取最新记录、筛选后排序能否受益于复合索引，需要在目标 PostgreSQL 或 MySQL 数据规模下检查执行计划。本次未改数据库结构。

## 管理端版本校验与数据任务

`GET /api/v1/alert-notification-config` 与 `GET /api/v1/system/notification-channel` 返回各自的 `revision`。保存邮件使用 `PATCH`，保存 Webhook 使用 `PUT`，请求的 `If-Match` 须传原始版本（也接受单个带双引号的值），成功响应包含新版本。首次创建也须读取初始版本。缺少、重复或不匹配的版本返回 `409`。客户端应读取最新配置并交给操作者决定，不能重放旧提交。

`GET /api/v1/system/data-jobs?category=backup&offset=0&limit=8` 返回 `items` 和 `total`。`backup` 包含备份和复验，`cleanup` 仅含清理；按创建时间、任务编号降序，无参数保留最近 50 项的旧格式。

人工清理先 `GET /api/v1/system/data-jobs/preview`，再将完整预览作为 `preview` 和 `kind=cleanup`、`confirmation=delete` 一同提交给 `POST /api/v1/system/data-jobs`。预览只对原操作者、原范围和本次运行有效，5 分钟后失效。服务端重新核对截止时间、保留天数和统计值；预览失效需重新统计和确认。不要持久化或日志输出预览令牌。备份与复验分别为 `kind=backup` 和 `kind=verify_backup`；二者都要求 `confirmation=yes`，后者还要求 `backup_job_id`。

默认无参数预览仍用于监控历史。手工管理作业清理使用 `scope=cleanup_runs` 或 `scope=verification_runs`，本次 `retention_days` 为 30–3650 天，默认 365。服务端在入队和执行前核对具体候选，详见[管理作业分类保留](management-history.md)。
