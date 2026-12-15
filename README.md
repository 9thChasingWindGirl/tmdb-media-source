# TMDB 媒体数据源（自维护镜像）

按 Tiny Media Manager 的刮削方式，用 GitHub Actions 每日增量抓取 TMDB 影视元数据与图片，全部落到本仓库。目的：**TMDB 源站故障或被限流时，海报墙照常工作**——读的就是本仓库的静态文件。

## 产物是通用标准，不绑定任何播放器

抓取结果同时产出两套格式，谁都能用：

| 目录 | 内容 | 适配对象 |
|---|---|---|
| `library/` | Kodi/TMM 兼容 `movie.nfo` / `tvshow.nfo` / `season.nfo` / 每集 `.nfo` + 本地 `poster.jpg`/`fanart.jpg`/`logo`/季海报/集剧照 | Kodi、Jellyfin、Emby、Plex、Tiny Media Manager 等任意支持 NFO 的播放器/媒体服务器，直接扫描即可 |
| `json/` | 中立 JSON：`tmdb` 原始字段 + `local` 本地资源相对路径 + `meta` 抓取信息 | 自研海报墙 / 任意前端（结构见下），你需要什么字段自己取 |
| `catalog/` | `all.json` / `movies.json` / `tv.json` 全量索引 | 快速列表、搜索、分页 |
| `manifest.json` | 数据源元信息、统计、目录说明 | 消费端自检 |

`json/<...>.json` 结构（中立，无播放器专有字段）：

```json
{
  "schema": "tmdb-media-source/v1",
  "tmdb": { "...TMDB 原始详情，含 credits/videos/keywords 等..." },
  "local": { "poster": "library/movies/.../poster.jpg", "fanart": "...", "logo": "..." },
  "meta": { "fetched_at": "...", "language": "zh-CN", "used_fallback_language": false, "discovered_via": "popular" }
}
```

图片路径是仓库内相对路径。消费端按运行环境拼前缀即可：
- GitHub 原始文件：`https://raw.githubusercontent.com/<owner>/<repo>/main/`
- jsDelivr CDN（推荐，快且省 raw 流量）：`https://cdn.jsdelivr.net/gh/<owner>/<repo>@main/`
- GitHub Pages：开 Pages 后用站点根路径

## 工作原理

1. **发现**：每个发现源（trending / popular / top_rated，可配）每天各拉 `DISCOVER_PAGES` 页候选 ID，去重入队；`scraper/watchlist.json` 里手动指定的 ID 优先抓。
2. **轮转**：每次运行只抓 `DAILY_QUOTA`（默认 120）条，`REQUEST_BUDGET`（默认 450）硬上限防止超时。今天没抓完的留在队列，明天继续——慢慢积累，不冲击 TMDB。
3. **限速与退避**：每次请求后固定间隔（默认 0.12s）；遇 429 读 `Retry-After` 指数退避；5xx 同样退避；单条最多重试 5 次。
4. **语言回退**：中文（zh-CN）优先，标题/简介缺失时自动用英文补齐。
5. **断点续传**：每条抓完立即写 `scraper/state.json`（processed / failed / queue / 分页游标）。中途失败不影响已抓数据，下次跳过成功项、重试失败项。
6. **索引重建**：每轮结束扫描 `json/` 全量重建 `catalog/` 和 `manifest.json`，保证与磁盘一致。

## 配置

在仓库 **Settings → Secrets and variables → Actions** 添加其一（推荐 Bearer）：

| 名称 | 说明 |
|---|---|
| `TMDB_BEARER_TOKEN` | TMDB v4 read access token（推荐） |
| `TMDB_API_KEY` | TMDB v3 API key（二选一，都没有会报错退出） |

TMDB token 申请：https://www.themoviedb.org/settings/api

可选环境变量（在 workflow 里或本地 `.env` 设置）：见 `scraper/config.py`，常用：

- `DAILY_QUOTA` 每次抓取条数（默认 120）
- `DISCOVER_SOURCES` 发现源，逗号分隔（默认 `trending_day,popular,top_rated`，另支持 `now_playing`/`on_the_air`/`genre:<id>`）
- `LANGUAGE` / `FALLBACK_LANGUAGE` 元数据语言（默认 zh-CN / en-US）
- `REFRESH_DAYS` 已抓条目多少天后刷新（预留）
- `FETCH_EPISODE_STILLS` 是否下载每集剧照（请求量大，默认关）
- `POSTER_SIZE` / `BACKDROP_SIZE` / `LOGO_SIZE` 图片尺寸

## 手动运行

```bash
export TMDB_BEARER_TOKEN="你的token"
python scraper/scrape.py          # 抓一批
python scraper/selftest.py        # 离线自测（无需 key/网络）
```

GitHub 上也可在 Actions 页面手动 Run workflow，临时指定本轮抓取条数。

## 防故障设计

- 已入库数据永久留在仓库，TMDB 宕机/限流/删库都不影响消费端。
- 图片本地化，不依赖 `image.tmdb.org` 在线。
- 多入口分发：raw / jsDelivr CDN / GitHub Pages 任选，进一步抗单点。
- 提交幂等：无变更时不产生空提交。

## 目录结构

```
.
├── library/                 # Kodi/TMM 兼容媒体库 + 本地图片
│   ├── movies/<Title (Year) [tmdb-movie-ID]>/
│   └── tvshows/<Title (Year) [tmdb-tv-ID]>/
├── json/                    # 中立 JSON 元数据
│   ├── movies/<id>.json
│   └── tv/<id>.json
├── catalog/                 # 索引
│   ├── all.json
│   ├── movies.json
│   └── tv.json
├── scraper/                 # 抓取程序（纯标准库，零依赖）
│   ├── scrape.py            # 主程序
│   ├── tmdb_client.py       # HTTP/认证/限流/退避/图片
│   ├── nfo.py               # NFO 生成
│   ├── config.py            # 配置
│   ├── state.json           # 断点续传状态
│   ├── watchlist.json       # 手动优先片单
│   └── selftest.py          # 离线自测
├── .github/workflows/scrape.yml
└── manifest.json
```
