# 分布式视频下载器（video-bot-next）

基于 **yt-dlp + Telethon + Redis** 的分布式视频下载服务。通过 Telegram Bot 接收下载请求，多节点竞争选主并由 Leader 统一调度任务，下载完成后自动上传到固定归档频道。

详细设计见 [docs/design.md](docs/design.md)。

## 该项目解决了什么问题

- **下载与归档流程自动化**：把「提交链接 → 解析/下载 → 上传归档」串成一条无人值守链路，无需守着电脑手动保存、转存文件。
- **Telegram 大文件与视频元数据问题**：由节点通过 MTProto 直接上传到固定归档频道，规避 Bot API 的大小限制；上传前用 ffprobe 读取真实宽高与时长并显式写入视频属性，避免视频被显示为正方形或时长为 `00:00`。
- **多平台与合集批量处理**：统一支持 YouTube / X（Twitter）链接与播放列表、合集，自动展开子任务并并行调度，支持部分成功汇总。
- **2GB 上传上限与清晰度权衡**：默认下载最高清晰度，超过 2GB 时自动逐级降级，避免人工反复选择格式；所有候选均超限时明确拒绝。
- **需要登录的内容难以稳定获取**：统一管理各平台 Netscape 格式 Cookies，支持热更新、删除与探测；Cookies 未配置或失效时会明确告知用户并给出配置方法。
- **单机下载不稳定、故障后状态丢失**：多节点同构部署，基于 Redis 租约选主与自动切换，配合任务租约、续期、重试上限、死信与终态幂等结算，节点重启或 Leader 切换不丢任务。
- **集群运行状态不透明**：提供独立只读 Web 监控子应用，集中展示 Leader、节点、任务队列、死信、历史与统计信息，且不挂载主流程、不写 Redis。

## 功能特性

- **多节点分布式部署**：所有节点同构，均具备下载与上传能力；通过 Redis 租约选举 Leader，Leader 故障后自动切换，不中断 Worker 运行时。
- **Telegram 单所有者模式**：Bot 仅响应配置的 `owner_id` 私聊消息与按钮回调，其他用户/群消息静默忽略。
- **固定频道归档**：所有下载成品统一上传到配置的归档频道，上传成功后立即删除本地文件。
- **支持平台**：支持所有 yt-dlp 可解析的平台；默认不限制平台（`platforms.supported` 留空），可按平台名/域名配置可选白名单；提交阶段仍拦截内网/回环地址与非 http/https 链接。
- **播放列表 / 合集**：统一任务模型，播放列表自动展开为子任务并并行调度，支持部分成功汇总；条目上限默认 50。
- **清晰度控制**：默认使用平台最大清晰度，可通过 `/quality set` 设置上限；超过 2GB 时自动逐级降级，所有候选均超限或降级次数耗尽则拒绝下载。
- **Cookies 管理**：通过 Bot 指令配置各平台 Netscape 格式 Cookies，保存在 Redis 中并支持热更新、删除与探测；自动将空格分隔行转换为制表符格式。
- **任务可靠性**：Redis Stream 分发、任务租约与续期、租约过期回收、重试上限与死信、终态幂等结算。
- **进度反馈**：进度消息实时展示执行节点与阶段（下载中/上传中）及百分比、速度、ETA；批次消息展示各运行子任务的节点、阶段与进度。
- **历史记录**：任务终态写入历史索引，保留 30 天，可通过 Bot 分页查询。
- **Web 监控子应用**：独立部署、独立启动的只读监控页面，连接同一 Redis 展示 Leader/节点状态、节点任务执行、任务队列、死信、历史与统计；不挂载主流程、不写 Redis，支持 Token 访问控制与前端轮询。
- **视频元数据修复**：下载后通过 ffprobe 读取真实宽高与时长并显式传入 Telegram `DocumentAttributeVideo`，避免视频被显示为正方形或 `00:00`。

## 架构概览

```text
                    Telegram
             (owner 私聊 / 归档频道)
                  /            ^
       更新/回复 |              | 上传成品
                 v              |
          +-----------------------------+
          |   Leader 节点（选举产生）      |
          |  Bot / 调度 / 进度 / 回收     |
          +--------------+--------------+
                         | 任务流 / 状态
                         v
          +-----------------------------+
          |         Redis (单机)         |
          | 选主租约 / Stream / 任务状态   |
          | Cookies / 设置 / 历史         |
          +--------------+--------------+
                         ^
          +--------------+--------------+
          |                             |
   +--------------+              +--------------+
   |   Worker 节点 |  ...         |   Worker 节点 |
   | 下载 / 上传   |              | 下载 / 上传   |
   +--------------+              +--------------+
```

每个节点同时运行 Worker；Leader 额外运行 Bot、调度、进度回写与回收组件。Leader 失主时只停止 Leader 组件，在途下载与上传不受影响。

## 目录结构

```text
video-bot-next/
├── README.md
├── pyproject.toml
├── docs/
│   └── design.md                  # 详细设计文档（含变更记录）
├── deploy/
│   ├── Dockerfile                 # 含 ffmpeg、Deno、yt-dlp 运行环境
│   ├── Dockerfile.monitor         # Web 监控子应用镜像（不含 ffmpeg/Deno）
│   ├── redis-compose.yml          # 独立部署 Redis，对外暴露端口
│   ├── docker-compose.yml         # 多个 node（可 scale），连接外部 Redis
│   ├── monitor-compose.yml        # Web 监控子应用独立编排
│   └── config.example.toml        # 配置示例
├── src/vdl/
│   ├── __main__.py                # 服务入口
│   ├── config.py                  # TOML 配置与环境变量覆盖
│   ├── core/                      # 模型、Lua 脚本、任务存储、校验、清晰度、Cookies、历史
│   ├── node/                      # 选主、心跳、节点运行时
│   ├── leader/                    # Bot 事件处理、命令、调度、进度、回收
│   └── worker/                    # 流消费、yt-dlp 下载、Telethon 上传、文件清理
├── src/vdl_monitor/               # 独立只读 Web 监控子应用（不挂载主流程）
│   ├── __main__.py                # 监控服务入口
│   ├── config.py                  # 复用 Redis 配置与 [monitor] 配置
│   ├── app.py                     # FastAPI 应用、Token 校验与静态页面
│   ├── collector.py               # 只读聚合集群/节点/任务/队列/历史
│   ├── models.py                  # 监控响应模型
│   └── static/                    # 原生 HTML/CSS/JS 页面
└── tests/unit/                    # 单元测试（含监控聚合与接口测试）
```

## 前置条件

- Docker 与 Docker Compose（推荐部署方式）
- Telegram 凭据：
  - `api_id`、`api_hash`：从 <https://my.telegram.org> 获取
  - `bot_token`：从 @BotFather 创建 Bot 获取
  - `owner_id`：你的 Telegram 数字 user_id（可用 @userinfobot 查询）
  - 归档频道 ID（形如 `-100xxxxxxxxxx`）：Bot 必须已加入该频道并具备发消息权限（建议设为管理员）
- 服务器可访问 Telegram 与 YouTube / X（必要时配置代理）

> 容器镜像已内置 `ffmpeg`（含 `ffprobe`）与 `Deno`；新版 yt-dlp 解析 YouTube 需要 JS 运行时与 EJS 挑战求解组件，运行时首次使用会拉取并缓存求解组件。镜像同时安装 `yt-dlp[curl-cffi]`，为部分站点提供浏览器 TLS 指纹模拟（impersonation），避免因缺少 `curl_cffi` 被站点返回 403。

> YouTube 对部分出口 IP / 客户端会触发 “Sign in to confirm you're not a bot”。项目镜像已内置 BgUtils PO Token 插件，`docker-compose.yml` / `docker-compose.hub.yml` 内置 `bgutil-provider` 服务（PO Token 生成服务），节点通过 `[download].pot_provider_url` 访问它。PO Token 不能绕过基于 IP 的登录限制，仍可能需要在 Bot 中配置 YouTube Cookies。

## 部署流程（Docker Compose）

整体部署由四部分组成：**独立 Redis**、**3 个同构节点**（自动选主并运行 Bot，同时启动内置的 `bgutil-provider` PO Token 服务）、**监控子应用**（独立 Web 服务，只读连接同一 Redis）。以下命令均在 `deploy/` 目录执行。

### 1. 准备配置

```bash
cd deploy
cp config.example.toml config.toml
```

编辑 `config.toml`，至少确认以下配置：

```toml
[node]
concurrency = 2
download_dir = "/data/downloads"

[telegram]
session_dir = "/data/sessions"
channel_id = "-100xxxxxxxxxx"         # 固定归档频道，Bot 需有发帖权限

[platforms]
supported = ["youtube", "x"]
max_playlist_items = 50

[download]
quality = "max"
max_filesize = "2G"
max_downgrade_attempts = 3
pot_provider_url = "http://bgutil-provider:4416"  # Compose 内置 PO Token 服务；留空禁用

[upload]
max_size = "2G"
```

[docker-compose.yml](deploy/docker-compose.yml) 与 [monitor-compose.yml](deploy/monitor-compose.yml) 默认都已挂载 `./config.toml`（容器内路径 `/app/config.toml`），无需再手动修改挂载配置；请确保 `deploy/config.toml` 存在且配置正确。

### 2. 配置环境变量

在 `deploy/` 目录创建 `.env`（不要提交到版本库）：

```dotenv
VDL_REDIS_URL=redis://redis:6379/0
VDL_REDIS_PASSWORD=请替换为强密码
VDL_REDIS_BIND=0.0.0.0
VDL_REDIS_PORT=6379
VDL_TELEGRAM_API_ID=1234567
VDL_TELEGRAM_API_HASH=your_api_hash
VDL_TELEGRAM_BOT_TOKEN=123456:your_bot_token
VDL_TELEGRAM_OWNER_ID=123456789
VDL_MONITOR_BIND=127.0.0.1
VDL_MONITOR_PORT=8080
VDL_MONITOR_TOKEN=请替换为访问令牌
```

环境变量说明：

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `VDL_REDIS_URL` | 是 | 节点与监控子应用连接 Redis 的地址；默认 Docker 部署使用共享网络 `vdl-net`，填 `redis://redis:6379/0`（Redis 容器服务名）；跨机部署时填 `redis://<Redis 主机 IP>:6379/0` |
| `VDL_REDIS_PASSWORD` | 是 | Redis 密码，用于独立 Redis 服务与节点连接认证 |
| `VDL_REDIS_BIND` | 否 | 独立 Redis 对外绑定的宿主机地址，默认 `0.0.0.0` |
| `VDL_REDIS_PORT` | 否 | 独立 Redis 对外暴露的宿主机端口，默认 `6379` |
| `VDL_TELEGRAM_API_ID` | 是 | Telegram API ID |
| `VDL_TELEGRAM_API_HASH` | 是 | Telegram API Hash |
| `VDL_TELEGRAM_BOT_TOKEN` | 是 | Bot Token |
| `VDL_TELEGRAM_OWNER_ID` | 是 | 唯一所有者 user_id（仅通过 `.env` 注入） |
| `VDL_MONITOR_BIND` | 否 | 监控子应用在宿主机上的绑定地址，默认 `127.0.0.1`；对外提供需配合防火墙/反向代理 |
| `VDL_MONITOR_PORT` | 否 | 监控子应用在宿主机上的端口，默认 `8080` |
| `VDL_MONITOR_TOKEN` | 否 | 监控页面/API 访问令牌；留空则不鉴权 |
| `VDL_CONFIG` | 否 | 配置文件路径，默认 `/app/config.toml` |

### 3. 启动独立 Redis

Redis 单独通过 [redis-compose.yml](deploy/redis-compose.yml) 部署，默认映射 `${VDL_REDIS_BIND:-0.0.0.0}:${VDL_REDIS_PORT:-6379}:6379` 对外暴露服务：

```bash
docker compose -f redis-compose.yml up -d
```

说明：

- Redis 开启 AOF 持久化并挂载 `redis-data` 卷。
- 暴露端口默认监听 `0.0.0.0`，请务必设置强密码并通过防火墙/安全组限制可访问来源，不要直接暴露到公网。
- 如需更改绑定地址或端口，在 `.env` 中设置 `VDL_REDIS_BIND`、`VDL_REDIS_PORT`，并同步修改 `VDL_REDIS_URL`。

### 4. 启动节点服务（3 个节点）

```bash
docker compose up -d --build
```

`deploy/docker-compose.yml` 默认设置 `deploy.replicas: 3`，会启动 3 个同构节点容器；节点通过 `VDL_REDIS_URL` 连接独立部署的 Redis。3 个节点启动后自动竞争选主，其中 1 个成为 Leader 并运行 Bot，其余作为 Worker；如需调整节点数量：

```bash
docker compose up -d --scale node=3
```

说明：

- 每个节点默认以容器 hostname 作为 `node.id`，无需手动区分；如需固定节点 ID，可在 `config.toml` 中设置，但不要给多个副本配置相同 `node.id`。
- 节点 session 与下载临时目录使用 `node-data` 卷。
- Redis、节点与监控子应用通过共享 Docker 网络 `vdl-net` 通信（由 `redis-compose.yml` 创建），直接使用服务名 `redis:6379`，不经过 `host.docker.internal` 端口转发，减少宿主网络抖动导致的 Redis 超时。

### 5. 部署子项目：Web 监控子应用

监控子应用（`src/vdl_monitor/`）是独立部署、独立启动的只读 Web 服务，复用 `deploy/.env` 中的 Redis 配置，只读连接同一 Redis，不写 Redis、不挂载主流程。监控变量（`VDL_MONITOR_BIND`、`VDL_MONITOR_PORT`、`VDL_MONITOR_TOKEN`）已在第 2 步的 `.env` 中配置。

构建并启动：

```bash
docker compose -f monitor-compose.yml up -d --build
```

验证与查看日志：

```bash
docker compose -f monitor-compose.yml ps
docker compose -f monitor-compose.yml logs -f
curl -sS http://127.0.0.1:8080/healthz
```

访问 `http://127.0.0.1:8080/`，如配置了 Token，在页面顶部输入并保存。监控页面每 2 秒自动刷新，展示：

- 当前 Leader、任期、Leader 租约剩余、在线/离线节点
- 主从节点表、心跳剩余、并发利用率；点击节点查看该节点执行中的任务、阶段、进度、速度/ETA、租约剩余
- 任务队列状态分布、Stream 消费组 `lag/pending/consumers`、排队/解析中任务、最近死信
- 最近历史记录与统计信息

监控子应用也挂载 `./config.toml`，其配置项位于 `[monitor]` 分区（`host`、`port`、`refresh_interval`），并支持环境变量 `VDL_MONITOR_HOST`、`VDL_MONITOR_PORT` 覆盖；访问令牌由 `VDL_MONITOR_TOKEN` 注入。

本地直接启动（不使用 Docker 时）：

```bash
pip install -e ".[monitor]"
VDL_REDIS_URL=redis://127.0.0.1:6379/0 VDL_MONITOR_TOKEN=your-token \
  PYTHONPATH=src python -m vdl_monitor --config deploy/config.toml
```

### 6. 检查运行状态

```bash
docker compose ps
docker compose logs -f node
docker compose -f monitor-compose.yml ps
```

日志中出现以下事件表示运行正常：

- `node_started`：节点启动
- `worker_started`：Worker 启动
- `leader_acquired` / `becoming_leader`：节点当选 Leader
- `bot_started`：Leader 的 Bot 登录成功

可通过 Redis 查看当前 Leader：

```bash
docker compose -f redis-compose.yml exec redis redis-cli -a '你的Redis密码' GET vdl:leader
```

监控子应用健康检查：

```bash
curl -sS http://127.0.0.1:8080/healthz
```

### 7. 初始化 Cookies（首次下载前）

部分平台内容需要登录态。在 Telegram 中私聊 Bot（必须是 `owner_id` 对应账号）：

1. 发送 `/cookies set <平台>`（如 `/cookies set youtube`、`/cookies set x`；其他平台请使用域名，如 `/cookies set bilibili.com`）
2. 按提示上传 Netscape 格式的 `cookies.txt` 文件（制表符分隔的 7 列；空格分隔会自动转换）
3. 发送 `/cookies test <平台>` 验证可用性；非 youtube/x 平台需附带具体链接：`/cookies test <平台> <url>`

Cookies 保存在 Redis 的 `vdl:cookies:{platform}`，更新后对新任务立即生效，无需重启节点。YouTube/X 未配置时会在受理消息中提示；任意平台下载失败被判定为 Cookie 问题时，失败消息会附带配置指引。

## Bot 使用说明

Bot 仅响应所有者的私聊消息。可用命令：

| 命令 | 说明 |
| --- | --- |
| `/dl <url>` | 提交下载；也可直接发送包含链接的消息 |
| `/status <task_id>` | 查看任务或批次进度 |
| `/cancel <task_id>` | 取消任务或批次（批次会级联取消子任务） |
| `/history [页码]` | 查看最近 30 天历史记录 |
| `/queue` | 查看排队与执行中任务 |
| `/quality` | 查看当前清晰度设置 |
| `/quality set <max\|2160p\|1440p\|1080p\|720p\|480p\|360p>` | 设置清晰度上限 |
| `/cookies` | 查看各平台 Cookies 状态 |
| `/cookies set <平台>` | 配置平台 Cookies（支持任意平台名/域名） |
| `/cookies del <平台>` | 删除平台 Cookies |
| `/cookies test <平台> [url]` | 轻量探测 Cookies 是否可用（非 youtube/x 需提供 url） |
| `/nodes` | 查看节点列表与心跳 |
| `/stats` | 查看统计信息 |
| `/leader` | 查看 Leader、任期与续约时间 |

下载任务提交后 Bot 会回复一条进度消息并持续编辑，展示执行节点、当前阶段（下载中/上传中）、百分比；下载阶段附带速度与 ETA。完成后消息显示标题、清晰度与归档频道链接。

## 配置参考

完整配置项见 [deploy/config.example.toml](deploy/config.example.toml)，主要分区：

| 分区 | 说明 |
| --- | --- |
| `[node]` | 节点 ID、并发数、下载目录、心跳与租约 TTL |
| `[redis]` | key 前缀、连接/命令超时、重试次数与连接池（地址与密码通过 `VDL_REDIS_URL`、`VDL_REDIS_PASSWORD` 注入） |
| `[leader]` | Leader 租约 TTL、正常续约间隔、异常快速重试间隔、宽限缓冲与回收间隔 |
| `[telegram]` | session 目录、归档频道、MTProto 代理（凭据与所有者通过 `.env` 注入） |
| `[platforms]` | 可选平台白名单（留空=允许所有 yt-dlp 支持的平台）与播放列表展开上限 |
| `[download]` | 默认清晰度、2GB 上限、最大降级次数、下载代理、PO Token provider 地址 |
| `[cookies]` | Cookies 内容大小上限（默认 512K） |
| `[history]` | 历史保留天数（默认 30） |
| `[upload]` | MTProto 单文件上传上限（默认 2G） |

## 本地开发与测试

要求 Python >= 3.11、Redis、ffmpeg、ffprobe、Deno（用于 yt-dlp 解析 YouTube）。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[monitor]"

# 运行单元测试
PYTHONPATH=src python -m unittest discover -s tests -p 'test_*.py'

# 启动服务（需先启动本地 Redis 并配置 config.toml 与环境变量）
export VDL_REDIS_PASSWORD=vdltest
export VDL_TELEGRAM_API_ID=...
export VDL_TELEGRAM_API_HASH=...
export VDL_TELEGRAM_BOT_TOKEN=...
export VDL_TELEGRAM_OWNER_ID=...
PYTHONPATH=src python -m vdl --config /path/to/config.toml
```

## 运行限制与注意事项

- 仅支持配置的单一所有者私聊，不支持多用户或群聊。
- 支持所有 yt-dlp 可解析的平台；归档频道固定为一个。平台适配依赖 yt-dlp 版本，需随镜像升级跟进。
- 单文件上传上限 2GB；默认最大清晰度超过 2GB 时会尝试降级，所有候选均超限则拒绝下载。
- 下载文件在上传成功后立即删除；超过 2GB 的部分文件也会立即删除，不保留本地副本。
- Cookies 以明文保存在 Redis 中；Redis 独立部署并对外暴露端口时，请设置强密码并通过防火墙/安全组限制访问来源，避免直接暴露公网。
- Bot session 与上传 session 保存在 `session_dir`（容器内 `/data/sessions`），请持久化该目录，避免频繁重新登录触发 Telegram FloodWait。
- 历史记录保留 30 天，过期索引由 Leader 定期清理。
- 生产环境请通过 `.env` 或密钥管理注入凭据，不要把真实 Token、API Hash、Cookies 提交到仓库。
