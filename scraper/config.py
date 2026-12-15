"""
数据源仓库全局配置。

设计目标：不绑定任何播放器/前端类型，产出通用标准物：
  1) library/  —— Kodi/TMM 兼容媒体库（movie.nfo / tvshow.nfo + 本地图片），任意播放器可扫描
  2) json/     —— 中立 JSON（TMDB 原始语义，稳定 schema），供自研程序直接消费
  3) manifest.json / catalog/*.json —— 索引与清单

所有参数可用同名环境变量覆盖（便于 GitHub Actions secrets / 本地调试）。
"""
import os


def _env(name, default, cast=str):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


# ---------------- TMDB 认证 ----------------
# 优先 Bearer Token (v4 read access token)，否则用 api_key (v3)。
# 在 GitHub 仓库 Settings -> Secrets and variables -> Actions 里配置：
#   TMDB_API_KEY        (v3 key)  或
#   TMDB_BEARER_TOKEN   (v4 read access token, 推荐)
TMDB_API_KEY = _env("TMDB_API_KEY", "")
TMDB_BEARER_TOKEN = _env("TMDB_BEARER_TOKEN", "")

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"

# 元数据语言：先中文，回退英文（简介/类型/片名更友好，缺则自动 fallback）
LANGUAGE = _env("LANGUAGE", "zh-CN")
FALLBACK_LANGUAGE = _env("FALLBACK_LANGUAGE", "en-US")
INCLUDE_ADULT = _env("INCLUDE_ADULT", False, lambda v: v.lower() in ("1", "true", "yes"))

# ---------------- 限流 / 轮转 ----------------
# TMDB 免费额度约 50 req/s。这里主动限速，避免触发 429。
REQUEST_INTERVAL = _env("REQUEST_INTERVAL", 0.12, float)   # 每次 API 请求后的固定间隔(秒)
DAILY_QUOTA = _env("DAILY_QUOTA", 120, int)               # 单次运行最多抓取详情的条目数
REQUEST_BUDGET = _env("REQUEST_BUDGET", 450, int)         # 单次运行 API 请求预算(含发现/详情/季)，防超时
MAX_SEASONS = _env("MAX_SEASONS", 30, int)                # 单剧最多抓取的季数
QUEUE_CAP = _env("QUEUE_CAP", 3000, int)                  # 待抓队列上限
MAX_RETRIES = _env("MAX_RETRIES", 5, int)                 # 单请求最大重试次数
BACKOFF_BASE = _env("BACKOFF_BASE", 1.5, float)           # 429/5xx 指数退避基数(秒)
BACKOFF_CAP = _env("BACKOFF_CAP", 60.0, float)            # 退避上限(秒)

# 发现源：每天从哪些榜单拉取候选 ID（轮转池的来源）
# discover/popular/top_rated/trending 任选，逗号分隔
DISCOVER_SOURCES = [s.strip() for s in _env(
    "DISCOVER_SOURCES",
    "trending_day,popular,top_rated",
).split(",") if s.strip()]

# 每个发现源每天拉取的页数（每页 20 条）。控制候选池规模。
DISCOVER_PAGES = _env("DISCOVER_PAGES", 2, int)

# 已抓条目多少天后刷新一次元数据（评分/海报会变）。0=永不刷新。
REFRESH_DAYS = _env("REFRESH_DAYS", 30, int)

# 图片下载尺寸。poster 与 backdrop 分别指定。
POSTER_SIZE = _env("POSTER_SIZE", "w780")
BACKDROP_SIZE = _env("BACKDROP_SIZE", "w1280")
LOGO_SIZE = _env("LOGO_SIZE", "w500")

# 是否下载剧集每集剧照（请求量大，默认关；按需开启）
FETCH_EPISODE_STILLS = _env("FETCH_EPISODE_STILLS", False, lambda v: v.lower() in ("1", "true", "yes"))

# ---------------- 路径 ----------------
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIBRARY_DIR = os.path.join(ROOT, "library")
JSON_DIR = os.path.join(ROOT, "json")
CATALOG_DIR = os.path.join(ROOT, "catalog")
SCRAPER_DIR = os.path.join(ROOT, "scraper")
STATE_FILE = os.path.join(SCRAPER_DIR, "state.json")
WATCHLIST_FILE = os.path.join(SCRAPER_DIR, "watchlist.json")

os.makedirs(CATALOG_DIR, exist_ok=True)
