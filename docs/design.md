# 分布式视频下载器（video-bot-next）设计文档

- 版本：v0.16-r3
- 日期：2026-12-30
- 状态：已实现

## 变更记录

维护规则：每次修改本文档必须同步更新头部版本号与日期，并在下表追加一条记录（不删除、不覆盖历史条目）；条目需写明变更内容与涉及章节，便于后期溯源。

| 版本 | 日期 | 变更类型 | 变更内容 | 涉及章节 |
| --- | --- | --- | --- | --- |
| v0.1 | 2026-12-24 | 初版 | 编写初版设计文档：分布式架构、Redis Leader 选举、任务流/租约/回收器、Telegram Bot 与频道归档、yt-dlp 封装、部署与测试策略；初稿 Bot 交互使用 aiogram/Bot API 方案 | 全文 |
| v0.1-r1 | 2026-12-24 | 技术选型修订 | Telegram 交互由 aiogram/Bot API 改为 Telethon（MTProto）；Leader 使用 `bot_client`（`receive_updates=True`），Worker 使用 `upload_client`（`receive_updates=False`）；移除 50MB 限制与本地 Bot API Server 方案，MTProto 上传上限 2GB；任务字段改为 `result_document_id`；新增 Telethon 接入细节 | 1、2、3、4.2、5.1、6.2、7、11、12、15 |
| v0.2 | 2026-12-24 | 需求确认 | 确认六项需求：成品全部归档到固定唯一频道；>2GB 视频拒绝下载；支持播放列表/合集（统一 `batch`/`item` 模型、展开与聚合、级联取消、`partial` 状态）；每节点具备完整下载能力且 v1 仅支持 YouTube/X；Bot 指令配置 Cookies 并存 Redis；Docker Compose + 单机 Redis；历史记录存 Redis 保留 30 天；新增 `/cookies`、`/history`、7.6 与第 17 节 | 1、2、3、5、6、7、8、9、10、11、12、13、14、15、16、17 |
| v0.3 | 2026-12-24 | 需求补充 | Leader 节点同时支持下载与上传：Leader 运行完整 Worker 运行时并参与任务消费与上传；每个节点均有独立 `upload_client`，Leader 额外运行 `bot_client`；补充降级失主时 Worker 运行时不受影响 | 1、2、3.1、3.2、4.2、4.3、6.3、7.3、7.5、11、12、14、17 |
| v0.4 | 2026-12-24 | 需求补充 | Telegram Bot 改为单所有者模式：仅响应 `telegram.owner_id` 的私聊，其他用户/群/频道消息静默忽略；移除 `allowed_users`/`allowed_chats`/`admin_users` 与命令权限分级；`/history` 查询全部历史；同步更新安全与可靠性设计 | 1、2、3.1、5.1、6.2、7.1、7.2、7.6、9、11、12、17 |
| v0.5 | 2026-12-25 | 需求补充 | 下载清晰度默认取平台最大清晰度；新增 `/quality` 设置清晰度上限并存 Redis `vdl:settings`；超过 2GB 时按候选清晰度从高到低自动降级（最多 `max_downgrade_attempts` 次），降级后仍超限才拒绝；新增 7.7 清晰度设置，更新任务字段、配置、日志与测试 | 1、2、5、5.1、6.3、6.4、6.5、7.2、7.3、7.7、8、9、11、13、15、16、17 |
| v0.6 | 2026-12-25 | 文档规范 | 新增“变更记录”章节与维护规则，补录 v0.1～v0.5 历史变更，供后期溯源 | 文档头、变更记录 |
| v0.7 | 2026-12-25 | 需求补充 | 下载文件上传成功后立即删除；文件超过 2GB（含部分下载文件）立即删除，不等待任务结束或周期清理；删除失败记录告警并由清理器兜底 | 1、3.2、5.1、6.3、7.3、7.5、8、11、12、13、15、17 |
| v0.8 | 2026-12-25 | 真实联调修复与依赖补充 | 进度消息改为编辑 Bot 回复消息（不得编辑用户消息）；Cookies 校验要求至少一行合法 7 列并自动将空格分隔行转为制表符；yt-dlp 启用 `remote_components=["ejs:github"]` 且运行环境需内置 Deno（Docker 镜像已补充）；下载输出路径兼容音视频合并后的文件；`Requested format is not available` 归类为不可重试 `unsupported` | 5.1、7.6、8、12、14、15 |
| v0.9 | 2026-12-25 | 真实联调缺陷修复 | 修复 Telegram 视频预览被显示为正方形且时长为 00:00：下载完成后用 ffprobe 读取真实宽高与时长（含旋转处理，失败回退 yt-dlp 元数据），上传时显式传入 `DocumentAttributeVideo(w, h, duration, supports_streaming=True)`，不再依赖 Telethon 缺失 hachoir 时的 1×1 回退；任务 `meta` 增加 `width` | 5.1、7.3、7.5、8、15 |
| v0.10 | 2026-12-25 | 交互优化 | 进度消息标注当前阶段（下载中/上传中）与执行节点：单任务显示 `节点: <node_id> | 下载中/上传中 百分比`；批次消息展示运行中子任务的节点、阶段与百分比（如 `node-a(下载中 18%), node-b(上传中 50%)`）；`progress` JSON 增加 `node_id` 字段作为节点兜底 | 5.1、7.4、15 |
| v0.11 | 2026-12-25 | 部署调整 | Redis 改为单独部署并对外暴露服务：新增 `deploy/redis-compose.yml` 独立启动单机 Redis（AOF、密码认证、端口 `${VDL_REDIS_BIND:-0.0.0.0}:${VDL_REDIS_PORT:-6379}:6379`）；`deploy/docker-compose.yml` 仅保留 node 服务，通过必填 `VDL_REDIS_URL` 连接外部 Redis，并添加 `host.docker.internal:host-gateway` 便于同机访问 | 9、12、14、16、17 |
| v0.12 | 2026-12-25 | 新增子应用方案 | 新增独立只读 Web 监控子应用方案：FastAPI + 原生页面、简单 Token 访问控制、前端 2 秒轮询；监控集群主从节点、节点任务执行、任务队列、死信、历史记录与统计；独立目录、入口、Dockerfile 与 compose，不挂载主流程、不写 Redis；补充配置、项目结构、安全、可观测性、部署、测试与监控接口/页面设计 | 9、10、12、13、14、15、18 |
| v0.12-r1 | 2026-12-25 | 监控子应用实现 | 按 v0.12 方案完成监控子应用代码落地：新增 `src/vdl_monitor/`（配置、只读聚合、FastAPI 接口与 Token 校验、原生监控页面）、`pyproject.toml` 的 `monitor` 可选依赖与 `vdl-monitor` 入口、`deploy/Dockerfile.monitor` 与 `deploy/monitor-compose.yml`、监控聚合与接口单测；完成真实 Redis 联调，未改动主流程代码 | 9、10、14、18 |
| v0.13 | 2026-12-26 | Cookies 失败提示修复 | Cookies 未配置或失效时明确告知用户并给出配置方法：新增 `cookie_missing` 错误分类（不可重试），X 的 `Video #N is unavailable`、`No video could be found in this tweet` 等归类为 `cookie_invalid`；提交任务时若未配置 Cookies 立即在受理消息中提示；下载失败消息区分未配置/已失效并附 `/cookies set`、`/cookies test` 配置指引；`/cookies` 与 `/cookies test` 补充配置提示；Leader 进度循环扫描历史补发 Cookies 失败通知 | 5.1、7.4、7.6、8、12、15 |
| v0.14 | 2026-12-26 | Redis 超时兜底 | 避免 Redis 间歇性超时导致无主：Redis/节点/监控子应用统一加入共享 Docker 网络 `vdl-net`，使用 `redis://redis:6379/0`；Redis 客户端增加连接/命令超时、健康检查与有限重试，阻塞式 `XREADGROUP` 使用独立连接池；Leader 续约失败在安全宽限期内快速重试，仅 fencing 失败或宽限期耗尽才降级；follower 抢主采用指数退避抖动；选主回调后台化，Bot 启停超时且不阻塞选主；新增选主看门狗自动重建异常协程；Bot 会话按节点隔离；默认 `lease_ttl` 提升至 30s | 4.1、4.3、9、12、14、15 |
| v0.15 | 2026-12-27 | PO Token 集成 | 降低 YouTube “Sign in to confirm you're not a bot” 触发概率：依赖新增 `bgutil-ytdlp-pot-provider>=2.0.2` 且 `yt-dlp` 最低版本提升至 `2025.05.22`；`[download]` 新增 `pot_provider_url`，配置后向 yt-dlp 传入 `youtubepot-bgutilhttp:base_url`；`docker-compose.yml` / `docker-compose.hub.yml` 内置 `bgutil-provider` 服务；探测、展开、下载与 `/cookies test` 均透传该配置 | 8、9、14、15 |
| v0.16 | 2026-12-30 | 平台限制解除 | `yt-dlp` 最低版本提升至 `2026.12.12`（要求 Python >= 3.11）；取消仅 YouTube/X 的域名白名单，改为可选白名单 `platforms.supported`（留空允许所有 yt-dlp 支持的平台）；非 YouTube/X 平台按归一化域名标识并用于 Cookies 存储与任务记录；`/cookies set/del` 支持任意平台，`/cookies test` 支持 `[url]` 参数（非 youtube/x 必填）；提交时的未配置 Cookies 提示仅对 youtube/x 显示，其他平台在下载失败判定 Cookie 问题时提示 | 5.2、6.2、7.2、7.6、8、12、14 |
| v0.16-r1 | 2026-12-30 | 平台适配修复 | 依赖改为 `yt-dlp[curl-cffi]>=2026.12.12`，启用浏览器 TLS 指纹模拟（impersonate）能力；部分站点提取器自动要求 impersonation，缺失 `curl_cffi` 时会返回 HTTP 403 Forbidden（如 PornHub） | 8、12、14 |
| v0.16-r2 | 2026-12-30 | 构建兼容修复 | `curl-cffi` 额外依赖增加平台条件 `platform_machine != 'armv7l'`，解决监控镜像 `linux/arm/v7` 构建时 `cffi` 无预编译 wheel 导致编译失败；armv7 仅安装基础 `yt-dlp`（节点镜像仅构建 amd64/arm64，不受影响） | 14 |
| v0.16-r3 | 2026-12-30 | 构建平台调整 | 去除 `linux/arm/v7` 构建平台，节点与监控镜像统一只构建 `linux/amd64`、`linux/arm64`；依赖恢复为统一的 `yt-dlp[curl-cffi]>=2026.12.12`，移除 armv7 平台条件 | 14 |

## 1. 背景与目标

通过 Telegram Bot 与频道交互，接收视频链接，由多台部署了本服务的节点协同完成下载，并把成品统一归档到固定频道。

核心目标：

1. 基于 Python + yt-dlp 完成视频下载与必要的后处理（合并音视频等）。
2. 通过 Telegram Bot 接收任务、反馈进度、回传结果；所有成品归档到唯一固定的 Telegram 频道。
3. 支持多节点水平扩展，节点可随时上下线；每个节点（包括 Leader）具备完整的下载与上传能力。
4. 使用 Redis 做 Leader 选举：同一时刻只有一个主节点与 Telegram Bot 交互（由单实例接收并处理 Telethon 更新，避免重复消费更新与消息编辑竞争），并负责任务入队、调度、进度回写与故障回收；Leader 同时作为 Worker 参与任务消费、下载与上传。
5. Telegram 交互统一使用 Telethon 库（MTProto 协议），支持大文件上传、消息与频道消息编辑，不依赖 Bot API HTTP 接口。
6. 任务至少一次执行（at-least-once），节点崩溃可自动恢复；支持重试、取消、失败死信。
7. 支持 yt-dlp 可解析的所有平台（默认可选白名单留空不限制；v0.16 起解除仅 YouTube/X 限制）；支持播放列表/合集（展开为多个子任务）。
8. Telegram Bot 仅服务于唯一所有者（`owner_id`）：只响应所有者的私聊消息与命令，其他用户/群/频道的消息一律静默忽略，不提供多用户体系。
9. 所有者可通过 Bot 指令配置平台 Cookies，Cookies 存放在 Redis 中供所有节点共享使用。
10. 超过 2GB 的视频先自动降级清晰度，降级后仍超过 2GB 则拒绝下载（下载前预检，不产生无效流量）。
11. 下载清晰度默认使用平台提供的最大清晰度；所有者可通过 Bot 指令设置清晰度上限；所选清晰度超过 2GB 时自动尝试降级到更低清晰度，直到满足上限或无可选档位。
12. 历史记录持久化在 Redis 中，保留 30 天。
13. 下载文件在上传成功后或超过 2GB 时立即删除，不等待任务结束或周期清理。

非目标（首版不做）：

- 视频转码、剪辑、字幕翻译等增值处理（仅保留 yt-dlp 后处理钩子）。
- 面向公网的多租户计费系统。
- 多用户共享 Bot、群聊交互、用户角色与权限分级。
- 复杂的优先级队列与抢占式调度（首版 FIFO，预留优先级字段）。
- >2GB 文件的外链/对象存储降级方案（直接拒绝）。
- 频道作为任务输入源（频道仅作为归档出口；后续可扩展）。
- YouTube/X 之外的站点适配。

## 2. 总体架构

```mermaid
flowchart LR
    U[Telegram 用户/群] -->|发送链接/命令| TG[Telegram MTProto]
    TG <-->|Telethon 事件 / 发送与编辑消息| L

    subgraph Cluster[节点集群]
        L[Leader 节点<br/>Bot + 调度器 + 回收器<br/>+ yt-dlp 下载 + 上传]
        W1[Worker 节点 A<br/>yt-dlp 下载 + 上传]
        W2[Worker 节点 B<br/>yt-dlp 下载 + 上传]
        W3[Worker 节点 C<br/>yt-dlp 下载 + 上传]
    end

    L <-->|选举锁 / 任务流 / 状态 / 心跳 / 消费任务| R[(Redis)]
    W1 <-->|消费任务 / 进度 / 心跳| R
    W2 <-->|消费任务 / 进度 / 心跳| R
    W3 <-->|消费任务 / 进度 / 心跳| R

    L -->|上传成品| TG
    W1 -->|上传成品| TG
    W2 -->|上传成品| TG
    W3 -->|上传成品| TG
    TG -->|归档| C[Telegram 频道]
```

关键设计决策：

| 决策点 | 方案 | 理由 |
| --- | --- | --- |
| 节点角色 | 所有节点运行相同镜像，通过 Redis 选主；Leader 额外启动 Bot 与调度组件，同时保留完整 Worker 能力（消费任务、下载、上传） | 无中心配置，主节点挂掉自动切换；Leader 不闲置，不浪费计算与带宽 |
| 任务分发 | Leader 写任务到 Redis Stream，所有节点（含 Leader）按自身空闲并发拉取 | 拉模型天然适配节点并发，避免 Leader 维护复杂分配状态 |
| 任务可靠性 | 任务状态存 Redis Hash + Worker 租约（lease），Leader 回收器扫描过期租约重入队 | 下载耗时长，不能用短超时的消息 pending 判定存活 |
| 文件回传 | 每个节点（含 Leader）使用自建 Telethon 上传客户端（`receive_updates=False`，复用同一 Bot 凭据）上传到固定频道 | 无需共享磁盘，Leader 也参与上传；上传客户端不抢占更新 |
| 进度反馈 | 各节点节流写任务 Hash，Leader 汇总并节流编辑 Telegram 消息 | 交互操作收敛到 Leader，其他节点只做任务执行与上传 |
| 平台范围 | 仅 YouTube 与 X，提交时按域名判定平台并校验 | 收敛解析与 Cookies 适配面，降低维护成本 |
| 播放列表 | 所有提交统一创建 `batch` 父任务，预检展开为 `item` 子任务独立调度、独立重试 | 单视频与播放列表模型统一，单条目失败不影响其余条目，可并行加速 |
| 清晰度与降级 | 默认取平台最大清晰度；清晰度上限由 Bot 指令设置并存 Redis；预检估算超过 2GB 时按清晰度从高到低自动降级 | 兼顾画质与 2GB 上传上限，避免直接失败 |
| 超大文件 | 降级后仍超过 2GB（或最低清晰度仍超限）则拒绝下载 | 符合 MTProto Bot 上传上限，避免浪费带宽 |
| 服务对象 | 单所有者模式：仅响应 `owner_id` 的私聊，其他来源静默忽略 | 私人工具定位，无多用户权限体系，安全边界清晰 |
| Cookies | 所有者通过 Bot 指令写入 Redis，Worker 按任务读取 | 所有节点共享同一份 Cookies，无需逐节点配置 |
| 历史记录 | 终态任务写入 Redis 并设 30 天 TTL + 历史索引 | 无需额外数据库，满足一个月查询需求 |

## 3. 角色与职责

### 3.1 Leader 节点

- **选举与续约**：持有 `vdl:leader` 租约，周期续约；短时超时在安全宽限期内快速重试，仅 fencing 失败或宽限期耗尽才停止 Bot 与调度器（进入降级态）。
- **Telegram Bot（Telethon）**：`events.NewMessage` / `events.CallbackQuery` 接收私聊消息与按钮回调（含所有者发送的 Cookies 文件），仅响应 `owner_id` 的私聊，解析命令与链接。
- **任务接入**：校验 URL 与平台（仅 YouTube/X）、去重（可选）、生成短任务 ID、写任务记录、投递到任务流、回复受理消息。
- **进度回写**：订阅/轮询活跃任务进度，节流编辑进度消息；`batch` 父任务聚合子任务进度；任务终态时发送结果卡片（频道消息链接、错误信息）。
- **Cookies 管理**：处理 `/cookies` 管理指令，将 Cookies 写入/删除 Redis，供所有节点共享。
- **回收器（Reaper）**：扫描 `expanding/running/uploading` 且租约过期的任务，重置状态并重新入队；超过最大重试次数转入死信。
- **节点管理**：维护节点注册表，标记离线节点；可选把离线节点的任务提前回收（不等租约自然过期）。
- **历史与清理**：维护历史索引，清理超过 30 天的历史记录与过期任务 Hash；清理旧进度消息与失效临时状态。
- **同时承担 Worker 职责**：Leader 节点同样注册为可消费节点，运行完整的 Worker 运行时（消费任务流、预检、yt-dlp 下载、Telethon 上传），与其他节点按相同并发槽位规则竞争任务。Bot 事件循环与下载线程池隔离，避免上传/下载阻塞消息处理；Leader 失去主身份后仅关闭 Bot 与调度组件，Worker 职责继续运行。

### 3.2 Worker 节点（所有节点，含 Leader）

- 注册节点信息并周期心跳（TTL）。
- 按本地空闲槽位从任务流拉取任务，获取任务租约后执行。
- 预检阶段：解析元数据、判断平台与条目数、按清晰度候选估算文件大小；超过 2GB 自动降级，降级后仍超限则拒绝；播放列表展开为子任务。
- 从 Redis 读取对应平台最新 Cookies，写入任务临时目录后传给 yt-dlp。
- 调用 yt-dlp 下载到本地临时目录，期间节流上报进度、检查取消标记。
- 通过 Telethon 上传客户端（`receive_updates=False`）上传文件到固定归档频道，记录消息 ID 与媒体 document ID。
- 上传成功后立即删除本地下载文件；文件超过 2GB（含部分下载文件）时立即删除。
- 上报终态、释放租约、清理剩余临时目录（含临时 Cookies 文件）。
- 节点退出时优雅释放：停止拉新任务，当前任务若未完成则主动放弃租约让其他节点接管。

## 4. Leader 选举

### 4.1 租约获取与续约

```text
key: vdl:leader        value: <node_id>        TTL: 30s
key: vdl:leader:term   integer fencing token   （每次成功当选自增）
```

- 抢锁：`SET vdl:leader <node_id> NX PX 30000`，成功后 `INCR vdl:leader:term` 作为当前任期 `term`。
- 续约（Lua，保证原子性）：仅当 `GET vdl:leader == node_id` 时 `PEXPIRE 30000`，返回当前 term。
- 续约间隔：5s；续约异常时在安全宽限期（`lease_ttl - grace_margin`，默认 25s）内按 `renew_retry_interval`（默认 1s）快速重试；仅明确 fencing 失败（返回 -1/term 不匹配）或宽限期耗尽才失去主身份。
- 抢主失败：Redis 异常时使用带 jitter 的指数退避（0.5s→1s→2s→4s→最大 10s），恢复后快速重试；锁被占用时 2~5s 抖动重试。
- 回调与选主解耦：`on_become_leader` / `on_lose_leader` 在后台任务执行；Bot 启动/停止有超时；选主循环不被回调阻塞，并由看门狗在协程异常或长时间无进展时重建。
- 主动退出：Lua 比较并删除（仅当 value == 自身），随后停止 Bot。

### 4.2 防脑裂

- **Fencing Token**：Leader 每次执行调度类写操作（入队、任务状态变更、回收）时携带 `term`，通过 Lua 校验 `vdl:leader == self AND term == vdl:leader:term`，不满足则拒绝并触发自身降级。
- **Bot 冲突兜底**：Telethon 客户端仅在 Leader 上以 `receive_updates=True` 启动并注册事件处理器；所有节点（含 Leader）的 `upload_client` 强制 `receive_updates=False`，只用于上传，避免与 Leader 争抢更新。旧 Leader 续约失败后立即断开 `bot_client` 并停止事件循环中的 Bot 任务（`upload_client` 与 Worker 运行时不受影响），新 Leader 再连接并开始接收更新。
- **Worker 侧**：Worker 只信任任务流与任务记录，不直接信任某个 Leader 实例；任务记录中的 `term` 仅作审计字段。

### 4.3 选举状态机

```mermaid
stateDiagram-v2
    [*] --> Follower
    Follower --> Candidate: 定时尝试抢锁
    Candidate --> Leader: SET NX 成功
    Candidate --> Follower: 抢锁失败（占用 2~5s 抖动 / 异常指数退避）
    Leader --> Leader: 续约成功（继续运行 Bot+调度）
    Leader --> Leader: 续约超时（宽限期内快速重试）
    Leader --> Follower: fencing 失败 / 宽限期耗尽 / 主动退出
```

节点启动即参与选举，任一节点都可能成为 Leader；Worker 能力与 Leader 能力共存于同一进程，选主只决定是否额外启用 Bot 与调度组件，不改变节点的任务消费、下载与上传能力。角色切换时 Worker 运行时持续运行，无需重启或重新注册。

## 5. Redis 数据结构设计

统一前缀 `vdl:`。时间戳均为 Unix 秒。

| Key | 类型 | 说明 |
| --- | --- | --- |
| `vdl:leader` | string | 当前 Leader 节点 ID，带 TTL |
| `vdl:leader:term` | string(int) | 当前任期号，单调递增 |
| `vdl:nodes` | hash | `node_id -> JSON{hostname, version, concurrency, started_at, last_seen}` |
| `vdl:node:{id}:hb` | string | 节点心跳，TTL 15s，5s 刷新 |
| `vdl:tasks:stream` | stream | 待执行任务流，元素为 `{task_id}` |
| `vdl:tasks:stream:group` | consumer group | 消费组 `workers` |
| `vdl:task:{id}` | hash | 任务记录（见 5.1）；终态任务设置 30 天 TTL |
| `vdl:task:{id}:lease` | string | 当前执行者 `worker_id`，TTL 60s，Worker 每 20s 续期 |
| `vdl:task:{id}:cancel` | string | 取消标记，存在即请求取消 |
| `vdl:tasks:active` | set | 非终态任务 ID 集合，供 Leader 扫描 |
| `vdl:tasks:dlq` | stream | 死信任务 |
| `vdl:batch:{id}:children` | set | `batch` 批次父任务的所有子任务 ID |
| `vdl:cookies:{platform}` | hash | 平台 Cookies：`content/updated_by/updated_at/size/version`，platform 为 `youtube`/`x` 或归一化域名（如 `bilibili.com`） |
| `vdl:settings` | hash | 全局运行设置：`quality`（`max/2160p/1440p/1080p/720p/480p/360p`）、`updated_by`、`updated_at`、`version`；未设置时回退配置默认值 `max` |
| `vdl:history` | zset | 历史索引，member=`task_id`，score=`finished_at`，用于分页查询与过期清理 |
| `vdl:stats` | hash | 计数器：`tasks_total/completed/failed/canceled` 等 |
| `vdl:events` | pub/sub | 可选：任务终态/节点上下线事件通知 |

### 5.1 任务记录（`vdl:task:{id}`）

| 字段 | 说明 |
| --- | --- |
| `id` | 8 位短 ID（小写 base32），用户可见 |
| `kind` | `item`（单个视频条目，由展开产生）或 `batch`（批次父任务：单视频与播放列表统一受理，负责预检展开与聚合，不直接下载） |
| `parent_id` | 所属 `batch` 父任务 ID（`item` 必填） |
| `index` / `total_items` | 在批次中的序号（从 1 开始）/ 批次条目总数 |
| `url` | 原始链接（子任务为条目链接） |
| `platform` | `youtube` / `x` 或归一化域名（如 `vimeo.com`），用于选择 Cookies 与平台适配 |
| `chat_id` / `message_id` | `chat_id` 为请求来源会话；`message_id` 为 Bot 回复的进度消息 ID（不是用户提交消息 ID），用于后续编辑（`batch` 持有批次消息，`item` 共享父任务消息） |
| `channel_id` | 归档目标频道（固定配置值，记录用于审计） |
| `user_id` | 发起者 `user_id`（单所有者模式下恒为 `owner_id`，用于审计） |
| `status` | `item`：`queued / running / uploading / completed / failed / canceled`；`batch`：`expanding / running / completed / partial / failed / canceled` |
| `attempts` / `max_attempts` | 已尝试次数 / 最大次数（默认 3） |
| `worker_id` / `term` | 当前执行节点 / 入队时的任期 |
| `cookie_version` | 执行时使用的 Cookies 版本号（便于排查） |
| `quality_requested` | 任务执行时读取的清晰度上限（`max` 或具体高度，如 `1080p`） |
| `progress` | JSON：`{stage, node_id, percent, speed, eta, downloaded, total}`；`stage` 区分 `downloading/merging/uploading`，`node_id` 为当前执行节点 |
| `meta` | JSON：`{title, duration, thumbnail, extractor, filesize, filesize_approx, quality_selected, width, height, format_id, downgraded}` |
| `file_path` | Worker 本地路径（仅下载/上传期间存在，上传成功或超过 2GB 后立即删除，字段仅作调试记录） |
| `result_message_id` / `result_document_id` | 上传成功后的频道消息 ID 与媒体 document ID |
| `error` | 最近一次失败原因（截断），含错误分类如 `too_large`、`cookie_invalid` |
| `created_at` / `started_at` / `updated_at` / `finished_at` | 时间戳 |

说明：

- 终态 `item` 任务写入 `vdl:history`（score=finished_at）并设置 `EXPIRE 30 天`；`batch` 父任务在全部子任务终态后同样进入历史。
- 终态 `item` 的 `vdl:task:{id}:lease`、`cancel` 标记随任务清理；`vdl:batch:{id}:children` 由清理器在父任务过期后一并删除。
- 历史保留 30 天：TTL 自动淘汰任务 Hash；Leader 清理器按 `vdl:history` 中 score < now-30d 的成员做 `ZREMRANGEBYSCORE`，并移除已不存在任务 Hash 的悬空成员。

### 5.2 Cookies 记录（`vdl:cookies:{platform}`）

| 字段 | 说明 |
| --- | --- |
| `content` | Netscape 格式 Cookies 文本（`# Netscape HTTP Cookie File` 或制表符分隔行） |
| `updated_by` | 最后修改者 `user_id`（即 `owner_id`） |
| `updated_at` | 最后修改时间戳 |
| `size` | 内容字节数 |
| `version` | 版本号，每次写入自增，供 Worker 记录与排查 |

## 6. 任务生命周期

### 6.1 任务状态机

`item` 任务（单视频 / 播放列表子任务）：

```mermaid
stateDiagram-v2
    [*] --> queued: Bot 受理并投递
    queued --> running: Worker 认领并加租约
    running --> queued: 预检/下载可重试失败或租约过期（attempts < max）
    running --> uploading: 下载完成
    uploading --> queued: 上传失败重试
    uploading --> completed: 上传成功
    running --> failed: 达到最大重试 / 不可重试（如超过 2GB、Cookies 失效）
    uploading --> failed: 达到最大重试
    queued --> canceled: 用户取消
    running --> canceled: 用户取消（Worker 检查标记后中止）
    uploading --> canceled: 上传中取消
    completed --> [*]
    failed --> [*]
    canceled --> [*]
```

`batch` 批次父任务（单视频与播放列表统一模型，只负责展开与聚合，不直接下载）：

```mermaid
stateDiagram-v2
    [*] --> expanding: Bot 受理并投递
    expanding --> running: Worker 预检成功并创建子任务
    expanding --> failed: 无法解析 / 无可用条目 / 全部超限
    expanding --> canceled: 用户取消
    running --> completed: 全部子任务 completed
    running --> partial: 部分 completed，部分 failed/canceled
    running --> failed: 全部子任务 failed
    running --> canceled: 用户取消（级联取消全部子任务）
    completed --> [*]
    partial --> [*]
    failed --> [*]
    canceled --> [*]
```

### 6.2 提交任务（Leader）

1. 解析消息：命令 `/dl <url>` 或直接发送含链接的文本。
2. 鉴权：仅当消息来自 `owner_id` 且为私聊时受理；其他用户、群组、频道的消息静默忽略（不回复、不记录任务），仅可记 debug 日志。
3. URL 校验：仅 `http/https`，禁止内网/回环地址（解析后校验 IP）；按域名判定平台（YouTube/X 保留专用标识，其余归一为去 `www.` 的域名）；`platforms.supported` 为空时允许任意公网 URL，非空时按平台名/域名前缀白名单过滤。
4. 去重（可选）：同一 `url` 存在非终态任务时，直接返回已有任务 ID。
5. 创建 `batch` 批次父任务（`status=expanding`），入 `active` 并 `XADD vdl:tasks:stream`；不在受理阶段区分单视频与播放列表，统一由 Worker 预检展开（单视频展开为 1 个条目，播放列表/合集/多视频帖子展开为多个条目）。
6. 回复受理消息（任务 ID + "解析中"），记录 `chat_id/message_id` 用于后续进度编辑。
7. 超过 2GB 的降级与拒绝在 Worker 预检阶段完成（见 6.3/6.4），降级在无下载流量时即可确定；降级后仍超限的结果消息明确提示"文件超过 2GB 上限，降级后仍无法满足，已拒绝下载"。

### 6.3 消费与预检（所有节点，含 Leader）

1. 仅当本地空闲槽位 > 0 时，`XREADGROUP GROUP workers <node_id> COUNT 1 BLOCK 3000 STREAMS vdl:tasks:stream >`。
2. 收到消息后立即 `XACK`（消息流只负责投递，长任务存活由任务租约表达）。
3. Lua 原子认领：`batch` 任务 `status == expanding` 或 `item` 任务 `status == queued` 时写 `worker_id`、设置 `vdl:task:{id}:lease`（TTL 60s）；`batch` 保持 `expanding` 直到展开完成，否则跳过（重复投递/已取消）。
4. 启动租约续期协程（每 20s 续期一次）。
5. 读取 Redis 中对应平台的 Cookies（`vdl:cookies:{platform}`），记录 `cookie_version`；写入任务临时目录 `downloads/{task_id}/cookies.txt`（权限 600）。无 Cookies 时仍可继续（仅公开内容可下载）。读取全局清晰度设置 `vdl:settings.quality`（未设置回退配置默认 `max`），写入 `quality_requested`。
6. **预检（`extract_info(download=False)`）**：
   - `batch` 任务：枚举条目并进入 6.4 展开流程，不在此处下载。
   - `item` 任务：按 `quality_requested` 生成清晰度从高到低的候选格式列表（`max` 不设高度上限；`1080p` 等表示高度上限），逐个估算大小（`filesize` / `filesize_approx`，音视频分流时累加）：
     - 选择第一个估算 ≤ 2GB（`max_filesize`）的候选格式；
     - 若最高候选 > 2GB，则自动降级尝试更低清晰度（降级次数上限 `max_downgrade_attempts`，默认 3），记录 `meta.downgraded=true`、`quality_selected`、`height`、`format_id`；
     - 所有候选均 > 2GB → 失败 `too_large`（不可重试），不下载。
   - 大小未知时继续下载，但向 yt-dlp 传 `max_filesize=2GB` 硬限制；若因超限中止或下载后实际大小 > 2GB → **立即删除超限文件（含部分下载文件）**，再降级重试下一个候选（最多 `max_downgrade_attempts` 次）；仍不满足则失败 `too_large`。
   - 记录 `meta`（标题、时长、extractor、大小估算、最终清晰度与格式）。
7. 下载：临时目录 `downloads/{task_id}/`，`outtmpl` 固定命名，进度钩子节流（≥1s 或关键节点）写 `progress`；钩子中检查 `cancel` 标记与租约有效性，命中则抛异常中止。
8. 下载完成 → `status=uploading` → 通过 Telethon `send_file` 上传到固定归档频道（视频优先 `supports_streaming=True`；上传过程通过 `progress_callback` 回写上传进度）。
9. 上传成功 → **立即删除本地下载文件**（不等待任务终态或周期清理）→ 写 `result_message_id/result_document_id`、`status=completed`、`finished_at`，从 `active` 移除，写入 `vdl:history`，设置 30 天 TTL，释放租约，清理临时目录（含 cookies.txt）。删除失败记录告警日志，由清理器兜底删除残留目录。
10. 异常 → 记录 `error` 与错误分类；立即清理本次产生的临时文件（超限文件按上文立即删除）；可重试且未超限则重置为 `queued` 重新 `XADD`，否则 `failed` 并写入 `dlq`；终态同样进入历史并设 TTL。`too_large`、`cookie_invalid`、不支持的格式等不可重试，直接 `failed`。

### 6.4 批次展开与聚合（单视频 / 播放列表）

展开（Worker，`batch` 父任务）：

1. 认领 `batch` 父任务后，`extract_info(url, download=False, extract_flat='in_playlist')` 枚举条目：单视频返回 1 个条目，同样生成 1 个子任务（`batch` 仅做聚合，模型统一）；播放列表/合集/多视频帖子返回多个条目。
2. 条目数上限 `max_playlist_items`（默认 50，可配置）：超出部分截断，并在父任务 `meta` 记录 `truncated=true` 与总数，结果消息中提示。
3. 对每个条目：`index` 从 1 递增，写入 `vdl:task:{child_id}`（`kind=item`、`parent_id`、`platform`、`index`、`total_items`，`status=queued`），加入 `vdl:batch:{parent_id}:children`、`active`，逐条 `XADD` 到任务流。
4. 父任务置为 `running`，写入 `total_items`；若无可下载条目（全部无效/被截断为空）→ 父任务 `failed`。
5. 子任务各自独立执行 6.3 的预检/下载/上传/重试（各自读取当前清晰度设置并独立降级）；单个条目降级后仍超 2GB 只失败该条目（`too_large`），不影响其他条目。

聚合（Leader）：

- Leader 根据 `vdl:batch:{id}:children` 读取所有子任务状态，计算父任务进度（已完成/总数、当前平均百分比）与聚合状态：
  - 全部 `completed` → `completed`
  - 部分 `completed` → `partial`
  - 全部 `failed` → `failed`
  - 全部 `canceled`（或用户取消父任务）→ `canceled`
- 父任务 `progress` 字段写入 `{done, total, percent, failed, canceled}`，用于编辑批次进度消息。
- 用户 `/cancel <父任务ID>` 时，写父任务 `cancel` 标记并级联给所有未终态子任务；子任务按取消流程中止。

### 6.5 进度与消息回写（Leader）

- Leader 周期（1s）扫描 `vdl:tasks:active`，读取任务 Hash。
- 对运行中任务：按 `chat_id/message_id` 节流编辑进度消息（同一消息 ≥3s 一次；遵守 Telegram 频率限制）；消息必须标注阶段与执行节点，格式为 `[任务ID] 节点: <node_id> | 下载中/上传中 <百分比>`，下载阶段附加速度与 ETA，上传阶段不显示下载速度；阶段判断以任务 `status=uploading` 优先，避免上传刚开始时进度仍是旧的下载阶段。
- 对 `batch` 批次任务：编辑同一条批次消息，展示 `完成/总数`、失败数、整体进度，以及运行中子任务的节点、阶段与百分比（如 `节点: node-a(下载中 18%), node-b(上传中 50%)`；超过 3 个运行时显示前 3 个并标注总数）；子任务不单独发进度消息。展开完成前显示"解析中"。
- 对终态任务：编辑为结果卡片（成功：标题 + 实际清晰度 + 频道消息链接；发生降级时标注"原清晰度超过 2GB，已降级为 xxxp"；失败：原因 + 重试次数；取消：已取消；播放列表：逐条结果摘要与频道消息链接）。
- 进度消息编辑失败（消息被删/权限不足）不重试，仅记录日志。
- Leader 切换后，新 Leader 通过任务 Hash 中的 `chat_id/message_id` 自动接管进度回写，无需额外状态迁移。

### 6.6 故障回收（Leader Reaper）

- 每 10s 扫描 `vdl:tasks:active` 中 `status in (expanding, running, uploading)` 的任务：
  - 若 `vdl:task:{id}:lease` 不存在（过期或 Worker 释放）：
    - 若 `result_message_id` 已存在 → 直接补记为 `completed`（避免重复上传）。
    - `expanding` 父任务：同样累加 `attempts`，未超限则重置为 `expanding` 重新入队，超限则 `failed`；已创建的子任务通过 `vdl:batch:{id}:children` 去重，不重复创建（展开前先检查 `index` 是否已存在）。
    - 其余：`attempts += 1`，未超限则重置 `queued` 重新入队；超限则 `failed` 入死信。
  - `attempts` 在认领时递增，统一语义为"已认领次数"，回收时仅判断是否超限。
- 节点离线（心跳过期）时，可主动释放其名下任务租约，缩短故障恢复时间。
- 清理器周期任务：从 `vdl:history` 移除 30 天前记录并清理悬空成员；清理已终态但残留的 `cancel`/`lease` 辅助键；回收器同时校正父任务聚合状态。

## 7. Telegram 交互设计

### 7.1 交互形态

- **单所有者私聊**：仅 `owner_id` 与 Bot 的私聊可交互，所有者发送链接或命令，Bot 在私聊中回复进度与结果。
- **其他来源静默忽略**：其他用户私聊、群组消息、频道帖子一律不处理、不回复；首版不支持群组交互。
- **固定频道归档**：所有成功成品必须发送到唯一固定的归档频道（`channel_id` 为必填配置）；Bot 需为该频道管理员。频道消息链接回填到结果卡片。
- **频道仅作为归档出口**：首版不监听频道帖子作为任务输入。

### 7.2 命令集

所有命令仅所有者（`owner_id`）在私聊中可用，不存在角色分级。

| 命令 | 说明 |
| --- | --- |
| `/start` / `/help` | 使用说明 |
| `/dl <url>` | 提交下载任务（也支持直接发链接）；支持单视频与播放列表/合集 |
| `/status <task_id>` | 查看任务或批次详情与进度 |
| `/cancel <task_id>` | 取消任务；对 `batch` 批次级联取消全部子任务 |
| `/history [页码]` | 查看历史记录，默认最近 30 天，按完成时间倒序，每页 10 条 |
| `/queue` | 当前排队与执行中任务概览 |
| `/cookies` | 查看各平台 Cookies 配置状态（平台、更新时间、大小、版本，内容脱敏） |
| `/cookies set <平台>` | 进入 Cookies 配置会话（平台可为任意平台名/域名）：Bot 提示后，所有者在下一条消息发送 Cookies 文件（推荐，Netscape 格式）或文本 |
| `/cookies del <平台>` | 删除指定平台 Cookies |
| `/cookies test <平台> [url]` | 用当前 Cookies 做一次轻量探测（不下载），返回是否可用；非 youtube/x 需提供具体 `url` |
| `/quality` | 查看当前清晰度设置（默认 `max`，即平台最大清晰度） |
| `/quality set <max\|2160p\|1440p\|1080p\|720p\|480p\|360p>` | 设置清晰度上限，立即对新任务生效；超过 2GB 时仍会自动降级 |
| `/nodes` | 节点列表、角色、心跳、并发 |
| `/stats` | 全局统计 |
| `/leader` | 当前 Leader、任期、上次续约时间 |

权限校验在 Leader 的事件处理器入口统一完成：`event.sender_id == owner_id` 且为私聊才进入命令/链接处理，否则直接忽略（不回复任何提示，避免暴露 Bot 存在）。

### 7.3 文件大小限制与上传策略

- Telethon 走 MTProto，单文件上传上限为 2GB（Bot 账号），无 Bot API 的 50MB 限制，无需部署本地 Bot API Server。
- **默认最大清晰度 + 超 2GB 自动降级**：下载前预检以当前清晰度设置为上限生成候选格式（从高到低），选择第一个估算 ≤ 2GB 的格式；若首选（如平台最大清晰度）超过 2GB，则自动降级到更低清晰度（最多 `max_downgrade_attempts` 次，默认 3 次，可继续低于设置档位），结果消息标注实际清晰度与降级原因。
- **降级后仍超过 2GB 则拒绝**：所有候选（包括低于设置档位的更低候选）均超过 2GB 时，失败 `too_large`，不下载、不重试、不上传，提示"文件超过 2GB 上限，降级后仍无法满足，已拒绝下载"。大小未知时向 yt-dlp 传 `max_filesize=2GB` 硬限制，超限中止或下载后实际大小超限时删除文件并降级重试下一个候选。
- 上传器仅实现 `TelethonUploader`：所有节点（含 Leader）复用 Bot 凭据建立 `receive_updates=False` 的 Telethon 客户端，`send_file` 上传到固定频道；支持分块上传与 `progress_callback` 进度回调，上传任务可被 asyncio 取消以响应取消请求。
- 上传时必须显式传入 `DocumentAttributeVideo(duration, w, h, supports_streaming=True)`（宽高与时长来自下载阶段探测结果）；Telethon 在缺少可选依赖 `hachoir` 时会回退为 `w=1,h=1,duration=0`，导致 Telegram 将视频显示为正方形且时长 `00:00`。
- **下载文件立即删除**：上传成功或文件超过 2GB（含部分下载文件）时立即删除本地文件，不等待任务结束或周期清理；删除失败记录告警日志，由清理器兜底删除残留目录。
- 不提供对象存储/外链降级；播放列表中仅超限的条目失败，其余条目正常执行。
- MTProto 消息中的 `file_reference` 会过期，本系统只把频道消息作为归档与展示，不在后续重新引用媒体。

### 7.4 频率与体验

- 进度编辑节流：单消息 ≥3s/次；全局编辑速率做令牌桶限制。
- 受理消息立即返回，避免用户等待。
- 失败消息包含可操作的错误摘要（不支持的平台、超过 2GB 上限、Cookies 缺失/失效、网络错误）；Cookies 缺失或失效时明确告知用户，并附 `/cookies set <platform>` 与 `/cookies test <platform>` 配置方法。
- 所有 Telethon 调用捕获 `FloodWaitError`，按 `e.seconds` 退避后重试；`RPCError` 按错误码分类处理（权限不足、消息不存在、实体不可达）。

### 7.5 Telethon 接入细节

- **登录方式**：Bot 账号登录，`TelegramClient(session, api_id, api_hash)` + `await client.start(bot_token=...)`，无需交互式验证码；`api_id` / `api_hash` / `bot_token` 均来自环境变量。
- **Session 管理**：每个节点本地 `session_dir` 持久化 SQLite session（文件权限 600），重启后复用；Leader 切换时新 Leader 用同一 Bot Token 新建/复用自身 session 登录，无需迁移旧 session 文件。
- **客户端划分**：
  - 每个节点（含 Leader）都有 `upload_client`：`receive_updates=False`，独立 session 文件（如 `upload_{node_id}.session`），按需惰性连接，上传完成后保持长连接复用；断线自动重连。
  - Leader 额外运行 `bot_client`：`receive_updates=True`，独立 session 文件（如 `bot.session`），注册 `events.NewMessage`、`events.CallbackQuery`，仅此客户端处理更新。
  - 两个客户端使用同一 Bot Token 但各自独立 auth key 与 session 文件，避免 SQLite session 锁冲突；Leader 失主时只断开 `bot_client`，`upload_client` 保持可用。
- **事件处理**：处理器内只做轻量解析与入队，耗时操作（下载、上传）不阻塞事件回调；处理异常捕获并记录，避免事件循环中断。
- **消息与按钮**：受理/进度/结果消息保存 `chat_id + message_id`，通过 `client.edit_message` 原地更新；取消等操作使用 `Button.inline` 内联按钮回调（`CallbackQuery` 校验点击者权限）。
- **实体解析**：归档频道通过 `channel_id` 或 `@username` 解析并缓存 `InputPeer`；Bot 需为频道管理员，启动时校验发消息权限并告警。
- **上传**：`client.send_file(entity, path, caption=..., supports_streaming=..., progress_callback=...)`；上传成功后立即删除本地文件；通过取消 asyncio 上传任务或抛出异常中止上传并清理；视频文件自动生成缩略图/时长元数据。

### 7.6 Cookies 配置与管理

- **存储**：`vdl:cookies:{platform}`（`platform` 为 `youtube`/`x` 或归一化域名），字段见 5.2；Redis 单机 + AOF 持久化，所有 Worker 共享同一份配置。
- **配置流程**（仅所有者）：
  1. 所有者发送 `/cookies set <平台>`（如 `youtube`、`x`、`bilibili.com`），Leader 在内存中记录所有者的待配置会话（TTL 5 分钟，绑定 `owner_id` 与私聊 `chat_id`，超时/发其他命令即取消）。
  2. 所有者在下一条消息发送 Cookies：优先以文件方式发送（Netscape 格式 `cookies.txt`，支持 Telethon 文档事件）；也支持直接粘贴文本（受单条消息长度限制）。
  3. Leader 校验：非空、大小 ≤ `cookies.max_size`（默认 512KB）、至少存在一行合法的 7 列制表符分隔数据行（仅有 Netscape 头不算合法）；若导出文件以空格分隔 7 列，保存前自动转换为制表符分隔（CookieStore 统一归一化）；校验失败回复原因并允许重试。
  4. 校验通过后 Lua 原子写入 Hash：`content`、`updated_by`、`updated_at`、`size`、`version = 旧版本 + 1`；回复成功消息（版本号与时间），不回复 Cookies 内容。
- **查询与删除**：`/cookies` 展示各平台状态（默认列出 youtube/x，并自动补充 Redis 中已配置的其他平台；未配置/已配置、更新时间、更新人、大小、版本）；`/cookies del <平台>` 删除对应 Key，后续任务无 Cookies 执行。
- **测试**：`/cookies test <平台> [url]` 由 Leader 用当前 Cookies 调用 yt-dlp 轻量探测（如 `extract_info(download=False)`，不入队、不下载），返回可用/失效/网络错误；youtube/x 不传 `url` 使用内置探测地址，其他平台必须提供具体 `url`；仅作人工验证，不修改任务状态。
- **Worker 使用**：任务认领后读取对应平台 Cookies 最新内容，写入 `downloads/{task_id}/cookies.txt`（权限 600），作为 yt-dlp `cookiefile` 参数；记录 `cookie_version`；任务结束随临时目录删除。Cookies 热更新即时生效于下一个新任务，运行中任务沿用启动时版本。
- **缺失/失效处理**：未配置 Cookies 时仍尝试下载公开内容；提交任务时仅对 youtube/x 在受理消息中提示未配置及配置方法，其他平台不主动提示；若因登录/权限失败，按是否已配置 Cookies 归类为 `cookie_missing`（未配置）或 `cookie_invalid`（已配置但失效），均为不可重试，直接 `failed`；错误消息明确告知未配置/已失效，并给出 `/cookies set <platform>` 与 `/cookies test <platform>` 配置方法。Leader 进度循环会扫描最近历史，确保任务已离开 active 集合时也能把 Cookies 失败通知编辑/发送给用户。`/cookies test` 失败时同样返回配置方法。
- **安全**：Cookies 内容不写日志、不进入错误消息、不在 `/cookies` 状态中明文展示；仅所有者可读写；Redis 仅内网可达并要求认证。

### 7.7 清晰度设置

- **默认值**：`max`，即使用平台提供的最大清晰度（由 yt-dlp 按平台可用格式选择最高画质）。
- **可选档位**：`max`、`2160p`、`1440p`、`1080p`、`720p`、`480p`、`360p`（`xxxp` 表示视频高度上限）。
- **存储**：`vdl:settings` Hash 的 `quality` 字段，同时记录 `updated_by`、`updated_at`、`version`；Redis 中未设置时回退配置 `download.quality`（默认 `max`）。
- **设置流程**：所有者发送 `/quality set 1080p` → Leader 校验档位合法性 → Lua 写入 `vdl:settings`（`version+1`）→ 回复当前设置与生效说明；`/quality` 查询当前档位与更新时间。
- **生效时机**：Worker 在任务预检阶段读取最新设置并写入 `quality_requested`；新任务立即生效，运行中任务沿用启动时的设置。
- **与降级的关系**：清晰度设置是上限而非硬性下限。若设置档位下最高清晰度超过 2GB，仍按候选从高到低自动降级（例如设置 `max` 时从 2160p→1440p→1080p 尝试）；若设置 `720p` 但 720p 候选仍超 2GB，则继续降到 480p/360p；降到最低候选仍超 2GB 才失败 `too_large`。
- **结果反馈**：成功结果卡片展示实际清晰度；若发生降级，注明"原清晰度超过 2GB，已降级为 xxxp"。

## 8. 下载器（yt-dlp）封装

- 使用 yt-dlp Python API：`YoutubeDL(params)` + `progress_hooks`，避免子进程解析输出。
- **支持平台**：支持 yt-dlp 可解析的所有平台。提交阶段仅校验 http/https 与非内网地址，不再默认限制域名；`platforms.supported` 留空允许所有平台，非空时作为平台名/域名白名单过滤；yt-dlp 默认提取器（含 `generic`）可用，不支持的站点仍归类为 `unsupported`。
- **浏览器模拟**：依赖 `yt-dlp[curl-cffi]` 安装兼容版 `curl_cffi`，使提取器可通过 `impersonate` 模拟浏览器 TLS 指纹；部分站点提取器会自动启用 impersonation，缺少 `curl_cffi` 时会返回 HTTP 403 Forbidden。
- **默认参数**：
  - `outtmpl`: `downloads/{task_id}/%(title).100s [%(id)s].%(ext)s`
  - `format`: 默认 `bv*+ba/b`（平台可选最高画质，需要 ffmpeg 合并）；设置清晰度上限时追加高度过滤（如 `[height<=1080]`）并按候选列表逐个尝试
  - `noplaylist`: 下载条目时固定为 True（播放列表在展开阶段用 `extract_flat='in_playlist'` 枚举）
  - `retries` / `fragment_retries` / `socket_timeout`：有限重试
  - `max_filesize`: 2GB（配置 `download.max_filesize`），未知大小场景的硬限制
  - `cookiefile`: 任务级临时文件 `downloads/{task_id}/cookies.txt`，内容来自 Redis 中该平台最新 Cookies
  - `proxy`: 节点级可选配置
  - `quiet/no_warnings`：日志走结构化日志
  - 下载后媒体探测：调用 `ffprobe` 读取实际 `width/height/duration`（处理 90°/270° 旋转交换宽高）；探测失败回退 yt-dlp `info.width/height/duration` 与候选格式宽高，宽度仍缺失时按 16:9 由高度推导；结果写入任务 `meta.width/height/duration` 并传给上传器
  - `remote_components`: `["ejs:github"]`（当前 yt-dlp 解析 YouTube 需 EJS 挑战求解组件；运行环境需提供 Deno/Node 等 JS 运行时，Docker 镜像内置 Deno）
  - `extractor_args`: 配置 `[download].pot_provider_url` 时传入 `youtubepot-bgutilhttp:base_url=<url>`，由 BgUtils PO Token provider 生成 GVS/Player PO Token，降低 “Sign in to confirm you're not a bot” 触发概率；PO Token 不能绕过基于 IP 的登录限制，仍可能依赖 Cookies
  - 输出路径解析：优先取 `requested_downloads[*].filepath`，其次进度钩子 `finished` 路径与 `prepare_filename`，最后回退到任务目录内最新非临时媒体文件，兼容音视频合并后扩展名变化（如 `.m4a` → `.mp4`）
- **清晰度选择与降级**：
  - 读取任务预检时的 `quality_requested`（来自 `vdl:settings.quality`，默认 `max`）。
  - 候选生成：基于 `formats` 按分辨率/码率从高到低生成候选（音视频分流时按 `bestvideo+bestaudio` 合并并累加估算大小）；`max` 不设高度上限，`xxxp` 仅保留 `height <= xxx` 的候选；无高度信息的格式按平台元数据或 `format_sort` 排在对应档位。
  - 预检选择第一个估算大小 ≤ 2GB 的候选；若最高候选超限则依次降级，最多 `max_downgrade_attempts`（默认 3）次；记录 `meta.quality_selected/height/format_id/downgraded`。
  - 大小未知：用当前最高候选下载并带 `max_filesize=2GB` 硬限制；因超限中止或下载后实际大小 > 2GB 时删除文件，降级重试下一个候选（计入降级次数）。
  - 所有候选超限或降级次数耗尽 → 失败 `too_large`（不可重试）。
- **预检与大小估算**：
  - 单视频：`extract_info(url, download=False)` 获取 `formats`，按上述候选规则估算 `filesize` / `filesize_approx`（音视频组合累加），选定最终候选格式。
  - 播放列表：展开阶段只枚举条目（不估算每个条目大小），每个子任务在执行前各自预检清晰度与大小并独立降级。
- **播放列表/合集**：
  - 展开：`extract_info(url, download=False, extract_flat='in_playlist')`，遍历 `entries`（跳过 `None` 条目）；支持 YouTube 播放列表/频道合集与 X 多视频帖子。
  - 条目数超过 `max_playlist_items`（默认 50）时截断，并在父任务与结果消息中提示。
  - 每个条目生成独立 `item` 子任务（条目 URL 优先使用 `webpage_url`，缺失时用 `url`），独立预检、下载、上传、重试。
- **进度钩子**：读取 `status/downloaded_bytes/total_bytes(_estimate)/speed/eta/filename`，节流写入 Redis；取消时抛出 `DownloadCanceled` 异常终止。
- **异常分类**：网络类/限流类可重试；`too_large`（超过 2GB）、`cookie_invalid`（登录/权限失败）、参数错误、内容不存在/已删除等不可重试，直接 `failed`。
- **资源隔离**：每任务独立目录；磁盘剩余空间低于阈值时拒绝认领新任务；上传成功或超过 2GB 立即删除下载文件，任务结束（成功/失败/取消）必清理临时目录（含 cookies.txt），删除失败由清理器兜底。
- **安全**：禁用危险的外部下载器选项；URL 内网地址校验；ffmpeg 使用固定镜像版本。

## 9. 配置设计

采用 TOML 文件 + 环境变量覆盖（敏感项仅走环境变量/密钥管理）。

```toml
[node]
id = ""                      # 默认取 hostname
concurrency = 2              # 同时下载数
download_dir = "/data/downloads"
heartbeat_interval = 5
lease_ttl = 60

[redis]
url = "redis://redis:6379/0"
key_prefix = "vdl:"

[leader]
lease_ttl = 30
renew_interval = 5
renew_retry_interval = 1.0
grace_margin = 5
reap_interval = 10

[telegram]
session_dir = "/data/sessions"          # Telethon SQLite session 存放目录
owner_id = 0                            # 唯一所有者 user_id（必填，也可用 VDL_TELEGRAM_OWNER_ID 注入）
channel_id = "-100xxxxxxxxxx"           # 固定归档频道（必填，Bot 需为频道管理员）
proxy = ""                              # 可选：socks5://host:port，MTProto 连接代理

[platforms]
supported = []                          # 留空=允许 yt-dlp 支持的所有平台；可填平台名或域名白名单
max_playlist_items = 50                 # 播放列表展开条目上限

[download]
quality = "max"                         # 默认清晰度上限（Redis 中 /quality 设置优先）
max_filesize = "2G"                     # 超过则尝试降级，降级后仍超过则拒绝
max_downgrade_attempts = 3              # 超 2GB 时最多降级尝试次数
proxy = ""
pot_provider_url = "http://bgutil-provider:4416"  # BgUtils PO Token provider 地址，留空禁用

[cookies]
max_size = "512K"                       # 单平台 Cookies 内容大小上限

[history]
retention_days = 30                     # 历史记录保留天数

[upload]
max_size = "2G"                         # MTProto Bot 上传上限

[monitor]
host = "0.0.0.0"                        # 监控服务监听地址；本机部署建议 127.0.0.1
port = 8080                             # 监控页面端口
refresh_interval = 2                    # 前端轮询间隔（秒）
token = ""                              # 访问令牌，建议通过 VDL_MONITOR_TOKEN 注入
```

敏感项：`VDL_TELEGRAM_API_ID`、`VDL_TELEGRAM_API_HASH`、`VDL_TELEGRAM_BOT_TOKEN`、`VDL_REDIS_PASSWORD`（或 `VDL_REDIS_URL` 内含认证信息），仅通过环境变量注入，不落配置文件。`VDL_TELEGRAM_OWNER_ID` 可覆盖配置文件中的 `owner_id`；`owner_id` 未配置（为 0）时 Bot 拒绝处理任何消息并记录启动错误。

监控子应用复用 `[redis]` 的 `url`、`key_prefix` 以及 `VDL_REDIS_URL`、`VDL_REDIS_PASSWORD`；`[monitor]` 配置支持 `VDL_MONITOR_HOST`、`VDL_MONITOR_PORT`、`VDL_MONITOR_TOKEN` 环境变量覆盖。

## 10. 项目结构

```text
video-bot-next/
├── docs/
│   └── design.md
├── pyproject.toml
├── src/vdl/
│   ├── __main__.py            # 入口：加载配置、启动 NodeRuntime
│   ├── config.py              # 配置模型与加载
│   ├── core/
│   │   ├── models.py          # Task、NodeInfo、状态枚举、错误分类
│   │   ├── keys.py            # Redis key 常量与生成函数
│   │   ├── task_store.py      # 任务记录读写、状态迁移（Lua 原子操作）、播放列表子任务
│   │   ├── cookies.py         # Cookies 存取、校验、版本号
│   │   ├── history.py         # 历史索引写入、分页查询、过期清理
│   │   └── logging.py         # 结构化日志（脱敏）
│   ├── node/
│   │   ├── runtime.py         # 节点生命周期、角色切换
│   │   ├── election.py        # 选主与续约
│   │   └── heartbeat.py       # 节点心跳与注册表
│   ├── leader/
│   │   ├── bot.py             # Telegram Bot 接入（Telethon 客户端与事件注册）
│   │   ├── handlers.py        # 命令与消息处理（含 /cookies、/history）
│   │   ├── dispatcher.py      # 任务入队、URL 与平台校验、播放列表受理
│   │   ├── progress.py        # 进度聚合（含播放列表批次）与消息编辑
│   │   └── reaper.py          # 故障回收、历史过期清理
│   └── worker/
│       ├── consumer.py        # 任务流消费、并发槽位、租约续期
│       ├── downloader.py      # yt-dlp 封装：预检、播放列表展开、下载
│       ├── uploader.py        # Telethon 上传实现
│       └── cleanup.py         # 临时文件与临时 Cookies 清理
├── src/vdl_monitor/           # 独立 Web 监控子应用（不挂载主流程）
│   ├── __main__.py            # 入口：加载配置、启动 FastAPI/Uvicorn
│   ├── config.py              # 复用 Redis 配置，读取 [monitor] 与环境变量
│   ├── app.py                 # FastAPI 应用、Token 校验、静态页面与 API
│   ├── collector.py           # 只读聚合集群/节点/任务/队列/历史快照
│   ├── models.py              # 监控响应模型
│   └── static/                # index.html / app.js / style.css
├── tests/
│   ├── unit/                  # 状态迁移、选举 Lua、进度节流、Cookies 校验、大小预检、监控聚合
│   └── integration/           # 基于真实 Redis 的多节点集成测试
└── deploy/
    ├── Dockerfile
    ├── Dockerfile.monitor     # 监控子应用镜像（不含 ffmpeg/Deno）
    ├── redis-compose.yml      # 独立部署单机 redis，对外暴露端口
    ├── docker-compose.yml     # 多个 node（可 scale）+ bgutil-provider（PO Token），连接外部 redis
    ├── monitor-compose.yml    # 监控子应用独立编排
    └── config.example.toml
```

主要依赖：`yt-dlp`、`telethon`、`redis-py`（含 asyncio）、`pydantic-settings`、`structlog`；监控子应用可选依赖 `fastapi`、`uvicorn`；可选 `prometheus-client`。系统依赖 `ffmpeg` 与 JS 运行时（Docker 镜像内置 Deno，用于 yt-dlp 求解 YouTube JS 挑战；首次使用会拉取 EJS 求解组件并缓存）。

并发模型：单进程 asyncio；下载等阻塞调用放线程池（`asyncio.to_thread` / `ThreadPoolExecutor`），并发数由节点 `concurrency` 限制；Redis 操作使用异步客户端。

## 11. 可靠性与边界处理

| 场景 | 处理 |
| --- | --- |
| Leader 崩溃 | 租约 15s 过期，其他节点当选；新 Leader 根据任务 Hash 接管进度回写与回收 |
| 网络抖动导致误判失主 | 旧 Leader 停止 Bot 前检查租约；fencing term 拒绝旧任期写操作；仅 Leader 接收 Telethon 更新 |
| Worker 崩溃 | 任务租约 60s 过期，Reaper 重入队；已完成上传的通过 `result_message_id` 幂等判定；播放列表展开中断后按 `index` 去重续建子任务 |
| Redis 不可用（单机） | 节点进入只读重试态，停止拉取任务；Redis 恢复后重新参与选举/消费；单机 Redis 为单点，需挂载持久化卷并定期备份 AOF/RDB |
| 重复任务投递 | 认领时 Lua 校验 `status in (queued, expanding)`，只有一次成功 |
| 用户重复提交同一链接 | 可选去重：非终态同 URL 直接复用任务 |
| 取消正在下载的任务 | 写 `cancel` 标记；Worker 进度钩子/上传前检查，尽快中止并清理；取消 `batch` 批次父任务级联全部子任务 |
| 磁盘写满 | 认领前检查剩余空间，不足则跳过并上报节点容量告警 |
| 超大文件（>2GB） | 预检估算超限时按清晰度从高到低自动降级（最多 `max_downgrade_attempts` 次）；降级后仍超限则失败 `too_large` 不重试；大小未知时以 `max_filesize=2GB` 硬限制 + 下载后实际大小校验触发降级重试，超限文件（含部分文件）立即删除；播放列表仅超限条目失败 |
| 下载文件清理 | 上传成功后立即删除本地文件；超过 2GB 立即删除；任务失败/取消立即清理临时目录；删除失败记录告警并由清理器兜底删除残留 |
| 清晰度设置变更 | 写入 `vdl:settings.quality`，新任务预检时读取生效；运行中任务沿用启动时设置；降级不受设置档位限制，可继续降到更低档位 |
| 播放列表部分失败 | 子任务独立重试与终态；父任务聚合为 `partial`，结果消息列出成功/失败条目 |
| Cookies 缺失或失效 | 无 Cookies 仍尝试公开内容；登录/权限失败归类 `cookie_invalid` 不重试，提示所有者更新 Cookies |
| 非所有者消息 | `sender_id != owner_id` 或非私聊的消息静默忽略（不回复、不创建任务），仅可记 debug 日志 |
| 历史记录过期 | 终态任务写入 `vdl:history` 并设 30 天 TTL；Leader 周期清理索引与悬空成员 |
| Telegram 限流 | 进度编辑节流 + 令牌桶；Telethon 捕获 `FloodWaitError` 按 `e.seconds` 退避重试 |
| Telethon 连接断开 | 客户端自动重连；重连期间事件回调暂停，恢复后继续处理；上传失败按任务重试策略处理 |
| 多节点同时连接同一 Bot | 仅 Leader 的 `bot_client` 设置 `receive_updates=True`；所有节点的 `upload_client` 强制 `receive_updates=False`，只做上传 |
| Leader 同时执行下载/上传 | 下载在线程池执行，上传用独立 `upload_client`，与 Bot 事件循环隔离；Leader 降级时仅停止 Bot 与调度组件，Worker 运行时与在途任务不受影响；仅进程退出时按 Worker 优雅退出流程处理 |
| 滚动升级 | 先发信号优雅退出：Leader 主动释放租约并断开 Bot，所有节点释放当前任务租约后退出 |

## 12. 安全设计

- **访问控制（单所有者）**：Bot 只服务 `owner_id`；事件处理器入口统一校验 `sender_id == owner_id` 且为私聊，其余来源静默忽略。无多用户、无群组、无角色分级，所有命令均对所有者开放。
- **输入校验**：仅 http/https；URL 解析后拒绝私有/回环/链路本地地址；`platforms.supported` 可选白名单（默认留空允许所有平台，可按需收紧）；限制 URL 长度与任务队列长度（防刷）。注意仅校验初始 URL 主机，公网 URL 重定向至内网地址的 SSRF 风险未做 DNS/重定向级拦截。
- **Cookies 安全**：仅所有者可通过 Bot 写入；内容不写日志、不进入错误消息、不在状态查询中明文展示；Worker 落盘的临时 `cookies.txt` 权限 600 并随任务目录删除；Redis 单机独立部署并开启密码认证，对外暴露端口时需通过防火墙/安全组限制来源，避免直接暴露公网，宿主机数据卷权限受限。
- **凭据管理**：`api_id`、`api_hash`、Bot Token、Redis 密码仅环境变量/密钥注入；Telethon session 文件落盘在受控目录（权限 600），不随镜像分发；日志脱敏（不打印 Token/hash、Cookies、URL 中的敏感查询参数）。
- **Redis 防护**：仅 Compose 内部网络可达，开启密码认证；不映射公网端口；持久化卷仅运维可访问。
- **下载安全**：禁用 yt-dlp 外部下载器；临时目录权限受限；文件名由模板控制避免路径穿越；上传成功或超过 2GB 立即删除文件，任务结束强制清理。
- **权限边界**：所有节点（含 Leader）的 `upload_client` 强制 `receive_updates=False`，仅用于上传文件，不注册事件处理器，避免与 Leader 的 `bot_client` 争抢更新。
- **Web 监控访问控制**：监控子应用只读、不写 Redis、不提供控制操作；API 通过 `VDL_MONITOR_TOKEN` 简单 Token 校验（页面输入后存浏览器本地），默认仅监听本机/内网，公网暴露需前置反向代理与 HTTPS 并通过防火墙限制来源；不展示 Cookies 内容、Telegram 凭据等敏感信息。

## 13. 可观测性

- 结构化 JSON 日志，字段包含 `node_id`、`role`、`term`、`task_id`、`event`。
- 关键日志事件：选主成功/失败/降级、任务入队/认领/预检结果（含清晰度请求与选中档位、大小估算、降级次数、拒绝原因）/展开条目数/重试/终态、上传结果、下载文件删除（原因：上传成功/超过 2GB/失败/取消，及删除失败告警）、Cookies 更新（只记平台、版本、操作人，不记内容）、清晰度设置变更（档位、操作人）、回收与历史清理动作、节点上下线。
- 可选 `/healthz` 本地健康检查端点（角色、Redis 连通性、活跃任务数、磁盘剩余）。
- Web 监控子应用（v0.12）：独立进程只读连接 Redis，提供集群主从节点、节点任务执行、任务队列、死信、历史记录与统计的可视化页面；不新增 Redis key、不修改任务状态，详见第 18 节。
- 可选 Prometheus 指标（v2）：任务吞吐、排队时长、下载耗时、失败原因分布、节点并发利用率。

## 14. 部署与运维

- 镜像内置 `ffmpeg`、`Deno` 与固定版本 `yt-dlp`，定期重建以跟进站点适配。
- `docker-compose` 编排（Redis 与节点分开部署）：
  - `deploy/redis-compose.yml`：独立启动单机 Redis，开启 AOF 持久化，数据卷挂载到宿主机，配置密码认证；通过 `${VDL_REDIS_BIND:-0.0.0.0}:${VDL_REDIS_PORT:-6379}:6379` 对外暴露服务，需用防火墙/安全组限制来源。
  - `deploy/docker-compose.yml`：包含 `node` 服务（同一镜像，多个实例，默认 2~3 个，可按需 `scale`，不同 `node.id` 由 hostname 自动生成；挂载下载临时目录与 session 目录；通过必填环境变量 `VDL_REDIS_URL` 连接独立 Redis）与 `bgutil-provider` 服务（BgUtils PO Token HTTP provider，仅加入 `vdl` 内网，不对外暴露端口，节点通过 `[download].pot_provider_url` 访问）。
  - `deploy/Dockerfile.monitor` + `deploy/monitor-compose.yml`：Web 监控子应用独立镜像与编排（不含 ffmpeg/Deno），单独启动/停止，不依赖节点 compose；复用同一 Redis 与只读挂载的 `config.toml`，默认映射 `${VDL_MONITOR_BIND:-127.0.0.1}:${VDL_MONITOR_PORT:-8080}:8080`，通过 `VDL_MONITOR_TOKEN` 控制访问。
  - 所有节点共享同一个 `config.toml`（只读挂载）与环境变量密钥。
- Redis 为单点：故障期间集群暂停接收与调度，恢复后自动继续；通过 AOF + 定期备份降低数据丢失风险（历史记录与 Cookies 均存于此）。
- 节点无状态（除临时下载目录与本地 session），可任意扩缩容；每个节点（含 Leader）具备完整下载与上传能力（YouTube + X），Leader 同时参与任务消费与上传。
- 升级流程：滚动重启；确保任一时刻至少一个节点存活以维持 Leader。

## 15. 测试策略

- 单元测试：状态迁移 Lua 脚本（真实 Redis）、租约/选举逻辑（模拟时钟）、进度节流、URL/平台校验、错误分类、清晰度候选生成与 2GB 降级选择、大小预检与拒绝、上传成功与超限文件立即删除、Cookies 格式校验与版本号、历史过期清理。
- 集成测试：docker 启动 Redis + 多节点进程，注入 Worker 崩溃/Leader 崩溃/网络分区，验证任务最终完成且不重复上传；验证播放列表展开、部分失败聚合、级联取消、Cookies 热更新、`/quality` 设置生效与降级重试、上传成功后与超限时的本地文件立即删除。
- 端到端测试：用 Telethon 客户端连接测试环境（或 mock Telethon 客户端）验证事件处理、进度编辑、上传流程；重点覆盖 `FloodWaitError` 退避与连接重连。
- 契约测试：mock yt-dlp 输出不同进度/错误形态（含清晰度候选与大小估算、超限降级、降级耗尽、Cookies 失效、播放列表多条目）。
- 监控子应用测试：聚合逻辑单测（Leader/任期/心跳、节点任务归属、队列状态统计、Stream lag/pending、死信、历史分页）、Token 校验与只读边界（不产生写命令）；使用模拟 Redis 或真实 Redis 种子数据验证 API 与页面联调，回归主流程既有单测。

## 16. 里程碑

1. **M0 基础骨架**：配置加载、Redis 连接、日志、项目结构与单测框架。
2. **M1 单节点闭环**：Bot 收发、平台校验、清晰度候选与 2GB 自动降级预检、下载、固定频道上传、进度消息（先不选主）。
3. **M2 分布式核心**：Leader 选举、任务流、租约、回收器、节点心跳、多节点并发。
4. **M3 功能完善**：播放列表展开与聚合、`/cookies` 与 `/quality` 管理、`/history` 与 30 天保留、取消、重试/死信、完整命令集、限流与错误提示。
5. **M4 交付与运维**：Docker 镜像、docker-compose（独立单机 Redis + 多节点）、健康检查、故障演练测试、README/部署说明。

## 17. 已确认需求（v0.5）

| 编号 | 确认结论 | 设计落点 |
| --- | --- | --- |
| 1 | 成品必须全部归档到频道，频道固定唯一 | 7.1、9 配置 `telegram.channel_id` 必填 |
| 2 | 可能存在 >2GB 视频；先自动降级清晰度，降级后仍超限则拒绝下载 | 6.3 预检降级、7.3、8 清晰度候选与降级、错误分类 `too_large` |
| 3 | 需要支持播放列表/合集 | 6.4 展开与聚合、8 播放列表参数、`max_playlist_items` |
| 4 | 每个节点具备全部下载能力；v1 仅支持 X 与 YouTube；Bot 指令配置 Cookies，Cookies 存 Redis | 3.2、6.3、7.2、7.6、5.2、9 `platforms` 与 `cookies` |
| 5 | 节点部署采用 Docker Compose，Redis 单机独立部署并对外暴露服务 | 14 部署方案、`deploy/docker-compose.yml`、`deploy/redis-compose.yml` |
| 6 | 需要持久化历史记录，存 Redis，保留一个月 | 5 `vdl:history`、5.1 TTL、6.6 清理、`history.retention_days=30` |
| 7 | Leader 节点也支持下载和上传 | 2 架构与决策、3.1/3.2、4.3、6.3、7.5 客户端划分、11 可靠性、14 部署 |
| 8 | Telegram Bot 只为我服务（单所有者） | 1、2 决策、3.1、6.2 鉴权、7.1/7.2、9 `telegram.owner_id`、11 非所有者消息、12 访问控制 |
| 9 | 下载清晰度默认平台最大清晰度，可通过 Bot 指令设置；超过 2GB 尝试降级 | 1、2 决策、5 `vdl:settings`、6.3、7.2 `/quality`、7.7、8 清晰度与降级、9 `download.quality` |
| 10 | 下载文件上传成功后或超过 2GB 立即删除 | 1、3.2、5.1、6.3、7.3、7.5、8、11、12、13、15 |

实现阶段可采用的默认值（无需再确认，可配置）：

- 播放列表展开上限 `max_playlist_items = 50`，超出截断并在结果消息提示。
- Cookies 单平台大小上限 512KB，超时/格式非法拒绝写入；运行中任务沿用启动时版本。
- `telegram.owner_id` 必填（配置或 `VDL_TELEGRAM_OWNER_ID`），未配置时 Bot 不处理任何消息；非所有者来源静默忽略。
- 清晰度默认 `max`，可选档位 `max/2160p/1440p/1080p/720p/480p/360p`；设置存 `vdl:settings`，新任务生效。
- 超过 2GB 时按候选从高到低自动降级，最多 `max_downgrade_attempts = 3` 次；降级可低于设置档位，直至最低候选；仍超限则 `too_large` 失败。
- 下载预检大小未知时，以 `max_filesize=2GB` 硬限制 + 下载后实际大小校验触发降级重试。
- 下载文件在上传成功或超过 2GB 时立即删除（含部分下载文件），不等待任务终态或周期清理；删除失败由清理器兜底。
- 历史查询按 `finished_at` 倒序分页，每页 10 条。

## 18. Web 监控子应用（v0.12）

### 18.1 定位与边界

- 新增独立子应用 `vdl_monitor`（目录 `src/vdl_monitor/`），入口 `python -m vdl_monitor --config config.toml`，独立构建、独立部署、独立启动。
- **不挂载主流程**：主流程 `vdl` 不导入、不启动监控子应用，不修改主流程入口与运行时；监控仅复用 `vdl.core.keys`、`vdl.core.models` 的数据结构定义，不依赖 Bot、yt-dlp、Telethon、ffmpeg。
- **严格只读**：仅执行 Redis 读命令（`GET`、`HGETALL`、`SMEMBERS`、`PTTL`、`SCAN`、`XINFO`、`XPENDING`、`XLEN`、`XREVRANGE`、`ZREVRANGE` 及读 pipeline），不写入、不删除、不新增 Redis key，不改变任务状态。
- 不提供取消、重试、修改 Cookies/清晰度等控制操作。
- 不依赖节点集群存活：集群无节点或 Redis 断开时页面展示空态/断连状态，Redis 恢复后自动恢复刷新。

### 18.2 技术形态与访问控制

- 后端：FastAPI + Uvicorn + redis.asyncio + Pydantic，单进程 asyncio。
- 前端：原生 HTML/CSS/JS 单页，随服务静态托管，无 Node 构建链、无外部 CDN 依赖。
- 访问控制：简单 Token，`VDL_MONITOR_TOKEN`（或 `[monitor].token`）配置；页面输入令牌后存浏览器本地，API 请求携带（`Authorization: Bearer <token>` 或 `X-Monitor-Token`）；未配置 Token 时仅建议本机/内网使用；`/healthz` 不返回敏感信息。
- 刷新：前端轮询，默认每 `refresh_interval` 秒（默认 2 秒）请求聚合接口，支持暂停/恢复与手动刷新；页面显示最后刷新时间与 Redis 连接状态。

### 18.3 数据来源与口径

| 监控项 | Redis 数据与口径 |
| --- | --- |
| 当前 Leader / 任期 / 租约剩余 | `vdl:leader`（值 + `PTTL`）、`vdl:leader:term` |
| 节点列表与存活 | `vdl:nodes` Hash、`vdl:node:{id}:hb` 是否存在及 `PTTL` |
| 节点角色 | 以 `vdl:leader` 实际租约值为准；`vdl:nodes` 中 `role` 仅作参考，避免旧 Leader 残留误判 |
| 节点执行中的任务 | `vdl:tasks:active` + pipeline 读取 `vdl:task:{id}`，按 `worker_id`、`status`、`vdl:task:{id}:lease` 归类 |
| 任务进度与元数据 | `vdl:task:{id}` 的 `progress`（`stage/percent/speed/eta/downloaded/total`）、`meta`（标题、清晰度等）、`attempts`、`error`、各时间戳 |
| 节点并发利用率 | 节点名下处于 `running/uploading` 且持有租约的 `item` 任务数 / 节点 `concurrency`；`batch` 展开阶段持有租约计入，展开完成后 `running` 聚合态无租约不计入并发 |
| 任务队列 | `vdl:tasks:active` 按状态分布（`queued/expanding/running/uploading`）；`XINFO GROUPS`（消费组 `workers`）、`XINFO CONSUMERS`、`XPENDING`；`XLEN` 仅作 Stream 历史长度展示，不作为排队数（消息消费后立即 `XACK` 且 Stream 未裁剪） |
| 死信 | `vdl:tasks:dlq` 的 `XLEN` 与 `XREVRANGE` 最近记录 |
| 统计与历史 | `vdl:stats` Hash；`vdl:history` ZSET 按 `finished_at` 倒序分页读取对应任务 Hash |

- 所有批量读取使用 pipeline；需要扫描时使用 `SCAN` 而非 `KEYS`；单次请求设置 Redis 超时。
- Redis 异常时聚合接口返回 503/明确错误状态，页面展示"Redis 不可用"，不阻塞进程。

### 18.4 后端接口

| 接口 | 说明 |
| --- | --- |
| `GET /` | 监控单页（静态资源） |
| `GET /api/overview` | 集群总览：Leader、任期、租约剩余、在线/离线节点数、各状态任务数、死信数、统计计数、Redis 连接状态 |
| `GET /api/nodes` | 节点列表：节点 ID、角色（Leader/Follower/Offline）、心跳 TTL、并发数、当前任务数、并发利用率、版本、启动时间 |
| `GET /api/nodes/{node_id}/tasks` | 指定节点执行中的任务：任务 ID、批次/标题、状态、阶段、进度、速度/ETA、attempts、租约剩余、更新时间 |
| `GET /api/queue` | 队列视图：状态分布、Stream 消费组 `lag/pending/consumers`、排队/解析中任务列表、最近死信 |
| `GET /api/history?page=&page_size=` | 最近历史记录（按 `finished_at` 倒序分页，默认每页 20 条，上限 100 条） |
| `GET /api/stats` | 统计信息：`vdl:stats` 计数、活跃任务数、历史总数 |
| `GET /healthz` | 健康检查：服务存活与 Redis 连通性（不含敏感信息） |

- `/api/*` 统一校验 Token；未配置 Token 时跳过校验并记录启动告警。
- 监控接口只读，不提供任何 `POST/PUT/DELETE` 写接口。

### 18.5 页面设计

1. **顶部状态栏**：Redis 连接状态、最后刷新时间、自动刷新开关、手动刷新按钮、Token 输入/清除。
2. **总览卡片**：Leader 节点与任期、Leader 租约剩余、在线/离线节点数、运行/上传中任务数、排队/解析中任务数、死信数、统计计数。
3. **主从节点表**：节点 ID、角色（Leader/Follower/Offline）、心跳剩余 TTL、并发数、当前任务数/利用率、版本、启动时间；Leader 高亮、离线节点置灰。
4. **节点任务执行区**：点击节点展开其任务列表，展示任务 ID、批次/标题、状态、阶段（下载/合并/上传）、进度条、速度、ETA、attempts、租约剩余、更新时间；支持按状态筛选。
5. **任务队列区**：各状态任务数量、Stream 消费组 `lag/pending/consumers`、排队任务列表、最近死信记录；支持搜索与筛选。
6. **历史与统计区**：最近历史记录分页列表（任务 ID、状态、标题、URL、完成时间）与统计计数。
7. 页面响应式布局，中文界面，空数据与断连均有明确提示。

### 18.6 配置

- 复用现有 `config.toml` 的 `[redis]`（`url`、`key_prefix`）以及 `VDL_REDIS_URL`、`VDL_REDIS_PASSWORD`。
- 新增 `[monitor]`：`host`（默认 `0.0.0.0`，本机部署建议 `127.0.0.1`）、`port`（默认 `8080`）、`refresh_interval`（默认 `2`）、`token`（默认空）。
- 环境变量覆盖：`VDL_MONITOR_HOST`、`VDL_MONITOR_PORT`、`VDL_MONITOR_TOKEN`。
- `pyproject.toml` 增加 `monitor` 可选依赖组（`fastapi`、`uvicorn`）与 `vdl-monitor` 命令入口。

### 18.7 部署与独立启动

- 新增 `deploy/Dockerfile.monitor`：基于 Python 镜像安装 `.[monitor]`，不安装 ffmpeg/Deno，入口 `python -m vdl_monitor --config /app/config.toml`。
- 新增 `deploy/monitor-compose.yml`：独立服务 `web-monitor`，只读挂载 `config.toml`，通过 `VDL_REDIS_URL`/`VDL_REDIS_PASSWORD` 连接同一 Redis，默认端口映射 `${VDL_MONITOR_BIND:-127.0.0.1}:${VDL_MONITOR_PORT:-8080}:8080`，配置 `host.docker.internal:host-gateway` 便于同机访问宿主机 Redis，`restart: unless-stopped`。
- 启动方式：
  - 本地：`pip install -e ".[monitor]"` 后执行 `PYTHONPATH=src python -m vdl_monitor --config deploy/config.toml`。
  - Docker：`docker compose -f deploy/monitor-compose.yml up -d --build`。
- 与 `deploy/docker-compose.yml`（节点集群）完全独立，可分别启动/停止/升级。

### 18.8 非目标

- 不提供任务取消、重试、Cookies/清晰度修改等控制操作。
- 不做历史时序存储、告警推送或长期指标聚合（v2 可结合 Prometheus）。
- 不修改主流程数据结构、不新增 Redis key、不改变任务调度与选举逻辑。
- 不替代结构化日志与 Prometheus 指标。

### 18.9 已确认项

| 项目 | 确认结论 |
| --- | --- |
| 技术形态 | FastAPI + Uvicorn + 原生 HTML/CSS/JS 单页，无前端构建链 |
| 访问控制 | 简单 Token（`VDL_MONITOR_TOKEN`），页面输入后存浏览器本地 |
| 刷新方式 | 前端轮询，默认 2 秒，可暂停与手动刷新 |
| 监控范围 | 严格只读 + 最近历史记录与统计信息，不提供写操作 |
| 部署方式 | 独立目录、独立入口、独立 Dockerfile 与 compose，不挂载主流程 |
