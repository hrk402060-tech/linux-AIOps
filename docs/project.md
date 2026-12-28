# Project Context

## 统一待办计数与查看全部修复（2026-12-28）

- 修复：后端 `/api/v1/dashboard` 新增 `attention_total` 真实总数；新增 `/api/v1/dashboard/attention?offset=&limit=&kind=` 分页/来源过滤列表，沿用 `require_admin` 与 `visible_asset_ids` 权限范围；五类待办来源的查询不再各自截断。
- 前端「当前待办」KPI 改用真实总数，预览被截断时标注「列表预览前 N 条」；「查看全部」与「还有 N 项待办，查看全部」改为打开带分页、来源过滤的「全部待办」抽屉，不再跳活动告警；点击条目按其 target 跳转对应页面。
- 验证：后端仪表盘 4 个测试文件 26 项通过；前端 3 个仪表盘相关测试文件 18 项通过；`pnpm build` 通过；不涉及数据库迁移，后端代码与前端需一起发布后生效。

## UI v2 覆盖审计（2026-12-28）

- 逐页审计结果见 `docs/ui-coverage.md`：29 个 PageKey 全部至少截图一次，27 个拿到真实只读数据；`user-security` 与 `kubernetes-clusters` 被 break-glass 令牌权限阻塞，只看到错误态。
- 本轮补适配：`ProbesPage`（API 拨测页头/说明/表格卡片）、`CredentialsPage`（连接凭据标题/说明）、`SecurityChecksPage`（安全检查页头说明）、`UserSecurityPage`（个人安全说明）、`KubernetesManagementPage`（补管理页标题/说明/Tabs）、`AutomationPage`/`SystemStatusPage`/`PlatformSettingsPage` 页头说明。
- 抽审页签：安全检查 4 个、知识库 6 个、告警 5 个、系统设置显示选项 1 个；这些页签大多继承全局样式，仍有明确待改：告警管理员通知过长过密、只读诊断授权表格未统一、外部告警研判列过密横向裁切、知识库 5 个页签只截到加载态。
- 未完成、不能算全站改完：Kubernetes 集群接入/总览/变更预检/Helm 审批/备份登记、系统设置其余 7 类、用户与授权内部面板、漏洞 AI/运维 AI 工作区内部、所有详情抽屉和编辑弹窗、独立使用文档/独立终端/首次改密/MFA、其余 PageKey 的移动端。
- 补充验证：`pnpm build` 通过；补充页面 9 个测试文件 67 项通过（连同 v2 首批 8 个文件 154 项，共 17 个文件 221 项通过；`--testTimeout=60000 --maxWorkers=1`）；`scripts/verify_workspace_visual.mjs` 复跑通过。
- 覆盖审计第二轮：自动遍历并截图系统设置 8 分类 / 17 个分类与子页签画面；`ExternalAlertsTab` 表格总宽 1220→1080 并收紧列宽，外部告警研判页不再横向裁切；`AlertNotificationHistory` PAGE_SIZE 50→20（通知记录页 5623→3222px）；抽检 6 个详情/表单浮层（漏洞详情/处置、资产新建、扫描新建、报告预览、知识库导入）。
- 告警变更验证：4 个告警/通知测试文件 53 项通过；累计 21 个文件 274 项通过（单 worker、60 秒超时）。
- 独立界面补审：`PasswordChangeGate` 重做为深墨蓝品牌舞台 + 白色卡片（共用 BrandMark/钴蓝按钮）；`?view=docs` 使用文档截图审计通过；`user-security` 以模拟 MFA 状态截图确认实际页面；`PasswordChangeGate.test.tsx` 1 项通过，累计 22 个文件 275 项通过。
- 移动端第三轮：29/29 个 PageKey 均完成 390×844 截图审计（Kubernetes 为权限错误态）；修复 API 拨测移动端页头挤压造成 408px 横向溢出（现 390），首次改密/个人安全移动端已补图；其余页面无横向溢出。`pnpm build` 通过。
- 告警与浮层第四轮：只读诊断授权列表、通知设置内层标题/间距统一为 v2；新增登录帮助/忘记密码弹窗、扫描任务详情抽屉、关闭 MFA 确认框截图，抽检浮层累计 10 个；告警页签重截通过；`pnpm build` 通过。
- 浮层第五轮：补截资产清理确认、新建故障、自动化任务详情、用户菜单、全局搜索，抽检浮层累计 15 个，查看过的均符合 v2。
- Kubernetes 补验（第六轮）：以只读 fixture（AUDIT_K8S_MOCK）渲染集群接入、集群总览、变更预检三个页签并截图，样式符合 v2；真实管理员数据、Helm 审批与备份登记仍未验收。
- Kubernetes 深化补验：同一只读 fixture 下渲染 Helm 预检（变更能力、审批记录）、备份预检（已有备份记录）与恢复预检画面，均符合 v2；真实数据验收仍待管理员会话。
- 收尾补验：知识库 5 个后续页签延迟等待后数据加载完成并重截；MFA 扫码绑定、邀请外部账号弹窗补截，抽检浮层 17 个；仅真实管理员数据与需要实时 SSH 会话的状态未验证。

## 整体 UI 设计 v2（2026-12-25，候选未发布）

- 第一版深绿换肤被用户否决：问题在于只换皮、未重排信息层级，并且漏了登录页。第二版按「Ink-blue Cloud Control Plane」重做整体设计。
- 导航架构：深墨蓝顶栏承担品牌与全局一级导航（工作台 / 监控告警 / 安全中心）；侧栏改为白色当前工作台二级菜单；移动抽屉顶部提供同一套工作台标签；登录页与顶栏共用 `BrandMark` 盾牌徽标。
- 登录页：深墨蓝网格/光晕品牌舞台 + 价值要点 + 深色化三维场景 + 白色悬浮登录卡；桌面 1440×900 与移动 390×844 已复核，移动端隐藏场景并堆叠单列。
- 综合总览：KPI 前置；版块重排为「待办 + 风险 / 趋势 + 资源告警 / 服务 + 扫描 / 业务 + 知识」；待办只展示前 5 条、服务前 5 个、告警前 4 条，以「还有 N 项」链接继续导航，去掉内部滚动条与裁切；页头增加「查看活动告警」。
- 资产页：每行 7 个图标操作收为「终端 + 编辑 + 更多」；次要操作进入更多菜单，操作列 310→190。其余业务页统一钴蓝主色、白色卡片、18px 圆角、30px 标题、表格与移动筛选栏。
- 验证：`pnpm build` 通过；`scripts/verify_workspace_visual.mjs` 重写并通过；8 个改版相关测试文件 154 项通过（`--testTimeout=60000 --maxWorkers=1`）；本地候选 + 只读生产 GET 数据完成 21 个桌面页、13 个移动页与登录页截图，无 pageerror、无 API 失败、无横向溢出；Kubernetes 页面因 break-glass 令牌 403 未纳入真实截图。
- 状态：候选待 PM 验收/发布，未部署、未提交、未推送；后端、数据库、迁移、`.env`、配置与业务数据未改。详见 `docs/ui-redesign.md`。

## UI 视觉改版（2026-12-25）

- 范围：仅前端展示层。新增 `frontend/src/redesign.css` 并更新 `main.tsx` 主题令牌；统一深翠侧栏、毛玻璃顶栏、圆角卡片、标题层级、表格与筛选栏；补齐主要页面副标题并统一菜单术语；总览趋势图增加渐变面积；扫描/报告/移动端漏洞卡片的长知识版本改为省略号 + Tooltip。
- 移动端：总览 KPI 恢复两列；资产、漏洞、扫描、报告、知识库、可观测性筛选栏逐行铺满；知识库页头自动换行；390px 复核无横向溢出。
- 边界：路由、PageKey、权限、接口、数据加载/缓存、写入逻辑、用户菜单仅头像约束均未改；无需更改后端、数据库、迁移或配置。
- 发布前复核：`pnpm build`（`check:page-reads`、`tsc -b`、`vite build`）通过。20 个定向测试文件共 227 项通过。Chrome 拦截业务接口，覆盖 13 个路由的桌面和窄屏布局、导航与离线恢复、审计报告、故障详情及登录场景。
- 发布范围：仅前端静态资源。设计与回滚说明见 `docs/ui-redesign.md`。

## UI 交互优先清理（二轮，2026-11-20）

- AI 运维助手和安全设置页删除重复说明眉标题；上下文状态、键盘发送规则和外部告警只读边界改为 Tooltip/图标交互。
- 保留错误、权限、安全边界、人工确认、真实数据可信度和 Kubernetes 管理员限制；不改变路由、接口、PageKey 或业务逻辑。
- OperationsAssistant `13/13`、SecuritySettings `4/4`、Events diagnostics `3/3` 定向测试通过，TypeScript/Vite 构建通过。
- EventsPage 组合套件仍有既有默认 5 秒超时和连接器测试夹具名称不一致，未归因于本轮改动。
- GitHub `main` 提交 `30c9cac` 已推送；仅更新前端展示文件并发布到
  `192.168.10.17:8088`、`192.168.110.215:8088`，backend、PostgreSQL、
  配置和业务数据未修改；两个入口健康检查通过。

## Kubernetes 集群变更（二期预检）

- PM 将节点扩容、版本升级、集群备份恢复、Helm 部署纳入二期；一期只读范围和凭据不变。平台 PostgreSQL/MySQL 原生容灾仍不在范围内。
- 集群变更页签复用 Kubernetes 管理入口和采集快照。预检校验集群修订、连接状态、最新完整快照、节点就绪和升级版本跨度；其余适配器条件明确标为未验证。通过基础预检不代表可执行或获得审批。
- API 仅接受按操作区分的结构化输入，只允许真实管理员会话，复用集群审计，不存凭据或参数原文，不向集群发请求，不新增迁移。
- 候选在 `192.168.10.17` 隔离 Docker 验证：后端 37 项初跑通过、旧 UUID 随机误匹配用例定向复验通过；Ruff、前端 14 项、TypeScript/Vite 构建通过。未发布生产。
- 后续执行分开验收：先接受信 Helm 来源的渲染校验和隔离部署；接备份产物核验、隔离恢复与演练报告；最后根据发行版或云平台实现节点池扩容和滚动升级。不复用收集凭据，不允许通用命令，批准内容锁定集群、操作参数与产物，执行后单独验收。
- Helm 预览候选已实现：管理员从服务端受信 Chart 目录选择版本，校验来源摘要后仅返回允许资源的脱敏摘要；目录为空默认关闭，不连接集群、不执行写操作。
- Helm 审批架构：迁移 `20261119_56` 将短时预览、人工申请和终态决定存入独立表，绑定集群/凭据修订、目标策略、Chart 来源、原始渲染哈希、资源摘要、命名空间和发布名。真实管理员提交，另一位真实管理员确认，状态和审计同事务写入。审批 ID 不是执行凭证。
- Helm 准入演练候选默认关闭，仅允许审批参与人在指定隔离集群的 `helm-lab-*` 命名空间演练已批准且未过期的 `v1 ConfigMap`。使用独立验证的 ServiceAccount，只发送服务端 dry-run；渲染前后校验审批与权限，审计不保留上游正文。真实 Helm 3.17.3 和隔离 Kubernetes 1.31.0 验证了资源不落库、同名冲突不覆盖。
- Helm 隔离执行候选继续收窄为已批准的最多 8 个 ConfigMap。使用独立执行 ServiceAccount，创建后逐个读取验证；失败时删除本次创建的资源并记录回滚结果。执行开关默认关闭，不支持已有资源覆盖、工作负载、Secret、生产集群或通用 Helm 操作。
- 隔离 Docker 验证通过后端 Ruff 与 139 项回归、前端 14 项交互和 TypeScript/Vite 构建；执行开关仍关闭，未接入真实业务集群。

### 2026-11-20 变更能力边界已发布

- 增加管理员只读 `GET /api/v1/kubernetes/clusters/{id}/change-capabilities`，
  返回节点扩容、版本升级、集群备份、集群恢复和 Helm 的当前能力、快照新鲜度及阻断原因。
- 页面明确非 Helm 变更仍是“仅预检”；所有动作 `execution_available=false`，不能通过该接口绕过
  现有审批、隔离执行或只读凭据边界。
- 复用现有集群快照、修订、运行配置和审计，不新增表，不访问真实集群写接口。真实扩容、升级、
  备份/恢复仍需后续独立设计执行身份、配置模型、审批、验证和回滚。
- GitHub `main` 提交 `8c93518` 已发布；双 IP health 正常，匿名接口返回 `401`，三容器 healthy。

## Kubernetes 只读资源查看（2026-11-17，候选待发布）

- 在现有 `工作台 → Kubernetes 管理 → 集群总览` 内增加资源清单页签，
  不新增菜单、PageKey、权限或写操作。资源列表和详情始终绑定当前集群的
  最新有效采集快照，支持资源类型、Namespace、名称/UID 和状态筛选。
- 新增 `GET /api/v1/kubernetes/clusters/{id}/resources/{kind}` 与
  `GET /api/v1/kubernetes/clusters/{id}/resources/{kind}/{uid}`。支持 Node、
  Namespace、Pod、Deployment、StatefulSet、DaemonSet、Service 和 Warning
  Event；未采集返回 `unobserved`，部分快照返回 `partial=true` 且 `total=null`，
  不把缺失数据补成零或空的完整清单。
- 新增迁移 `20261117_54` 和 `kubernetes_resource_snapshots`，按采集 run 保存
  有界脱敏投影。仅保留状态、角色、地址、版本、副本、Pod IP、重启次数、
  Service 端口和 Warning 事件摘要；不保存 Kubernetes 原始 `spec`、环境变量、
  消息正文、Token、CA 或其他凭据。快照随采集 run 删除。
- 仅真实管理员会话可读取资源；operator、auditor、应急令牌和匿名请求继续
  拒绝。资源读取写入现有 Kubernetes 审计，不改变真实 Kubernetes 集群。
- 本阶段在 `192.168.10.17` 隔离 Docker 完成目标后端、前端、迁移、Ruff、
  TypeScript 和 Vite 构建后，才允许发布生产。发布只同步白名单源码/静态产物，
  先执行 `20261117_53 -> 20261117_54`，不重建 PostgreSQL、不修改生产配置、
  业务数据或真实集群。

## Kubernetes 管理一期：集群总览（已发布）

- 范围：在已发布的 `工作台 → Kubernetes 管理 → 集群接入` 之上增加
  `集群总览` 页签和真实采集链路；不新增一级菜单，不改变原 PageKey、
  权限边界或集群接入业务。
- 后端接口：`GET /api/v1/kubernetes/clusters/{id}/overview`、
  `POST /api/v1/kubernetes/clusters/{id}/refresh` 和
  `GET /api/v1/kubernetes/clusters/{id}/collections/{run_id}`。
  采集结果持久化为有界投影，队列使用数据库唯一活动约束、租约抢占、
  过期恢复和 CAS 提交，管理员会话、用户修订、凭据修订、策略摘要和
  集群状态在读取与提交前复核。
- 只读数据：Node、Namespace、Pod、Deployment、StatefulSet、DaemonSet、
  Service 和 Warning Event 统计；Node Metrics 使用真实
  `metrics.k8s.io` 样本聚合 CPU/内存，缺失、过期或不完整时显示不可用，
  不补零、不读取平台本机指标。初始化容器异常、分页版本冲突、UID 冲突、
  错误资源类型和响应上限均按失败或部分成功处理。
- 页面：集群筛选、搜索、手动采集、30/60 秒页面刷新、采集周期设置、资源
  统计、节点就绪/异常、异常 Pod、Metrics 覆盖率、Warning Event 和采集
  错误提示。详情始终绑定当前集群，搜索无结果会清空旧详情，过期数据保留
  但明确标记。
- 安全：只允许真实管理员读取和刷新；kubeconfig 继续 AES-GCM 密文保存，
  AI、operator、auditor 和应急令牌不获得集群连接权限。本阶段不包含节点
  变更、工作负载写操作、升级、备份恢复或 Helm。
- 迁移：新增 `20261117_53`，仅创建 `kubernetes_collection_runs` 及索引，
  不修改已有业务数据。`KUBERNETES_COLLECTION_WORKERS_ENABLED` 可关闭后台
  周期采集，默认开启。
- 验证：在 `192.168.10.17` 隔离 Docker 完成后端目标 `47 passed`、
  PostgreSQL 并发/迁移 `4 passed`、前端目标 `15 passed`、Ruff、
  TypeScript 和 Vite 构建；生产发布后双入口首页和 health 均正常，
  匿名 Kubernetes 接口返回 `401`，三个生产容器 healthy。
- 状态：PM 已明确发布。生产已从 `20261116_52` 升级到
  `20261117_53`，同步本阶段白名单后重载 backend/frontend，未重建
  PostgreSQL、未修改生产配置、业务数据或真实 Kubernetes 集群。
  正式入口为 `http://192.168.10.17:8088/` 和
  `http://192.168.110.215:8088/`。

## Kubernetes 管理一期（2026-11-16，集群接入已发布）

PM 已确认一期设计，集群接入已发布；集群总览已完成候选实现和隔离验证，
待 PM 发布后再进入生产。资源清单和告警关联仍属于后续阶段。
PM 明确要求发布后，集群接入已上线正式 8088，迁移至 `20261116_52`。
本轮没有接入或修改真实目标集群；集群总览候选已完成隔离验收，资源清单和
告警关联仍待后续阶段。

### 导航归属调整（2026-11-17，已发布）

- `Kubernetes 管理` 从独立工作台移入现有 `工作台` 菜单，位置紧跟 `业务服务`。
- 页面继续使用 `kubernetes-clusters` PageKey、原集群接入组件、接口和权限；
  顶部标题统一为 `Kubernetes 管理`，页面内容仍为集群接入。
- 保留旧导航缓存的兼容恢复：已有 `kubernetes-clusters` 页面会归入工作台，
  不创建新路由或新权限。隔离 Docker 目标测试 6/6、TypeScript/Vite 构建通过。
- PM 明确发布后，以生产前端为基线合入 `c0561af`，仅两个菜单源码/测试
  文件变化；新候选目标测试 6/6、TypeScript/Vite 构建通过，独立 QA 复核通过。
- 正式 8088 已上线：静态资源先写入、入口原子替换，入口及引用资源哈希
  一致；health=ok，匿名集群接口 401，三个生产容器身份及健康状态保持。
  后端、迁移和部署配置哈希保持，无重启、迁移、真实集群变更或备份。
- 入口 SHA-256 为 `cc7ba56195f1d06a59ab052890e550d60368b05556f149cfd88ec78cc821ff201`。
  发布证据位于 `/var/tmp/k8s-nav-release-20261117/release-result.json`；
  本次命令行核验通过，未重新控制浏览器，不作为真实集群或全部页面验收结论。

### 当前实施范围

- 入口为 `工作台 → Kubernetes 管理`，页面提供集群接入；仅真实管理员会话
  可查看和管理，应急令牌、operator、auditor 和 AI 不获得该连接权限。
- 实现列表搜索/生命周期筛选/50 条分页、连接预测试、创建、元信息编辑、
  凭据轮换、已存配置测试、停用/启用和审计；本阶段采集周期为 0。
  未创建总览或资源查看空页面，也未扩大原 Kubernetes 诊断授权。
- 新迁移 `20261116_52`（父级 `20261110_51`）仅新增集群、凭据、审计及
  短时预测试回执四张表。回执五分钟有效，绑定操作者、规范化配置和目标
  策略摘要，原子单次消费并随保存事务回滚；保留真实检测时间。
  乐观修订锁防止旧检测或编辑覆盖并发轮换/停用。
- kubeconfig 使用现有 AES-GCM，AAD 绑定独立凭据修订号；不回显密文、
  Token、私钥或 YAML 校验输入。受限 YAML 拒绝插件、路径、别名、重复键、
  跳过 TLS、代理和冒充。服务端错误仅固定安全原因。
- 固定 GET 与官方身份/自权限 Review POST，验证真实身份、固定读取权限、
  敏感/写入权限及最多 100 个完整 namespace 的规则；Metrics 仅 403/404
  可降级，其余失败阻断。筛查是有界的当次证据，不是永久全局权限证明。
- 目标策略由可信服务器配置 `KUBERNETES_API_ALLOWED_CIDRS`、
  `KUBERNETES_API_DENIED_CIDRS` 管理，默认没有允许范围即不连接；建议精确
  API IP `/32` 或 `/128`，deny 优先。每次验证全部 DNS 结果并固定数字 IP
  连接，保留原 SNI/TLS；策略改变使旧回执失效。Docker 无法自动穷举宿主
  全部管理 IP，管理员须排除宿主、网关、数据库及内部管理目标。正式配置仅
  允许现有集群服务器 `192.168.10.15/32`，显式拒绝平台宿主地址和 Docker
  网段；预览默认不允许外部目标。此策略只限制集群 API 出站目标。
- 管理、列表和详情查看写入集群审计，管理审计纳入统一审计，仅管理员会话
  可见；普通资产授权不继承集群权限。
- 开发验收使用 `192.168.10.17` 隔离 Docker、临时数据库及 8098 预览。
  后端 204 个唯一目标用例通过，包含专用 PostgreSQL 迁移升降级、回执单次
  消费及修订锁并发验证；前端 101 个唯一目标用例通过，覆盖导航、表单、
  集群列表、API 和审计。Ruff、TypeScript/Vite 构建通过，仅保留既有大包
  提示。浏览器控制因用户 Escape 停止，截图及真实集群接入仍待验收。
  上述开发候选验证期间正式 8088、生产数据库及配置未改；未创建备份。
  8098 使用独立 SQLite、Cookie 和临时管理员会话，默认拒绝外部连接，
  没有植入示例集群；预览引导入口和 `.artifacts/` 不提交 GitHub。

### 正式发布核验

- 功能及 Compose 目标策略提交 `fcc6eaf`、`b36fac1` 已推送 GitHub main。
  生产前端存在历史差异，发布候选以生产代码为基线，仅合入本轮入口和功能；
  其余前端构建输入逐字节核验一致，没有覆盖原导航。
- 10.17 隔离 Docker 新生产候选的 48 个不同目标用例及 TypeScript/Vite
  构建通过。两条慢交互分别定向复验，保留全部断言；既有大包提示仍存在。
  独立 QA 完成发布方案与续发恢复复核。
- 首次发布的运行配置保护断言触发恢复，原应用及配置恢复且健康，已提交的
  52 增量迁移保留。后续挂载按路径排序后仍逐字段严格比较，目标回归确认
  重排可接受、读写权限或镜像变化被拒绝；精确同字节迁移及四表续发预检通过。
- 最终发布 45 份任务文件及生产基线构建产物；后端沿用原镜像重建，Nginx
  重载上游，前端和 PostgreSQL 容器保持。仅新增两项集群目标策略环境配置，
  其余配置语义、运行环境及非任务源码哈希核验保持；没有创建备份。
- 正式首页及入口资源与候选哈希一致，入口 SHA-256：
  `62a1f835a6d2c603b37bfff1cf068c269c88c7d8fbb60a485e9d9dae56511177f`。
  health=ok、匿名集群接口 401、应急令牌 403；使用既有管理员密码经正常登录
  验证集群列表 200、Cache-Control=no-store，退出后 401。没有绕过 MFA、
  重置密码或伪造会话；初始环境密码已不同于当前密码，初次验证失败有审计。
- 当前登记集群数为 0；没有自动导入 kubeconfig、联系真实集群或扩宽原诊断
  授权。浏览器因此前用户停止操作未再次控制，界面和真实集群接入待 PM 验收。
  发布证据位于服务器 `/var/tmp/k8s-test/k8s-access-release-result.json`。

### 页面原型

原型最初在工作台切换器新增 `Kubernetes 管理`，只含 `集群接入`、`集群总览`；
该独立工作台设计已由上述 2026-11-17 导航调整替代，后续页面沿用新归属。
拟新增工作台键 `kubernetes`，页面键 `kubernetes-clusters`、
`kubernetes-overview`。沿用 AppShell、React/TypeScript/Ant Design 和认证，
其他工作台、PageKey、路由及权限保持。原型位于当前对话持久化可视化目录，
文件名 `kubernetes-phase-one.html`，全部示例、无网络访问，不保存真实配置。

| 页面 | 设计 |
| --- | --- |
| 集群接入 | 搜索/筛选列表：名称、API Server、版本、连接/授权状态、证书到期、最近检测；接入、编辑、测试、停用。表单：名称、API Server、kubeconfig、context、关联业务服务；配置变化使旧测试失效，保存后清空浏览器配置输入 |
| 集群总览 | 集群/namespace 选择；Node 就绪/异常、Namespace、Pod/异常 Pod、三类 Workload、Service、Warning 数量；CPU/内存用量及覆盖数；手动/自动刷新；活动告警、查看审计和关联业务服务入口沿用现有页面并传递集群上下文 |
| 总览资源标签 | Node、Namespace、Pod、Workload、Service、Event；搜索、筛选、分页；Node/Pod 页内详情可展开收起，显示状态、IP、重启、条件、事件和有权查看的关联服务器 |

默认 60 秒后台采集，页面每 30 秒查询缓存状态，可选 30/60 秒或关闭；
标注“周期采集”，不称实时。后台页面暂停轮询，手动刷新合并同集群进行中
任务。切换集群/namespace/账号取消旧请求，隔离迟到数据。未采集、采集中、
失败、过期、权限不足、部分清单、真实空列表分别展示；未知为“—”，完整
空清单才为 0；旧数据带最后成功时间和过期标记。

### 架构与安全评审

协调者承担项目管理、UI 和前后端方案，独立架构/QA 只读复核后条件通过；
前后端实现、QA 环境验收和运维待确认后逐页面推进。

现有 DiagnosticGrant 绑定单资产、最多三个 namespace，只提供 Pod/Event/
三类 Workload 有限摘要。新建独立集群连接、清单和访问授权领域，不能扩宽
旧 grant/transport，不能把摘要 150 条/12,000 字符限额当完整清单，不能将新
kubeconfig 自动提供给 AI。复用会话、AES-GCM、业务服务、资产、审计和通知。
现有 `require_admin` 实际接受三角色，管理操作须另校验真实管理员会话，
不允许应急 Token 或 AI 身份配置集群。

- kubeconfig 后端受限 YAML 解析：大小/深度/别名/重复键限制，显式选择
  context，只保留其内嵌 CA、静态 Token 或专用只读客户端证书/私钥。
  表单 API Server 必须与所选 context.server 规范化一致。
- 拒绝 exec、auth-provider、tokenFile、本地 CA/证书/私钥路径、代理、冒充、
  跳过 TLS 及未知插件；不运行 kubectl，不读取平台文件。
- 强制 HTTPS、CA 链/主机名/有效期验证。管理员批准 IP/DNS API 目标，
  每次解析检查全部地址并固定实际连接目标；阻断回环、链路本地、元数据及
  平台内部管理目标，拒绝重定向，不提供通用 URL 代理。
- 规范化所选配置使用现有 AES-GCM、随机 nonce、key_version、绑定
  cluster_id/credential_revision 的 AAD 加密，元信息 revision 独立，不因改名
  或周期调整破坏解密。主密钥由服务器管理；无 kubeconfig/
  密文/Token/私钥读取或下载接口，不回显、不进入错误正文和日志。
- 连接测试分 TLS、版本、身份、读取权限、Metrics API。使用专用最小只读
  身份，发现已知管理员、写/Secrets/exec/proxy 权限拒绝激活；身份/自权限
  检查不可用或不完整时待授权，不把一次 GET 成功当成最小权限证明。
  检查是当时证据，不是永久安全证明，后台仍强制固定读取路径并持续重检。
- 只允许 get/list Nodes、Namespaces、Pods、Services、core Events、
  apps/v1 三类 Workload、metrics.k8s.io nodes/pods 及版本发现；
  官方自身份/自权限 Review POST 仅接入校验使用，不是业务写操作。
  禁止 Secrets/ConfigMap 内容、日志、exec/attach/port-forward/proxy、
  watch、通用 API 转发及全部业务资源写操作。
- 失败区分网络/端口、超时、证书链/主机名/到期、认证 401、权限 403、
  版本不支持、限流和指标缺失；连接、授权、完整性、指标能力分别显示。
- 分别记录服务端、CA、客户端证书期限；Token 到期无法可信确定则“未知”。
  建议 30/7/1 天提醒；到期停止新采集，不自动续签、不降级 TLS。

### 数据模型

拟新增九张表，均采用 FK、稳定 UID、修订号和明确唯一约束：

| 表 | 关键字段 |
| --- | --- |
| `kubernetes_clusters` | id、唯一 name、endpoint/context、service_id、lifecycle、connection/authorization_status、version/capabilities、各类到期、采集周期/新鲜度、revision、检测/成功时间、脱敏 error_code |
| `kubernetes_cluster_credentials` | 唯一 cluster_id、auth_type、encrypted_config、nonce、key_version、credential_revision、identity_hint、rotated_at；读取 DTO 不含密文 |
| `kubernetes_cluster_access` | 唯一 user_id/cluster_id、namespace_scope（all/selected）、namespaces、can_view_cluster_resources、granted_by、revision；空范围默认无权限 |
| `kubernetes_collection_runs` | cluster_id、凭据 revision、状态、起止时间、各 kind 完整性/错误、指标覆盖、租约、trace_id；单集群合并刷新 |
| `kubernetes_resource_snapshots` | run_id、cluster_id、kind、namespace、UID、name、resource_version、observed_at、白名单状态投影；run/kind/UID 唯一，不存 raw spec |
| `kubernetes_metric_samples` | cluster/run、kind/UID/namespace、sample_time/window、CPU cores、memory bytes、allocatable、source；缺值 NULL，目标/时间去重 |
| `kubernetes_node_asset_links` | 唯一 cluster_id/node_uid、asset_id、status、confirmed_by/at；名称/IP 仅绑定候选 |
| `kubernetes_alert_states` | cluster/rule、非空规范化 target_key、namespace/UID、episode、first/last_seen、state、active_alert_id、revision；cluster/rule/target_key 唯一维护当前状态，episode 递增，活动告警以该键+episode 唯一；不用含 NULL 的联合唯一约束去重 |
| `kubernetes_audits` | actor/session、cluster/namespace/kind/UID、action/outcome、trace_id、时间、poll_group/count；无凭据和原始正文 |

复用 users/AuthSession、CmdbService、assets、Alert/Timeline 和通知表。集群选择
已有业务服务，或在原业务/应用下按原权限创建 service_type=kubernetes_cluster
服务；不建平行 CMDB、不伪造 Linux 资产。Node 绑定不自动新建资产/SSH 凭据
或授予权限；跨域链接需要两侧可见，并携带业务/应用/服务/资产关联 ID。
连接停用/归档保留历史 FK，密钥清除和记录保留遵循平台保留策略。

### 集群告警的兼容改造

Alert、DiagnosticJob、RootCauseAnalysis、Incident 当前均要求非空 asset_id。
不能把集群异常挂在虚构服务器上：拟扩展 Alert.target_type/cluster_id/
namespace/resource_uid，只有 Kubernetes 目标允许 asset_id 可空；
CHECK 必须按 target_type 验证合法目标组合，不只是任一 ID 非空。

所有告警列表、计数、详情、搜索、通知、审计、恢复统一目标鉴权：
有权资产目标 OR 有权 cluster 且有权 namespace 目标；namespace 为空的
集群级告警须单独集群资源权限。NULL asset 不等于全局可见，资产全权限
不等于所有集群权限，可选 Node 资产关系不能替代 cluster/namespace ACL。

旧资产型诊断/故障在不兼容目标上显式阻断并保留管理员结果通知，不入队假
资产，不自动把清单 kubeconfig 提供给 AI。本期不宣称新增集群级自动根因
分析、故障转换或工单目标泛化。此项改造必须回归原资产告警完整链路。

### 数据、指标、告警规则

- 各类资源独立分页、UID 去重，resourceVersion/continue 保持一致；410 重采
  该类，不拼接不同批次冒充完整清单。跨 kind 不是原子快照，显示时间窗。
  超时/页数/字节/对象限额为 partial；仅有权范围完整才能报告精确总数，
  否则“已观测 N 条”。403、缺失和失败不能为零。
- 用量来自 Metrics API，缺少 metrics-server/API 显示未接入，不以 requests/
  limits 或平台本机指标代替。CPU=sum(有效节点 cores)/sum(相同节点
  allocatable CPU)；内存=sum(working set)/sum(相同节点 allocatable memory)。
  标注单位、sample_time/window/source 和覆盖 X/Y，不直接平均百分比。
- namespace 用户仅得到有权 Pod 用量，不泄漏 Node、全局 IP/数量/指标。
  Pod 异常区分持续 Pending、Failed/Unknown、Waiting reason 和重启增长，
  正常 Succeeded 不算故障，历史累计重启不等于当前异常。
- 告警包含 NodeNotReady、异常/重启 Pod、Workload 副本不足、Warning、
  连接失败和证书临期；阈值/持续时间可配置，按 cluster/rule/namespace/UID
  去重并记录复发 episode。Event 次数变化只更新同一异常，不反复通知。
  仅新鲜完整的相应状态证据能判恢复，Event 消失/TTL 到期、采集失败、撤权
  或指标缺失不能恢复；人工关闭保持原门禁，通知复用 outbox。
- 建议新鲜度 max(3×周期,180 秒)；投影/运行保留 7 天，指标原始 7 天后小时
  汇总保留 30 天，审计 180 天，均是可配置的待确认默认值。

### 接口设计

统一前缀 `/api/v1/kubernetes`，仅平台接口，不是 Kubernetes 通用代理：

| 方法/路径 | 作用 |
| --- | --- |
| GET `/clusters`、`/clusters/{id}` | 有权列表/脱敏配置，搜索/状态/生命周期/分页 |
| POST `/cluster-tests` | 管理员检测未保存配置，短时 test_id/分步结果，不存明文 |
| POST `/clusters` | 配置/context/service_id/test_id；成功预测试回执和摘要验证后加密保存 |
| POST `/clusters/{id}/tests` | 检测已存配置，版本、身份摘要、权限矩阵、证书和指标能力 |
| PATCH `/clusters/{id}` | 元信息、周期、停用/归档，If-Match revision，不绕测试换目标 |
| PUT `/clusters/{id}/credential` | 先测后轮换、CAS revision、废止旧采集，无明文 GET |
| GET `/clusters/{id}/overview` | namespace/run_id；scope/complete/时间/新鲜度/指标覆盖/错误 |
| GET `/clusters/{id}/resources/{kind}` | kind 白名单、namespace/cursor/limit/search/status/run_id |
| GET `/clusters/{id}/resources/{kind}/{uid}` | 只读投影及有权关系，UID 选择，不接收 API 路径 |
| GET `/clusters/{id}/metrics`、`/clusters/{id}/events` | 有界时间窗、namespace/UID、样本单位/时间/完整性 |
| POST `/clusters/{id}/refresh`、GET `/clusters/{id}/collections/{run_id}` | 202 后台刷新/状态，合并任务/限频，无远程写操作 |
| GET/PUT `/clusters/{id}/access` | 管理员授权范围，revision 和审计 |
| GET/PUT `/clusters/{id}/service-link`、`/clusters/{id}/nodes/{uid}/asset-link` | 管理员维护服务/资产关系，验证两侧权限 |
| GET `/clusters/{id}/audits` | 有权访问历史，管理变更进入现有统一审计 |

响应含 trace_id；错误为 code、中文 message、安全 required_action。
平台 401/403/404/409/422/429 分别为登录/操作权限/隐藏目标/冲突/输入/限频；
上游认证失败写入测试 steps，不让上游 401 被误当平台登录失效。
游标绑定集群、namespace、run 和授权 revision。

### 权限方案

| 操作 | admin | operator | auditor |
| --- | --- | --- | --- |
| 接入/轮换/停用/关联/访问授权 | 真实管理员会话 | 禁止 | 禁止 |
| 读取 | 所有登记集群 | 显式授权范围 | 显式授权范围 |
| 手动后台采集 | 允许、限频 | 有权范围、限频 | 禁止；只读已有快照 |
| 自动查询快照 | 允许 | 有权范围 | 有权范围 |
| 凭据下载/业务资源写操作 | 禁止 | 禁止 | 禁止 |

内部能力拟为 kubernetes.connection.manage/read/refresh/access.manage，
映射原角色加对象授权，不顺带重构平台 RBAC。operator/auditor 默认无集群
权限，资产/SSH/业务服务权限不自动继承。Node/Namespace/全局统计额外检查
can_view_cluster_resources；资产链接还检查原资产权限。
页面/详情/刷新审计；自动轮询按会话/集群/namespace/动作聚合首末时间/次数，
人工和拒绝逐条记录。停用/撤权/轮换废止缓存/后台租约，返回前再次鉴权。

### 开发计划

1. 接入页：先测后实现模型/迁移、加密解析、测试连接和授权；覆盖恶意配置、
   TLS/SSRF、多 context、过期/轮换/并发、401/403/脱敏；开发候选交 PM 验收。
2. 总览页：分页、详情、Metrics、筛选/刷新；验证目标隔离、UID、迟到数据、
   过期/partial/403、410、缺失指标；真实受控集群验收，不只跑 mock。
3. 关联闭环：业务服务、Node 资产、集群告警、通知/审计；验证无服务器绑定、
   namespace 越权、并发去重、复发/恢复、诊断分流及原资产告警回归。
4. 安装/测试/构建仅在 192.168.10.17 隔离 Docker，不使用 WSL/本地容器，
   不改其他业务、不备份；前端测试/构建和后端权限/迁移/集成通过后提交
   GitHub，依据本次 PM 确认后的页面发布安排部署。

一期排除：Master/Node 增删、扩缩容、升级、备份恢复、清理、Helm、
工作负载修改/删除、终端 exec、AI 执行。技术依据为 Kubernetes 官方
kubeconfig、RBAC、Resource Metrics Pipeline 和 API 分页规范：

- https://kubernetes.io/docs/concepts/configuration/organize-cluster-access-kubeconfig/
- https://kubernetes.io/docs/reference/access-authn-authz/rbac/
- https://kubernetes.io/docs/tasks/debug/debug-cluster/resource-metrics-pipeline/
- https://kubernetes.io/docs/reference/using-api/api-concepts/

## Fair Kubernetes Read-only Collection (2026-11-16)

The Kubernetes collector divides its existing 150-item and 12,000-character
operation limits among the authorized namespace/action groups. Workloads
reserve a share for each of Deployments, StatefulSets and DaemonSets. A busy
event stream or truncated Deployment list cannot consume another group's
item or evidence allowance. Page sizes remain bounded to 1..50, and errors
are retained per resource; cancellation, revocation, TLS verification,
40-second deadlines and total response-byte limits remain enforced.

Truncated evidence is still `partial`, never a successful complete inventory.
Nine evidence keys prove that all three actions produced evidence in all three
namespaces, not that every resource was returned. Empty successful responses
remain distinct from failed requests. The existing grant API, encrypted
ServiceAccount credentials, asset permissions and immutable audit records
remain unchanged; no schema or frontend change is needed.

Operational setup uses a dedicated ServiceAccount and namespaced Roles with
`get`/`list` for Pods, Events, Deployments, StatefulSets and DaemonSets only.
Validate the actual ServiceAccount identity and TLS, including negative
permission checks, before storing its bounded Token and CA through a real
administrator session. Credentials and real environment configuration do not
belong in this repository. Token expiry does not imply automatic renewal;
renewal requires an authorized administrator and a new TokenRequest.

## Diagnostic Authorization Asset Boundary (Released 2026-10-24)

Diagnostic authorization listings and audit history use the caller's visible
asset set. Manually requested alert diagnostics retain the requesting username
and recheck that user's current enabled role, temporary-password state, and
asset assignment before queue claim, during the lease guard, and before result
finalization. Revoked access cannot continue collection or produce a successful
outcome; automatic system-triggered diagnostics remain governed by the
dedicated read-only grant.

An alert/job asset mismatch is sealed before any connection. Unified audit
output filters diagnostic authorization records for scoped users, while
unmapped-alert notifications keep their existing global operational behavior.
This release changes only eight backend authorization files and tests; it adds
no schema, UI, credential, or production configuration change. It was published
to `http://192.168.10.17:8088/` after isolated Docker verification (`10/10`
scope tests, `72/72` diagnostic/alert/recovery regression, Ruff and compileall).
Production remains on schema `20261024_44`; frontend and PostgreSQL were not
restarted. Rollback material is stored at
`/opt/linux-ops-platform/.backup/release-diagnostic-scope-20261024224641`.

## API Probe Authorization Boundary

Probe reads and actions use the caller's current visible asset set. Assigned
users need an active link between that exact asset and service, and an optional
API must belong to that service. Shared service visibility grants neither access
to another asset's probes nor permission to edit shared CMDB metadata.

The same SQL scope filters counts, pagination and latest results. Historical
runs independently validate their asset, service, API, application and business
context. Empty scopes, revoked grants and unlinked relations fail closed.
Disabled assets retain authorized history but cannot be probed. Existing
administrator CIDR policy, target-IP checks, sensitive-address blocking,
GET/HEAD-only transport and auditor read-only restrictions remain unchanged.
No schema, endpoint or frontend change is required; release status remains in
the authoritative workspace context.

## Service Fingerprint Enhancement (Candidate 2026-10-24)

Service vulnerability scans now retain a bounded Banner read from the target's
loopback TCP listener when Bash and `timeout` are available. The probe is
read-only, capped at 512 bytes and 16 TCP listeners per asset, normalized to
256 printable characters, and never probes UDP or non-numeric listeners.
Failure to read a Banner does not fail the scan and does not create a finding
by itself.

Knowledge packages may optionally declare `service_banner_keywords` for an
affected package. A service finding still requires the existing listener,
process, executable, installed-package, and vendor-advisory evidence chain;
keywords only narrow a mapped service match. A Banner can never confirm a CVE
on its own, and existing backport/manual-confirmation rules remain unchanged.
The task details and vulnerability evidence drawer expose the bounded service
fingerprint. This candidate adds no table, migration, permission, or write
operation and is not published until PM explicitly requests release.

## Current Architecture (2026-10-15)

The authoritative release/development status remains in `../../.codex/project.md`. Durable diagnostic jobs and recovery verification are now released on production schema36. The earlier candidate/planned labels below are historical.

The released K8s connector extends the existing alert and diagnostic-authorization tabs without adding menus. Production is on schema37. One asset has one transport-specific authorization and a monotonically increasing revision; existing Linux grants default to `linux`. K8s uses a separate cluster-mapping asset with no manual SSH credential and cannot convert an existing Linux grant. The diagnostic queue, cancellation, leases, immutable outcomes and mandatory notification outbox are shared, not duplicated.

This first connector only reads scoped Pods, Deployments, StatefulSets, DaemonSets and core Events. It uses fixed namespaced GET requests, pinned literal-IP HTTPS with an administrator-supplied CA, and dedicated ServiceAccount tokens encrypted together with their CA. API identity and permissions are enforced by Kubernetes; local JWT subject/expiry checks and administrator RBAC confirmation are not signature verification or proof that the identity has no extra privileges. Secrets, raw configuration, logs, nodes, exec, proxy, watch and all writes are unavailable. Only reviewed status projections reach evidence; resource messages, annotations, environment values and raw responses do not.

The total operation, each request, pagination, items, bytes and evidence size have hard limits. Every page/read rechecks grant revision, expiry, lifecycle and queue fencing. Incomplete results are explicitly partial/failed. Configuration and errors never return tokens, CA contents or encrypted values. Changing target, identity or CA requires a different token, not resubmission of the retained secret. Migration37 is additive over36; downgrade is refused once any K8s authorization exists to prevent loss of transport metadata. The release is published at `http://192.168.10.17:8088/`; actual cluster access, SMTP delivery and browser visual acceptance still require separate verification.

## Current Product Boundary (2026-10-03)

The authoritative scope is maintained in `../../.codex/project.md`. Current delivery focuses on alert reception, diagnosis, mandatory administrator notifications, human handling, verified recovery and retained records, plus the separate vulnerability subsystem. The AI is strictly read-only in every path; human approval cannot grant it write or dispatch permissions. Earlier controlled-execution roadmap entries below are historical and superseded.

The implementation closes legacy terminal AI execution (including approved records and WebSocket dispatch). Missing dedicated diagnostic authorization blocks collection before asset credential access or SSH. The existing alert detail exposes reception, diagnosis, notification, human handling, recovery verification and records. The released notification implementation described below supports SMTP delivery once administrators configure the channel; recovery verification, Docker and Kubernetes connectors are released with the same read-only boundary. Linux observation policies do not replace restricted target identities, and real target authorization remains an operational prerequisite.

The isolated `/preview` SQLite seed refuses non-preview paths, traversal and existing databases. Examples are explicitly labelled as demonstrations and contain no real target credentials or collected evidence. Testing and preview run only in isolated Docker on `192.168.10.17`; production changes require a separate explicit PM release instruction.

### Durable Diagnostic Jobs (Candidate 2026-10-09)

Alert ingestion now commits its receipt, receive notification, diagnostic job and timeline without SSH. Each job binds the asset and dedicated authorization revision at admission; absent authorization records a failed outcome immediately rather than waiting for future permission. A database admission lock bounds 500 active jobs and two shared slots enforce global concurrency across processes. Ninety-second leases fence every connection/action/read and finalization against stale workers.

At most three attempts retry only trusted transient transport failures or interrupted workers. Every attempt has separate immutable evidence, grant read audit and mandatory result outbox. Running cancellation requests interrupt reads but retain the slot until transport cleanup or fenced lease recovery; cancellation never deletes evidence or claims no execution after an interrupted read. Actual admin/operator sessions, exact alert-ID confirmation and a reason are mandatory for enqueue/cancel; auditors and break-glass tokens cannot write.

The existing alert page displays current state, retry time, cancellation pending and bounded job/attempt history. Attempts filter by job_id before server pagination. Migration31 adds jobs/admission/slots and nullable analysis links, preserving old evidence/notification links. This section describes the historical queue candidate; the current production release is documented at the top of this file. Kubernetes/Docker connectors and recovery verification are later released stages, while browser visual acceptance remains a separate requirement.

### Dedicated Linux Diagnostics (Released 2026-10-07)

The existing activity-alert page adds a dedicated diagnostic-authorization tab, not a new menu or PageKey. Only actual administrator sessions may grant/revoke scoped, expiring authorization; private keys have separate AES-GCM storage and never reuse manual SSH credentials. The Linux connector accepts only a pinned host and administrator-installed non-root forced-command gateway with six finite observation actions. Revalidation interrupts further reads on revoke, revision, expiry, lifecycle or target/key changes. Previous reads and attempted grant revisions remain evidence; partial/failed outcomes still enter administrator notification outbox. Gateway protocol is not proof of target permissions; installation and independent denial checks remain the target administrator's responsibility.

This stage's separate Docker preview contained observations from a temporary isolated non-root gateway, explicitly labelled DEMO and never production evidence. Kubernetes, Docker, durable diagnostic jobs and recovery verification were delivered in later releases; this historical stage itself only covered the Linux connector. PM authorized publication on October 7; production migration30, bounded file/resource hashes, data/configuration preservation and authenticated read-only checks passed at `http://192.168.10.17:8088/`. Browser visual acceptance remains unverified because tooling security policy blocked access; publication is not a claim of visual acceptance. Installation/API contracts are in `deployment.md`; detailed test and delivery state is maintained only in the authoritative workspace project context.

### Administrator Notifications (Released 2026-10-03)

The existing alert page gains SMTP configuration and delivery history. Receipt and diagnostic-result notifications are enqueued transactionally with alert evidence, including failed/unauthorized diagnosis. Valid signed alerts that cannot map to an enabled asset retain a separate blocked-mapping notification and replay receipt; they never trigger arbitrary-target SSH. TLS certificate validation is mandatory. SMTP passwords use the existing AES-256-GCM vault and are never returned to the browser.

The outbox uses a unique event key, bounded batches, conditional lease claims, interrupted-worker recovery and five total attempts with exponential backoff. Missing/disabled configuration retains blocked rows without consuming send attempts. Stable Message-ID reduces duplicate handling but cannot guarantee exactly once: SMTP acceptance followed by a database crash, or partial recipient refusal, can cause repeat deliveries. Terminal failures need human escalation; no secondary channel is claimed.

Config and retry require system-admin privileges. Acknowledgment requires a real admin/operator login session; break-glass Bearer and auditor cannot mark a message viewed. Delivery success only means all intended recipients were accepted by SMTP, not reading, confirmed root cause or verified recovery. Historical alert evidence is not backfilled silently. Released to `http://192.168.10.17:8088/`; production checks passed and the channel still requires SMTP/recipient configuration. Detailed release evidence is maintained only in the authoritative project context.

API: GET/PATCH `/api/v1/alert-notification-config`; GET `/api/v1/alert-notifications?offset=0&limit=50`; GET `/api/v1/alerts/{id}/notifications`; POST `/api/v1/alert-notifications/{id}/retry`; POST `/api/v1/alert-notifications/{id}/acknowledge`. History is bounded to 100 rows per alert and 100 per global page. Public records expose safe correlation fields, never authentication secrets, raw mail bodies or worker claim tokens. Migration `20261003_28` adds configuration, outbox, nonce receipts and audit tables over `20260925_27`.

## Identity

- Name: `app-linux-vuln-sentinel`
- Chinese name: Linux 智能综合运维平台
- Platform positioning: Linux Intelligent Integrated Operations Platform. Operations is the primary product line; security is a subsystem.
- Current domain: Security Operations Center. The existing application remains intact inside this center.
- Type: Full-stack Linux intelligent integrated operations platform; current delivery focus is the Security Operations Center
- Target environment: Linux
- Status: Linux security operations platform MVP implemented and verified with Docker Compose

## Platform Domain Map

The formal Linux platform contains twelve centers:

1. Unified Operations Workspace
2. Service Catalog and CMDB
3. Monitoring and Observability
4. Alerting and Intelligent Early Warning
5. Incident, Ticket, and SLO
6. Automation and Inspection
7. Release, Configuration, and Change
8. Backup and Disaster Recovery
9. Network, Domain, and Certificate
10. Security Operations
11. Integration, Agent, and Cloud Resources
12. Platform Administration

Windows support remains out of scope. New operations capabilities are added as a subsystem, secondary page, shared service, or connector within these centers unless an architecture review proves that no existing boundary applies.

The existing `app-linux-vuln-sentinel` implementation belongs to Security Operations. Its asset, credential, task, audit, Web SSH, knowledge, and AI capabilities remain usable while shared responsibilities are extracted behind stable contracts. Existing data and working behavior will not be discarded or rewritten.

## Unified Operations Model

The platform business loop is: business and service modeling; metric, log, and trace collection; synthetic checks, alerts, and trend prediction; impact analysis; incident and ticket handling; AI-assisted root cause analysis; human confirmation or approval; controlled automation; monitoring and synthetic verification; postmortem, audit, and knowledge capture.

All new persistence and API designs must preserve the relevant identifiers: `business_id`, `application_id`, `service_id`, `api_id`, `asset_id`, `alert_id`, `incident_id`, `ticket_id`, `task_id`, `change_id`, `deployment_id`, and `trace_id`. Every feature review must cover CMDB relationships, unified identity and authorization, correlation identifiers, alerts, tasks, audit, retention, and deployment impact.

## Delivery Contract

Implementation proceeded through staged page and capability deliveries. Following the PM instruction on September 15, 2026, development continued across remaining approved Linux platform modules without stopping at individual page gates; final validation is performed at platform level.

## Mandatory Architecture Decisions

### Vulnerability Decisions

Vendor security advisories are authoritative. Generic version ranges are supporting evidence only. When a vendor backport cannot be inferred reliably, the finding is marked as requiring manual confirmation. Every conclusion carries an evidence chain and deterministic confidence level.

### Domestic Intelligence Sources

CNVD and CNNVD use signed offline packages as the primary ingestion path. Signature, trusted issuer, manifest, and SHA-256 validation occur before staging. Any failure rejects the complete import. Online sources remain secondary and cannot independently create a confirmed finding.

### Credential Protection

SSH secrets use AES-256-GCM authenticated encryption with a unique nonce per record and contextual AAD. Encryption keys remain outside the database in a server-side secret manager. Browser APIs return identifiers, metadata, and masked values only.

### Scan State Machine

```text
QUEUED -> SCANNING -> AGGREGATING -> COMPLETED
                     |              -> FAILED
                     +--------------> CANCELLED
```

A rerun creates a new task linked to its parent and never overwrites historical evidence. Scans are read-only and non-destructive by default.

### Knowledge Base Releases

Imported data enters staging before validation and approval. Production knowledge is published as an immutable version, can be rolled back in one action, and exposes source health, synchronization progress, counts, duration, and errors. Every scan records its knowledge base version.

### AI Agent Boundary

The vulnerability AI remains scoped to security triage and recommendations. All AI assistants are strictly read-only: human approval cannot enable execution, and AI output never enters the manual SSH command channel. Dedicated diagnosis identities, scoped structured tools and sanitized evidence are required for future collection. Deployment-configured model providers retain their existing configuration; no new external data flow is introduced by this stage.

## Roles

- PM: requirements and acceptance, owned by the user
- Project Manager: progress, risks, and stage boundaries
- Architect: architecture review and written decisions
- UI Designer: seven-page interaction and visual design
- Frontend Developer: React and Ant Design implementation
- Backend Developer: API, worker, knowledge base, and persistence
- QA Engineer: test design and stage validation
- DevOps Engineer: active after the PM requested Docker deployment
- Deployment baseline: Linux Docker Engine with Docker Compose; React/Nginx, FastAPI, and PostgreSQL migrate together as one stack

## Stage 4 Architecture Review: Scan Tasks

- Review result: approved. Scan orchestration is separated from the Vulnerability Details page and preserves immutable run history.
- State machine: `queued -> scanning -> aggregating -> completed/failed/cancelled`; reruns create a new task linked through `rerun_of_id`.
- Evidence: each finding stores source, advisory, installed version, fixed version, conclusion, and confidence. Vendor advisories can produce confirmed findings; uncertain backports and supplemental sources require manual confirmation.
- Safety boundary: SSH collection is read-only and does not elevate privileges, write remote files, install packages, exploit vulnerabilities, or apply remediation. A task fails when no selected asset can be collected, preventing a false zero-finding success.
- Reports: completed runs expose an auditable text report and retain the asset and knowledge-release snapshots used by the scan.
- Current limitation: service scans inventory listening services; banner-specific service CVE matching is deferred to a later scanner capability.
- Delivery verification: Ruff, 28 backend tests, 8 structure tests, 12 frontend tests, TypeScript/Vite build, SQLite and PostgreSQL migrations, Docker end-to-end verification, and desktop/mobile visual checks passed.
- Stage gate: Stage 5 Vulnerability Details must not begin before PM accepts the Scan Tasks page.

## Stage 6 Architecture Review: Dashboard

- Review result: approved. The dashboard is a read-only operational projection and does not duplicate or mutate source records.
- API boundary: `GET /api/v1/dashboard` returns asset health, vulnerability severity and conclusions, scan health, active knowledge release, recent scans, and the most affected assets in one bounded response.
- UI boundary: the first screen supports rapid triage and routes operators to Scan Tasks, Vulnerability Details, and Knowledge Base for focused work.
- Data integrity: all counts are calculated from normalized assets, immutable findings, scan history, and published knowledge releases. No new table or migration is required.
- Safety: the page exposes no remediation or AI execution action. Scans remain read-only and manual-confirmation findings remain visually distinct.
- Delivery verification: Ruff, 32 backend tests, 8 structure tests, 17 frontend tests, TypeScript/Vite build, PostgreSQL migration, Docker end-to-end verification, and desktop/mobile visual checks passed.
- Stage gate: Stage 7 AI Agent must not begin before PM accepts the Dashboard page.

## Stage 7 Architecture Review: AI Agent

- Review result: approved. AI triage is isolated behind a provider interface; the current provider is deterministic and runs locally.
- Data boundary: analysis uses stored vulnerability evidence only. No finding, asset data, credential, or model prompt leaves the deployment domain.
- Advice lifecycle: generated recommendations preserve an evidence snapshot and transition from `pending_review` to `approved` or `rejected`.
- Execution boundary: approval accepts the recommendation but never executes it. The API exposes `can_execute: false` and has no remediation-dispatch endpoint.
- Extensibility: external providers and encrypted per-provider API keys may be added later without changing the recommendation contract; they are disabled in this release.
- Delivery verification: Ruff, 35 backend tests, 8 structure tests, 19 frontend tests, TypeScript/Vite build, SQLite and PostgreSQL migrations, and Docker end-to-end verification passed.
- Verification limitation: automated desktop/mobile screenshots were blank because local browser automation was restricted; PM visual acceptance remains required.

## Stage 8 Architecture Review: Vulnerability Lifecycle

- Review result: approved. Immutable scan findings are separated from mutable vulnerability-case status and append-only audit history.
- Lifecycle: operators can record open, pending verification, ignored, or time-bounded risk acceptance; only a completed read-only rescan can mark a case fixed.
- Verification evidence: a fixed case records the verification scan, observed remediated version, fixed time, and all prior scan and knowledge-version snapshots.
- Query contract: the default list returns active cases and folds repeated scans by asset and CVE; exact asset ID, severity, conclusion, and disposition filters can be combined.
- Deletion boundary: normal business UI cannot physically delete findings. The administrator endpoint accepts only test cleanup or compliance expiry purposes and retains a deletion audit snapshot.
- Stage gate: Knowledge Base coverage transparency must not begin before PM accepts this Vulnerability Details update.
- Delivery verification: Ruff, 40 backend tests, 8 structure tests, 22 frontend tests, TypeScript/Vite build, historical-data migration, PostgreSQL migration, and Docker end-to-end verification passed.

## Stage 9 Architecture Review: Knowledge Coverage Transparency

- Review result: approved. Coverage is computed from the active immutable release and synchronization history; it does not claim the configured source list is complete vulnerability coverage.
- Visibility: every configured distribution or source exposes advisory count, latest advisory, last successful synchronization, mode, health, and stale status, including sources with no published data.
- Scheduling policy: configured online vendor sources show a recommended daily 02:00 synchronization and four-hour critical-intelligence checks. CNVD, CNNVD, and sources without stable APIs remain signed offline-package sources.
- Publication safety: packages are signature-checked and structurally validated before activation. A failed update retains the prior active production release and raises a source health alert.
- Decision authority: vendor advisories remain authoritative; uncertain vendor backports continue to produce `manual_confirmation` findings.
- Stage gate: stop after Knowledge Base delivery for PM acceptance before opening another page stage.
- Delivery verification: Ruff, 42 backend tests, 8 structure tests, 23 frontend tests, TypeScript/Vite build, PostgreSQL migration, and Docker end-to-end verification passed.

## Stage 10 Architecture Review: Linux Service Vulnerability Detection

- Review result: approved. Service findings require a read-only evidence path from listening socket to process, executable, installed package, native package version comparison, and matching vendor advisory.
- False-positive boundary: a port number, process name, or banner is not sufficient to confirm a vulnerability. An unmapped service produces inventory evidence only and no fabricated vulnerability finding.
- Result integrity: multiple sockets owned by the same affected package are consolidated into one asset and CVE result, while all listening endpoints remain in its evidence.
- Safety: collection uses SSH read-only commands and never elevates privileges, writes remote files, probes an exploit, or changes a service.
- Known limitation: an unprivileged account may not see process metadata owned by another user. Those services remain visibly unmapped and are not assessed until the account has normal read access.
- Stage gate: stop after the Scan Tasks page enhancement for PM acceptance before opening another page stage.
- Delivery verification: Ruff, 45 backend tests, 8 structure tests, 24 frontend tests, TypeScript/Vite build, PostgreSQL migration, and Docker end-to-end verification passed.

## Stage 11 Architecture Review: openEuler Official Intelligence

- Review result: approved. The adapter is restricted to the openEuler official HTTPS API and validates response size, structure, CVE identifiers, advisory identity, product release, and fixed RPM evidence before publication.
- Publication model: fetched data is staged in memory, validated completely, merged by advisory identifier, and published as an immutable release in one database transaction. Failure retains the previous production release and records a source alert.
- Accuracy boundary: each fixed package records its applicable openEuler release and service pack. Scans skip announcements for a different product release, and native RPM comparison remains the final version check.
- Scheduling: synchronization aligns to 02:00 Asia/Shanghai and repeats every four hours for critical-intelligence checks. Manual synchronization uses the same validation and publication path.
- Coverage disclosure: this stage ingests the newest bounded batch incrementally and does not claim historical full coverage. CNVD/CNNVD and sources without stable APIs remain signed offline packages.
- Stage gate: stop after the Knowledge Base page update for PM acceptance before connecting another distribution.
- Delivery verification: Ruff, 51 backend tests plus the final targeted product-version test, 8 structure tests, 25 frontend tests, TypeScript/Vite build, PostgreSQL migration, Docker end-to-end verification, and a live official-feed publication passed. The active release contains 346 openEuler CVE records from the latest 20 official advisories, with 2026-09-05 as the newest advisory date.

## Stage 12 Architecture Review: openEuler Historical Backfill

- Review result: approved. Historical ingestion is a persistent `queued -> running -> completed/failed/cancelled` job with a durable page cursor.
- Resumability: the cursor advances only after a complete page validates and publishes. Failures and service restarts retain the current page and expose a resume action.
- Concurrency: only one historical job may be active, and scheduled openEuler synchronization skips while it runs.
- Operations: the Knowledge Base page shows page and announcement totals, published CVE records, percentage, errors, cancel, and resume controls.
- Publication safety: every page uses the existing stage-validate-publish path; failures retain the active production release. Findings continue to use vendor advisory authority and manual confirmation for uncertain backports.
- Scope boundary: other distribution feeds and domestic signed-package imports remain deferred by PM decision. No full live backfill is started automatically.
- Stage gate: stop after this Knowledge Base enhancement for PM acceptance before starting the Reports page.
- Delivery verification: Ruff, 56 backend tests, 8 structure tests, 26 frontend tests, TypeScript/Vite build, PostgreSQL migration `20260907_08`, and Docker end-to-end verification passed. Three containers are healthy at the acceptance endpoint.

## Stage 13 Architecture Review: Reports Center

- Review result: approved. A report is a derived immutable snapshot linked to one completed scan; regenerating creates a new record and never overwrites scan evidence or earlier reports.
- Lifecycle: `queued -> generating -> completed/failed`; failed reports can be retried while preserving their audit history.
- Evidence: each snapshot stores the asset list, knowledge version, severity summary, findings and current disposition state. PDF and Word files are generated locally and carry a SHA-256 digest.
- Access and audit: report APIs require the existing administrator token. Downloads append operator, time and action to the report audit history; no normal delete endpoint is exposed.
- UI: operators can filter by asset, format and status, preview report evidence, generate PDF/Word from completed scans, retry failures and download completed files.
- Stage gate: stop after Reports Center delivery for PM acceptance before starting Server Monitoring Center.
- Delivery verification: Ruff, 58 backend tests, 8 structure tests, 27 frontend tests, TypeScript/Vite build, rendered PDF and Word visual inspection, PostgreSQL migration `20260907_09`, container-local document generation, and Docker end-to-end verification passed.

## Planned Shared Operations Pages

- Server Monitoring Center: SSH agentless read-only collection first, covering availability, CPU/load, memory/Swap, disk/inode, network, uptime, processes, systemd, Docker, trends, abnormal rankings, thresholds, duration, recovery notifications and maintenance windows. A lightweight agent and Prometheus or VictoriaMetrics are later scale paths.
- Web SSH: xterm.js connects only to a backend WebSocket SSH gateway. Credentials are decrypted server-side and never reach the browser. The first stage includes connection lifecycle and session audit; recording, bastions and separately authorized file transfer remain later extensions.
- AI terminal assistant: supports analysis-only, assisted operation and controlled execution. Context is redacted before inference, the model cannot access credentials, and medium/high-risk commands require per-command confirmation or approval.
- Updated order after Reports Center acceptance: Server Monitoring, Web SSH and session audit, AI terminal assistant and confirmed execution, then Security Events and Alerts. Other distribution intelligence feeds and domestic signed-package imports remain deferred.

## Stage 14 Architecture Review: Server Monitoring Center

- Review result: approved. Monitoring is split into per-asset policy, immutable metric snapshots, current alert state, and append-only monitoring events.
- Collection boundary: the backend decrypts an asset credential only for the SSH connection and runs a fixed set of bounded, read-only Linux commands. The browser receives normalized metrics and never receives credentials or raw SSH output.
- Coverage: each snapshot can include availability, CPU/load, memory/Swap, disk/inode, network counters, uptime, top processes, systemd services, and Docker containers. Optional systemd or Docker access failure does not fabricate data or fail core collection.
- Alert lifecycle: CPU, memory, Swap, disk, inode, load, and availability must remain abnormal for the configured duration before triggering. Maintenance windows suppress new events; recovery is recorded separately when enabled.
- Scheduling: credential-bound assets are collected at a server-side interval, defaulting to 300 seconds. The first pass waits one full interval so a backend restart does not immediately fan out SSH connections.
- Scale path: this phase is SSH agentless and sequential. A lightweight agent and Prometheus or VictoriaMetrics remain the planned path for higher collection frequency or larger fleets.
- Stage gate: stop after Server Monitoring Center delivery for PM acceptance before starting Web SSH and session audit.
- Delivery verification: Ruff, 62 backend tests, 8 structure tests, 28 frontend tests, TypeScript/Vite build, migration `20260907_10`, and Docker end-to-end verification passed. All three containers are healthy at the acceptance endpoint.

## Stage 15 Architecture Review: Web SSH and Session Audit

- Review result: approved. HTTP management endpoints retain bearer authentication; WebSocket connections use a random 30-second, single-use ticket sent in the first frame rather than the URL.
- Credential boundary: the browser submits only an asset identifier. The backend decrypts the assigned credential in memory and passes it directly to Paramiko; tickets, APIs, and audits never contain credential material.
- Host identity: Asset Management probes a candidate key for independent administrator verification and exact confirmation. Interactive SSH loads only the database-registered key into temporary Paramiko HostKeys with RejectPolicy; unknown, changed, or stale host/port bindings fail closed.
- Session controls: terminal size and input frames are bounded. Idle timeout, maximum duration, connection cap, operator disconnect, and restart recovery prevent abandoned sessions.
- Audit contract: asset, operator, client address, timestamps, lifecycle status, sanitized failure type, and byte counters are retained. Command contents are intentionally not recorded.
- Scope boundary: AI assistance, command approval, file transfer, bastions, and session recording remain deferred. Stop after this page for PM acceptance.
- Delivery verification: Ruff, 67 backend tests, 8 structure tests, 30 frontend tests, TypeScript/Vite build, migration 20260908_11, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 16 Architecture Review: Data Lifecycle Correction

- Review result: approved. Connectivity and execution status remain unchanged; assets now use a separate `enabled / disabled / archived` lifecycle and terminal scan tasks use an independent archive flag.
- Evidence boundary: normal business operations never physically delete scan, vulnerability, report, monitoring, or terminal audit evidence. Archived records are hidden by default and can be restored.
- Operational boundary: disabled or archived assets cannot enter new scans, monitoring collection or scheduling, connectivity checks, or Web SSH sessions.
- Test cleanup: only `test` environment assets can be physically cleaned after dependency preview, a recorded reason and operator, and exact second confirmation. Shared scans are rejected, while the independent cleanup audit survives deletion.
- UI: Asset Management supports lifecycle views, enable/disable, archive/restore, and guarded test cleanup. Scan Tasks supports current, archived, and all views with archive/restore for terminal tasks.
- Stage gate: stop after lifecycle correction delivery for PM acceptance before starting the AI terminal assistant.
- Delivery verification: Ruff, 71 backend tests, 8 structure tests, 33 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260908_12`, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 17 Architecture Review: Terminal Assistant and Unified Workspace

- Review result: approved. The existing Dashboard is upgraded in place as the Linux security operations workspace; no duplicate overview page is introduced.
- Dashboard projection: archived assets are excluded, disabled assets are separated, and enabled assets are classified as online, offline, or uncollected from their latest monitoring snapshot. Resource exceptions are ordered first. Vulnerabilities use the latest effective asset and CVE state.
- Monitoring semantics: SSH agentless collection is explicitly near-real-time. The workspace exposes resource trends, active alerts, scan activity, knowledge freshness, and per-server operating and vulnerability posture without claiming second-level telemetry.
- Assistant boundary: terminal output is redacted before local inference and the assistant never receives credentials. Analysis-only returns no executable commands. Assisted suggestions are auditable; controlled commands require exact human confirmation and the backend WebSocket independently rejects unapproved execution.
- Audit boundary: AI suggestions, review decisions, reviewers, timestamps, risk and dispatch state are retained. Ordinary terminal input remains outside command-content auditing. A dispatched command is not treated as verified remediation; the separate validation step remains visible.
- Stage gate: stop after this combined page delivery for PM acceptance before starting Security Events and Alerts. Other distribution feeds and domestic signed-package imports remain deferred.
- Delivery verification: Ruff, 74 backend tests, 8 structure tests, 34 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260908_13`, and Docker end-to-end verification passed. All three containers are healthy.
- PM consolidation: the standalone Server Monitoring page and navigation entry were removed because its operator view is fully covered by the unified Dashboard. Monitoring collection, policies, snapshots, alerts, history and backend APIs remain active as Dashboard data services.
- PM terminal layout decision: the Remote Terminal page no longer lists or requests session audit history. The SSH terminal and AI assistant now fill the available workspace; only server selection, connect and disconnect controls remain above them. Backend connection-lifecycle records are retained for ticket enforcement, timeout and concurrency controls, but are not exposed on this page.

## Stage 18 Architecture Review: Navigation Framework and Confirmation Interaction

- Review result: approved. Existing pages are grouped under six expandable primary modules: Workspace, Resource Center, Operations Center, Security Center, Events and Audit, and Knowledge and AI. Undeveloped modules are not rendered.
- Navigation behavior: the active page is highlighted, its primary group remains expanded, the desktop sidebar can collapse as a whole, and mobile navigation remains an overlay drawer. Server Monitoring stays consolidated into the Dashboard and is not restored as a standalone entry.
- Confirmation contract: destructive asset cleanup and controlled terminal execution display the required phrase directly. Leading and trailing whitespace is ignored, while case and phrase content remain exact. Frontend enablement and backend validation use the same rule.
- Safety boundary: incorrect phrases remain disabled or are rejected by the backend. AI cannot approve or execute its own command; exact human approval and the independent WebSocket approval check remain mandatory.
- Stage gate: stop after delivery for PM acceptance before starting Security Events and Alerts.
- Delivery verification: Ruff, 74 backend tests, 8 structure tests, 35 frontend tests, TypeScript/Vite build, Docker end-to-end verification, and migration `20260908_13` passed. All three containers are healthy.

## Stage 19 Architecture Review: Security Events and Alerts

- Review result: approved. The page projects monitoring events, failed scans, knowledge synchronization failures and current vulnerability cases into one operational queue without modifying source evidence. Archived assets are excluded.
- Disposition lifecycle: open, acknowledged, in progress and manually closed states are stored as append-only records with operator, reason and time. Source recovery is displayed independently from manual closure.
- Filters: operators can combine asset, severity, source, disposition and date filters. Event identifiers are stable for each source record.
- Monitoring policy: thresholds, sustained duration, recovery notification and maintenance windows use the existing monitoring policy API and are configured from the alerts page after removal of the standalone monitoring page.
- Safety boundary: this page cannot run remediation or terminal commands. Vulnerability findings, scan results and monitoring events remain immutable evidence.
- Stage gate: stop after delivery for PM acceptance before opening another module.
- Delivery verification: Ruff, 77 backend tests, 8 structure tests, 36 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260909_14`, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 20 Architecture Review: Scheduled Scans

- Review result: approved. Scheduled scans are a separate Security Center page and create new immutable scan tasks through the existing read-only state machine.
- Rules: operators can schedule a daily time in `Asia/Shanghai` or a fixed interval in hours, pause or resume a plan, and inspect linked task history.
- Asset boundary: disabled, archived or missing assets cannot be added to or re-enable a plan. Invalid due plans fail closed and are disabled to avoid repeated execution.
- Evidence boundary: each run retains its asset snapshot, knowledge release and result independently; pausing a plan never deletes historical tasks.
- Stage gate: stop after delivery for PM acceptance before opening another module. Other distribution feeds and domestic signed-package imports remain deferred.
- Delivery verification: Ruff, 81 backend tests, 8 structure tests, 37 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260909_15`, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 21 Architecture Review: Linux Baseline and Compliance

- Review result: approved. The page runs a versioned built-in Linux security baseline against enabled assets through bounded SSH read-only commands.
- Lifecycle: `queued -> scanning -> aggregating -> completed/failed/cancelled`; terminal tasks can be rerun as new immutable records.
- Evidence: each task retains its asset snapshot, policy version, observed and expected values, severity, result, timestamps and execution log.
- Safety boundary: the page cannot alter configuration or dispatch remediation commands. Disabled and archived assets are rejected.
- Initial coverage: SSH root login, SSH password authentication, host firewall, time synchronization and audit service. Broader CIS profiles remain a later extension.
- Stage gate: stop after delivery for PM acceptance before opening another page.
- Delivery verification: Ruff, 84 backend tests, 8 structure tests, 38 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260909_16`, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 22 Architecture Review: Server Exposure Surface

- Review result: approved. Enabled assets are inspected through a bounded SSH read-only `ss` snapshot; no external port probing is performed.
- Lifecycle: `queued -> scanning -> aggregating -> completed/failed/cancelled`; reruns create new immutable task evidence.
- Evidence: protocol, bind address, port, process, interface scope, collection source and conclusion are retained with the asset snapshot and methodology version.
- Correctness boundary: binding all interfaces is marked as potential exposure requiring firewall and external reachability confirmation, never as proven Internet exposure.
- Safety boundary: disabled and archived assets are rejected. Weak-password testing and active network probing are explicitly outside this stage.
- Stage gate: stop after delivery for PM acceptance before opening another page.
- Delivery verification: Ruff, 87 backend tests, 8 structure tests, 39 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260909_17`, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 23 Architecture Review: Managed Password Risk

- Review result: approved. Password credentials already stored by the platform are assessed locally in backend memory against a versioned policy.
- Lifecycle: `queued -> assessing -> aggregating -> completed/failed/cancelled`; reruns create new immutable evidence.
- Evidence: credential name, username, asset count, triggered rule identifiers, risk level, policy version and timestamps are retained. Password values, hashes, lengths and derivable fragments are never persisted or returned.
- Safety boundary: no SSH authentication, password spraying, dictionary attempts or remote account interaction occurs. Private-key credentials are excluded.
- Initial rules: minimum length, character variety, common passwords, username inclusion and repeated characters.
- Stage gate: stop after delivery for PM acceptance before opening another page.
- Delivery verification: Ruff, 90 backend tests, 8 structure tests, 40 frontend tests, TypeScript/Vite build, fresh SQLite migration, PostgreSQL migration `20260909_18`, and Docker end-to-end verification passed. All three containers are healthy.

## Stage 24 Architecture Review: Unified Audit Log

- Review result: approved. Existing append-only audit evidence is projected into one read-only page without introducing a second audit store.
- Sources: event dispositions, asset lifecycle and compliant cleanup, vulnerability dispositions, report operations and AI command approvals.
- Query: source, operator, exact action and date filters with stable pagination and newest-first ordering.
- Safety boundary: credential material, terminal context and ordinary terminal input are excluded. The API requires the administrator token and offers no mutation endpoint.
- Stage gate: stop after delivery for PM acceptance before opening another page.
- Delivery verification: Ruff, 92 backend tests, 8 structure tests, 41 frontend tests, TypeScript/Vite build, PostgreSQL migration `20260909_18`, unified audit API checks and Docker end-to-end verification passed. All three containers are healthy.

## Stage 25 Architecture Review: Patch and Change Center (completed)

- Review result: approved for a staged read-only scope. The page derives patch and remediation advice from immutable vulnerability findings and links each item to its asset, CVE, package, current version, target version, vendor source and evidence chain.
- Safety boundary: every item defaults to `pending_approval` with `execution_enabled=false`. This stage exposes no approval, installation, upgrade, restart, rollback or dispatch endpoint. AI may generate advice but cannot execute it.
- Verification boundary: remediation effectiveness must be established by a subsequent rescan; a target or fixed version alone is not proof of remediation. Original scan evidence remains immutable.
- Data scope: the current endpoint reads the latest 200 findings; aggregation by latest valid asset+CVE state will follow the existing vulnerability lifecycle. Real sources for other distributions and domestic signed package imports remain deferred.
- Stage gate: target tests, full backend/structure verification, frontend target tests, build, migration and Docker checks pass; stop for PM acceptance before starting another page.
- Delivery verification: backend 94 tests, structure 3 tests, frontend target 3 tests, Ruff, TypeScript/Vite build, PostgreSQL migration `20260909_18` and Docker end-to-end verification passed.

## Stage 26 Architecture Review: Patch Approval and Rescan Verification

- Scope: a human operator can approve a patch recommendation with an exact confirmation phrase; approval moves the linked vulnerability case to `pending_verification`.
- Safety boundary: approval records intent only. No package installation, service restart, remote command, automatic dispatch or AI execution is exposed.
- Verification: the existing read-only rescan path remains the only route to `fixed`; the original finding and evidence chain remain immutable.
- UI boundary: the confirmation phrase is visible, whitespace is normalized server-side, and the approve action is disabled until the exact phrase is entered.
- Stage gate: run full backend, frontend, migration and Docker verification before PM acceptance.
- Delivery verification: Ruff, 94 backend tests, 3 structure tests, target frontend tests, TypeScript/Vite build, PostgreSQL migration `20260909_18` and Docker end-to-end verification passed.

## Stage 27 Architecture Review: Patch Advice Aggregation

- Scope: patch advice is deduplicated by `asset_id + cve_id` using the newest finding; historical scan count and latest scan metadata remain visible.
- Correctness boundary: aggregation changes presentation only and never overwrites immutable findings or evidence. Disposition status continues to come from the vulnerability case.
- Stage gate: target tests, full verification, build and Docker checks must pass before PM acceptance.
- Delivery verification: 7 target backend tests, Ruff, TypeScript/Vite build, PostgreSQL migration `20260909_18` and Docker end-to-end verification passed.

## Stage 28 Architecture Review: AI Agent Multi-provider Keys

- Scope: retain the local rules provider and expose disabled external provider entries for OpenAI, DeepSeek and Qwen. External providers require an administrator-configured API key.
- Secret boundary: API keys are encrypted server-side with the existing AES-256-GCM credential vault. The browser receives only an eight-asterisk mask and never receives plaintext.
- Execution boundary: adding a provider key does not enable direct remediation or command execution. AI recommendations still require human review and `can_execute=false`.
- Stage gate: run full backend, frontend, migration and Docker verification before PM acceptance.
- Delivery verification: 5 AI provider backend tests, 2 AI Agent frontend tests, Ruff, TypeScript/Vite build, PostgreSQL migration `20260911_19` and Docker end-to-end verification passed.

## Stage 29 Architecture Review: AI Provider Key Validation and Enablement

- Scope: administrators can validate that a configured provider key decrypts correctly and enable or disable the provider without changing the local default engine.
- Network boundary: validation is local decryption only and explicitly reports `network_called=false`; no vendor endpoint is contacted in this stage.
- Secret boundary: responses contain only masked state and never return plaintext or ciphertext. Disabled providers cannot be selected for triage.
- Stage gate: target tests, full verification, build, migration and Docker checks must pass before PM acceptance.
- Delivery verification: 98 backend tests, 2 AI Agent frontend tests, Ruff, TypeScript/Vite build, PostgreSQL migration `20260911_19` and Docker end-to-end verification passed.

## Stage 30 Architecture Review: AI Provider Configuration Audit (completed)

- Scope: provider key configuration, local decryption validation, enablement and disablement are recorded in the existing unified audit log with operator, provider, action, result and timestamp.
- Secret boundary: audit rows never contain API keys, ciphertext, terminal content, prompts or model responses.
- Operator handling: operator values are normalized for surrounding whitespace before validation and audit persistence.
- Delivery verification: AI Provider API 7 tests, audit log API 2 tests, backend full suite 98 tests, Ruff, TypeScript/Vite build, migration `20260914_20` and Docker end-to-end verification passed. Three containers reported healthy; provider audit responses contain no plaintext key material.
- Stage result: implementation and platform-level verification are complete.

## Stage 31: AI Provider Audit Visibility (completed)

- Architecture review: reuse the administrator-only unified audit endpoint with exact source filtering. No new database table, migration or mutation endpoint is introduced.
- UI: AI Agent opens a read-only configuration audit dialog on demand, with server-side pagination, mobile horizontal scrolling, empty state and retryable errors. Configuration, validation and enablement records do not include key material.
- Scope: preserve local inference and human approval boundaries. Dashboard is already implemented and is not rebuilt. External inference and deferred intelligence sources remain unchanged.
- Verification: AI Agent and unified audit tests passed in the Docker Compose workspace. TypeScript, frontend production build and Docker deployment verification passed; the later platform full suite also passed.

## Stage 32: System Administration Runtime Status (completed)

- Scope: administrator-only read-only runtime status for database connectivity and engine, migration revision, monitoring and knowledge synchronization intervals, terminal limits and SSH host-key verification, plus explicit scan, AI and credential security boundaries.
- Safety boundary: the endpoint never returns database URLs, credentials, master keys, token values, provider keys or mutable configuration controls. Database probe errors degrade to `unavailable` without exposing exception text.
- UI: the System Administration page presents service state, terminal policy and security boundaries with retryable loading; it does not claim server monitoring is second-level real-time.
- Delivery verification: backend target test 1 passed, frontend target tests 2 passed, Ruff, TypeScript, Docker build and deployment verification passed. The system status endpoint reports the active migration without exposing secrets.
- Delivery verification: backend target test 1 passed, frontend target tests 2 passed, Ruff, TypeScript, Docker build and deployment verification passed. Three services remained healthy and migration `20260914_20` stayed active.

## Stage 33: Service Vulnerability Matching Enhancement (completed)

- Scope: extend the existing read-only service inventory path with vendor-advisory matching when service product and version evidence is available.
- Correctness: vendor security advisories remain authoritative; generic version ranges are supporting evidence only. Unknown product mapping, backport ambiguity and incomplete banners remain `manual_confirmation`, never confirmed by version comparison alone.
- Source boundary: no new online feed is enabled in this stage. Other distribution sources and domestic signed packages remain deferred.
- Delivery verification: service matching target tests passed (`8 passed`) with Ruff; full backend validation passed (`101 passed`).

## Stage 34: Automation and Change Workspace (completed)

- Scope: add a unified read-only workspace for existing scheduled scans and patch/change recommendations.
- Execution boundary: the workspace only aggregates queues; scan execution remains read-only and patch actions require explicit human confirmation. No remote command or AI direct execution is exposed.
- Data boundary: schedules and immutable findings are read through existing APIs; no duplicate task or evidence store is introduced.
- Stage gate: targeted frontend test, TypeScript, full validation and Docker checks must pass before PM acceptance.

## Stage 35: Production Multi-user Authentication (completed)

- Scope: browser users authenticate with username and password. Passwords use Argon2id hashes, while opaque server sessions store only SHA-256 token digests and are delivered through `HttpOnly`, `SameSite=Lax` cookies.
- Authorization: administrators manage users and sessions, operators perform daily work, and auditors are read-only. Disabled users lose active sessions; the last active administrator and self-disable paths are protected.
- Audit boundary: successful and failed logins are recorded, and business operators are derived from the authenticated server identity. Browser-supplied operator names are not trusted.
- Production boundary: HTTPS enables secure cookies, HSTS and CSP. `API_ADMIN_TOKEN` remains an audited break-glass and deployment-verification path, not an interactive login method.
- Delivery verification: backend full suite 109 tests, structure 8 tests, authentication frontend 7 tests, Ruff, TypeScript, Vite production build and both Compose configurations passed. Docker password login, current-user lookup, logout revocation, masked secrets and migration `20260915_21` were verified with healthy services.

## Stage 36: Service Catalog and CMDB (completed)

- Review result: approved. The first Service Catalog and CMDB stage is hosted incrementally in the existing application behind a dedicated `/api/v1/cmdb` domain and one secondary page. Existing asset, authentication and unified-audit contracts are reused so the domain can later be extracted as a shared platform service without rewriting data.
- Page scope: browse and maintain business systems, applications, services, APIs and server relationships in one page. The initial experience includes hierarchical search, lifecycle filters, detail editing, and service-to-asset link or unlink actions. Existing assets may remain explicitly unassigned; migration must not invent ownership.
- Persistence: add `cmdb_businesses`, `cmdb_applications`, `cmdb_services`, `cmdb_service_apis`, `cmdb_service_assets` and append-only `cmdb_change_audits`. Use the existing 36-character UUID convention. Cardinality is business 1:N application, application 1:N service, service N:M asset, and service 1:N API.
- Correlation identifiers: entity primary keys are the canonical `business_id`, `application_id`, `service_id` and `api_id`; relationship responses retain the existing `asset_id` and include ancestor IDs. Business codes are globally unique, while application, service and API codes are unique within their parent scope.
- Relationship contract: one durable row per `service_id + asset_id` stores role, state, linked time and unlinked time. Unlinking changes state and emits audit evidence instead of deleting the relationship history. One asset may host multiple services and one service may span multiple assets.
- API recommendation: `GET /cmdb/tree`; collection and item `GET/POST/PATCH` routes for `/cmdb/businesses`, `/cmdb/applications`, `/cmdb/services` and `/cmdb/apis`; `POST /cmdb/services/{service_id}/assets`; and `PATCH /cmdb/service-assets/{relation_id}`. No ordinary physical-delete endpoint is included.
- Authorization: administrators and operators may maintain catalog records and relationships; auditors remain read-only. Archive, restore and any future compliance cleanup are administrator-only. Operators are derived from authenticated server sessions. `owner_user_id` represents accountability only; row-level authorization and multi-tenancy are deferred.
- Audit: create, update, archive, restore, link and unlink actions append entity type, entity ID, action, before/after snapshots, operator user ID, username snapshot, time and `trace_id` to `cmdb_change_audits`. The existing unified audit endpoint projects these records rather than creating a second audit system.
- Retention: master records use `active`, `disabled` and `archived` lifecycle states. Archived records, relationship history and audit evidence are retained by default, with no automatic purge before a platform retention policy is approved. CMDB records never store SSH credentials, provider keys or other secrets.
- Migration: create one Alembic revision after `20260915_21` containing additive tables, foreign keys and indexes only. Existing assets, scans, findings, reports and terminal evidence are neither altered nor backfilled. Existing APIs remain compatible, and SQLite plus PostgreSQL migration tests and a production backup are required before Docker acceptance.
- Deferred boundaries: dependency topology, teams and organizations, configuration-item versioning, cloud discovery, telemetry bindings and automatic discovery remain later work. Alerts, incidents, tickets, tasks, changes and deployments will add nullable correlation IDs and immutable display snapshots when their domain stages are implemented.
- Stage gate: after UI review, implement only the Service Catalog and CMDB page and its backend contracts, migration and tests. Permission, audit, compatibility and Docker verification must pass before PM acceptance or work on another platform center begins.
- Delivery verification: backend full suite 117 tests, structure 8 tests, frontend full suite 56 tests, Ruff, TypeScript and the Vite production build passed. A pre-migration PostgreSQL backup and SHA-256 digest were created; migration `20260915_22`, all three healthy containers, the business-to-API hierarchy, durable service-asset relationships, unified audit projection and sensitive-data checks passed Docker acceptance.

## Stage 37: Unified Workspace and CMDB Impact View (completed)

- Architecture review: approved. Extend the existing Dashboard as a read-only operational projection of current CMDB context; do not add a standalone monitoring page, duplicate CMDB data, or a migration.
- API scope: extend `GET /api/v1/dashboard` with current asset-to-business, application and service summaries using `asset_id`; preserve `business_id`, `application_id` and `service_id` for future alert, incident and ticket correlation.
- Data rules: archived ancestors and unlinked service-asset relations are excluded from current impact views. Assets without an active relation are explicitly labeled `未编目`; immutable vulnerability, scan and monitoring evidence is unchanged.
- UI scope: add service context to the Dashboard server table and a business impact panel aggregating resource state, active alerts, pending vulnerabilities and hosted services. Navigation only opens the existing CMDB or vulnerability pages.
- Security boundary: reuse the authenticated read-only API, expose no credentials, keys or audit internals, and keep SSH agentless collection labeled as near-real-time.
- Stage gate: target tests first, then Ruff, TypeScript, production build, full suite and Docker Compose verification before PM acceptance; no next platform-center page before this gate.
- Delivery verification: backend 118 tests and Ruff passed; Dashboard and CMDB frontend tests passed (CMDB rerun with a 15-second target timeout due to the existing 5-second first-test budget), TypeScript/Vite production build passed, and Docker Compose rebuild plus deployment script completed with all three containers healthy and `/api/v1/dashboard` returning 200.

## Stage 38: Service Observability Foundation (completed)

- Architecture review: approved. Add one service-centric read-only page and `/api/v1/observability/services`; reuse current CMDB relationships, SSH agentless snapshots, active alerts and current vulnerability state without restoring the retired standalone server-monitoring page.
- Status contract: healthy means all observable enabled assets are online with no active resource alert; degraded means partial availability or active alerts; unavailable means all observable enabled assets are offline; unobserved means no current usable sample or only disabled assets.
- Data boundary: only active CMDB ancestors and relations and non-archived assets participate. Preserve `business_id`, `application_id`, `service_id` and `asset_id`; do not mutate or duplicate monitoring, alert, scan or vulnerability evidence.
- UI scope: operational metrics plus search, business and status filters, followed by an exception-first table showing hosted assets, resource peaks, alerts and severe/high vulnerability counts. Data remains explicitly near-real-time, not second-level real-time.
- Security and delivery: authenticated read-only access for all existing roles, no secret or execution surface, no migration; target tests precede one full test/build/Docker gate.
- Delivery verification: backend full suite 120 tests and Ruff passed; frontend full suite 57 tests, TypeScript and Vite production build passed; Docker Compose rebuild completed with PostgreSQL, backend and frontend healthy, migration `20260915_22` retained, and the deployment verification chain passed.

## Stage 39: Login and Main Workspace Visual Refresh (completed)

- Scope: preserve username/password authentication, HttpOnly session cookies, role permissions and navigation behavior while refreshing the login screen and primary workspace chrome.
- UI: responsive two-panel login layout with explicit security posture and internal deployment status; branded AppShell with page context, search affordance and compact user role metadata; mobile drawer navigation remains available.
- Security: no access-token input, credential rendering or authentication protocol changes.
- Delivery verification: AccessGate and AppShell target tests (5) passed, TypeScript and Vite production build passed, Docker Compose rebuild completed with all three services healthy, and deployment verification remained green at `http://localhost:8088`.

## Stage 40: Login Companion States (completed)

- Scope: update only the login page inside the existing two-panel layout; AppShell and the main workspace remain unchanged for the next gated phase.
- Interaction: the CSS-only companion supports idle, input, closed-eyes, loading, failure, success, welcome and wave states. Focus, submit/loading, successful authentication and failed authentication drive the state machine; hover triggers the wave state.
- Animation boundary: no animation library is introduced. Motion uses CSS `transform` and `opacity` transitions/animations and remains responsive on mobile.
- Security: username/password authentication, HttpOnly session cookies and existing error handling are unchanged; no token, password or key is rendered.
- Delivery verification: AccessGate target tests (3) passed, TypeScript and Vite production build passed, Docker Compose rebuild completed with all three services healthy, and deployment verification remained green at `http://localhost:8088`.

## Stage 41: Reference-Inspired Login Scene (completed)

- Reference boundary: borrow the supplied CareerCompass page's split composition, large geometric character scene and restrained form rhythm without copying its branding, imagery or source.
- UI: replace the single login mascot with a multi-character geometric scene while retaining the eight login state labels and state-driven feedback. CSS shapes and `transform`/`opacity` motion are used without an animation dependency.
- Security: authentication endpoints, HttpOnly session cookies, username/password flow and sensitive-data boundaries remain unchanged.
- Delivery verification: AccessGate target tests (3) passed, TypeScript and Vite production build passed, Docker Compose rebuild completed with all three services healthy, and deployment verification remained green at `http://localhost:8088`.

## Stage 42: Fullscreen Dynamic Login Scene (completed)

- Scope: keep the existing username/password authentication contract and update only the login page presentation.
- UI: remove the centered card treatment; the split login layout now fills the browser viewport, with full-height intro and form regions and responsive mobile stacking.
- Motion: add continuous grid drift, staggered character breathing/drift, orbit and pulse atmosphere, plus reduced-motion support. Existing eight state labels and state-driven transitions remain intact.
- Security: no changes to authentication endpoints, HttpOnly cookies, password handling or sensitive-data rendering.
- Delivery verification: frontend production build passed in the Docker Compose build, and the rebuilt frontend served HTTP 200 at `http://localhost:8088`; Vitest and local TypeScript commands were not used as a passing signal in that verification run.
## 系统设置中心（2026-11-18，候选，未发布）

架构评审：设置中心使用当前 `settings` 页面路由，不另建管理系统。通用设置、
身份源和投递回执复用 `platform_settings`；登录策略、SMTP、模型密钥继续使用
原有存储和加密服务，配置审计复用 `cmdb_change_audits`。迁移不重置既有配置。
新增 `20261117_55` 只创建后台数据任务表，依赖前序资源快照迁移
`20261117_54`。本阶段不发布生产，也不修改生产配置或数据。

| 分类 | 已具备，继续复用 | 本次改造与新增 |
| --- | --- | --- |
| 基本 | 现有导航、页面及时间展示 | 平台名称、时区、密度、默认页面；登录用户读取无密钥偏好 |
| 连接与采集 | 资产端口/账号/密文、SSH 直连、监控调度 | 超时、心跳、网络重试、主机密钥策略、周期与范围的真实消费者 |
| 任务与执行 | 扫描、诊断、人工确认、终端会话 | 诊断并发动态伸缩、诊断/扫描时限、失败处理、终端限额和时限 |
| 通知 | SMTP 配置、加密密码、通知队列 | 加密 HTTPS Webhook、真实测试、按渠道回执、重试、跨午夜免打扰 |
| 认证 | 本地用户、会话、MFA | LDAP/AD、OIDC 登录及 TLS/签名校验、账号关联、限时预邀请与防锁出 |
| 安全 | 锁定、密码哈希、MFA 强制策略、会话撤销 | 密码长度/大写要求、会话空闲策略、活动续期与过期/撤销竞争保护 |
| AI | 已存运维模型、本地漏洞研判、密钥加密 | 真实模型测试、场景开关、历史数量、上下文范围、入出站及存储脱敏 |
| 数据与存储 | 监控历史、数据库、凭据主密钥 | 清理预览、后台执行/租约/审计、定时清理、加密备份及隔离恢复校验 |

UI：头像左侧齿轮进入独立设置页；八类目录、分类内顶部标签和分组表单，
使用灰色/青绿色。设置打开时保留来源页面挂载，返回恢复筛选、选中主机和
详情标签。个人 MFA/恢复码在头像“个人安全”；账号、角色及资产/SSH 授权在
“用户与授权”；审计和平台状态独立。不存在跳板/代理、平台默认 SSH 端口或用户。
用户组和自定义角色仍未实现，不把固定角色选择宣称为完整角色/用户组管理。

配置生效：

- 基本偏好：保存后通知当前浏览器更新；其他浏览器下次加载读取；默认页面仅在无导航历史时使用。
- SSH 参数：下一次连接读取；认证/主机密钥失败不重试；心跳应用于新建连接。
- 采集周期/范围：其他进程最多约 2 秒刷新，下一轮调度读取；不重启进行中的采集。
- 并发：约 2 秒刷新；降低并发保留运行中的工作、阻止超额新领任务。
- 扫描/诊断时限：在资产边界或只读采集授权检查点执行协作停止；不是所有模块的硬超时。
- 登录/会话策略：下次登录或鉴权读取，终端持续核验会话；只有实际转发的用户输入续期。
- 通知：新入队任务采用重试次数；每个渠道发送前重读开关、渠道与免打扰。
- AI：下次请求读取；不追溯删除已有回答中的历史上下文；AI 不获得写权限。
- 清理/备份：后台约 5 秒轮询；启用周期配置后按计划入队。清理仅作用于监控历史，保留最新快照及被证据引用的数据。

备份验证读取真实磁盘密文并校验 SHA-256，解密后在隔离 SQLite 重建表、恢复
数据，核对行摘要及外键；报告明确 `verification_target=isolated_sqlite`、
`native_engine_restore_verified=false`。备份不含原凭据主密钥，恢复必须保留
对应密钥。单份逻辑快照上限 16 MiB/100000 行，超限明确失败，不截断为成功。
这不等于 PostgreSQL/MySQL 原生容灾恢复；后者已取消，不纳入开发范围。

其余限制：LDAP/OIDC 协议已有真实库实现及隔离协议测试，尚无现场身份源端到端
验收；Webhook/模型/SMTP 测试调用真实传输，但不把 mock 协议测试当成现场投递。
漏洞助手支持管理员配置 OpenAI、DeepSeek 或通义千问，并用合成数据测试连接。
外发研判默认关闭；开启后仍须单独启用提供商。调用仅发送标准 CVE 编号、严重度
和结论类别，不发送资产名称、地址、包版本或证据。建议需要人工审核，不可执行，
也不会降低本地已有风险优先级。供应商异常时不保存建议、不静默改用本地模型。
本地漏洞研判和运维模型保持独立。通知为至少一次投递，不能保证恰好一次。

验证在 `192.168.10.17` 的独立 Docker 候选目录执行，生产数据库、环境文件和
运行容器未改动。后端目标回归 367 项通过、2 项跳过，Ruff 通过；前端目标回归
13 个文件、157 项全通过，最终样式调整后设置页 6 项复验和 TypeScript/Vite 构建
通过。隔离 PostgreSQL 6 项通过，覆盖迁移升级/回退、既有数据保留、并发认领、
超期恢复以及加密逻辑备份的隔离恢复验证。未做浏览器视觉验收或生产联调。

### 功能权限

复用 `platform_settings`，无需数据库迁移。管理员通过“用户与授权 → 功能权限”
创建用户组、自定义角色和用户直授权。有效权限为三者并集，操作包含查看，
审计员只读；独立的资产和 SSH 授权继续生效。API 在每次请求校验权限，菜单及
直达入口使用同一权限投影。新普通账号默认无业务权限；旧账号需显式纳管，
纳管后清空授权不会回退旧角色。修改策略使用版本检查并记录审计。

### 2026-11-20 页面辅助文案清理

本轮仅移除多个页面标题下重复的眉题/辅助标签，涉及资产、统一审计日志、业务服务、
凭据、故障与工单、知识库、服务/API 拨测、报告中心和漏洞详情。保留错误提示、
权限边界、人工确认、批准网段、厂商公告和数据可信度等业务语义；没有修改路由、
PageKey、接口、权限、数据模型或交互流程。

资产页定向 Vitest `18/18` 通过，TypeScript/Vite 生产构建通过。构建仍有既有大
chunk 警告。GitHub `main` 提交 `7106d20` 已发布；仅更新 frontend 静态资源并重建
frontend，backend、PostgreSQL、`.env`、Compose 和业务数据未修改。两个生产入口首页
返回 `200`，`/api/health` 返回 `{"status":"ok"}`，线上文件哈希与候选一致。

### 2026-11-20 安全与运维页面标题清理

本轮移除基线、弱口令、暴露面、补丁、定时扫描、扫描任务、服务器监控、综合总览和
个人安全页面标题下重复的眉题。业务边界仍由表格列、状态标签、操作按钮和错误提示
表达，未修改路由、PageKey、接口、权限、数据模型或业务逻辑。

受影响页面回归 `36/36` 通过，TypeScript/Vite 生产构建通过，仅有既有大 chunk 警告。
GitHub `main` 提交 `9f54fa6` 已发布；仅更新 frontend 静态资源并重建 frontend，
backend、PostgreSQL、`.env`、Compose 和业务数据未修改。两个生产入口首页返回 `200`，
`/api/health` 返回 `{"status":"ok"}`，三个容器均 healthy。

### 2026-11-20 Kubernetes 资源只读浏览发布

Kubernetes 集群总览现在包含 Node、Namespace、Pod、Deployment、StatefulSet、
DaemonSet、Service 和 Warning Event 的只读资源查看、筛选、搜索、分页和详情抽屉。
详情使用后端字段白名单投影，不展示 Secret、kubeconfig 或原始 spec；每次查看写入
审计，保持原有只读权限边界。

前端定向测试 `12/12` 通过；后端此前在 192.168.10.17 隔离 Docker 定向验证 `52`
项通过。生产已同步 3 个后端运行文件和前端构建产物，仅重建 backend/frontend，
未执行迁移，PostgreSQL、`.env`、Compose、真实 Kubernetes 集群和业务数据未修改。
两个生产入口首页返回 `200`，`/api/health` 返回 `{"status":"ok"}`，三个容器均 healthy。

### 2026-12-13 Kubernetes 只读诊断续期和告警证据

管理员在“监控告警 → 活动告警”中可查看 Kubernetes 授权待续期数量。页面每分钟检查一次，
按当前资产范围统计未来 6 小时内到期和已过期的启用授权。点击提醒进入筛选后的只读诊断授权列表。
管理员也可以从告警详情进入指定资产的授权列表。提醒仅在页面显示，不签发或自动更换 Token。

`GET /api/v1/diagnostic-grants?renewal_due=true` 保留已有资产可见范围和分页限制。
`POST /api/v1/diagnostic-grants/{asset_id}/renew` 要求管理员登录会话、当前修订号、
资产名称确认、原因、新 Token 和更晚的有效期。平台按原 ServiceAccount、CA、API 地址、
命名空间和动作逐项验证，只发送有上限的 GET。验证不通过、授权被撤销、目标变化或发生版本冲突时，
不会写入新凭据。成功后更新密文、修订号和授权审计记录，不需要数据库迁移。

诊断采集保留原时间、条数和证据长度上限，优先保留异常 Pod、工作负载与 Warning 事件。
摘要列出保留数量、已读取但省略的数量和重点对象。未读取的页不计入省略条数。
管理员通知引用摘要，分组证据保留在研判详情。证据不完整时仍标为部分完成。
告警处理、通知确认和恢复验证保持独立，均不会因续期自动完成。

在目标 Linux 服务器的隔离 Docker 中，后端 202 项定向测试、Ruff 和前端 TypeScript/Vite 构建通过。
前端七个套件首轮通过 110 项，修正测试样例名后剩余 1 项单独复测通过。
隔离 HTTPS 服务验证了证书拒绝、限定 GET 范围和成功后修订号递增。未使用生产令牌或向真实集群发起续期。

### 2026-12-13 只读诊断授权界面

在活动告警中点击待续期提醒即可筛选授权。列表按可用宽度排列服务器、状态与到期时间、采集范围和操作。
服务器名称左侧的箭头可展开脱敏凭据、指纹和更新记录。续期窗口集中展示原身份和读取范围，提交仍需管理员人工确认。
服务器隔离环境中 5 个前端套件共 50 项测试通过，构建成功。使用真实只读数据复核了 1366、1024、390 像素宽度下的筛选、详情、授权记录和续期弹窗。

### 2026-12-13 综合总览和活动告警

总览首行展示活动告警、当前待办、服务器状态、业务服务健康。Kubernetes 集群总览移到标题旁。
待办按严重程度排序，接口最多返回最近 12 条。资源趋势按接口返回的最近在线采样绘制，最多 24 条，未计算全平台平均值。
活动告警数沿用告警记录和触发中监控指标的合计口径。事件列表的总条数包含历史事件，受当前筛选条件影响。

同页来源、资产、标题、级别、处置和恢复状态相同的事件默认折叠。展开后按原始事件 ID 分别查看审计或提交处置。
切换到逐条显示后，刷新和翻页会保留显示模式。处置使末页变空时，列表自动返回最后一个有效页。
沿用现有权限。自定义权限策略管理的账号仍受事件接口访问限制，读取失败时可见错误和重试按钮。

服务器隔离 Docker 分批通过 6 个套件共 46 项不同的前端用例和生产构建。
使用真实只读接口在 1440、1024、390 像素下验证了总览跳转、列表展开、审计、处置弹窗和刷新。未提交真实处置。

## 工作区主题与布局

`frontend/src/styles.css` 中的 `--ops-*` 变量提供主色、选中态、底色、边框与文字颜色。应用入口将解析后的色值传给 Ant Design。导航、工作台切换和设置共用选中态，监控状态、告警等级和图表系列保留各自的语义色。

构建 `frontend/dist` 后，在有 Playwright 与 Chromium 的环境中运行 `node scripts/verify_workspace_visual.mjs`。可用 `PLAYWRIGHT_MODULE` 和 `CHROMIUM_PATH` 指定模块与浏览器。脚本离线加载构建产物，检查桌面导航、折叠后缩窄窗口、移动抽屉、设置分类与返回工作台。无需生产凭据。
