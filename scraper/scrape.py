#!/usr/bin/env python3
"""
TMDB 数据源刮削主程序 —— 类 Tiny Media Manager 行为，但产出通用标准格式。

每天由 GitHub Actions 触发一次：
  1) 从发现源(trending/popular/top_rated...)低成本拉取候选 ID，汇入待抓队列
  2) 轮转：每次只抓 DAILY_QUOTA 条详情（带语言回退），受 REQUEST_BUDGET 硬上限约束
  3) 每条详情 → 下载海报/背景/logo → 写通用 NFO + 中立 JSON
  4) 断点续传：进度写 state.json（processed + queue），失败单独标记，下次跳过或重试
  5) 重建索引 manifest.json 与 catalog/*.json

设计原则：不绑定任何播放器类型，任何人可扫 library/ 或直接读 json/。
"""
import json
import os
import sys
import time
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from tmdb_client import TMDBClient, TMDBError
import nfo

STATE_TEMPLATE = {
    "version": 1,
    "created_at": None,
    "updated_at": None,
    "queue": [],          # 待抓 [{type,id,source}]
    "processed": {},      # "movie:123": {"title":..,"ts":..,"used_fallback":..}
    "failed": {},         # "movie:123": {"reason":..,"ts":..,"retries":..}
    "discover_page": {},  # source:media_type -> next page
    "stats": {"movies": 0, "tv": 0, "runs": 0},
}


def now_iso():
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def atomic_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class Scraper:
    def __init__(self):
        self.client = TMDBClient()
        self.state = load_json(config.STATE_FILE, None)
        if not self.state or self.state.get("version") != 1:
            self.state = json.loads(json.dumps(STATE_TEMPLATE))
            self.state["created_at"] = now_iso()
        wl = load_json(config.WATCHLIST_FILE, []) or []
        if isinstance(wl, dict):
            wl = wl.get("items", []) or []
        self.watchlist = wl
        self.new_index = []  # 本次运行新抓条目，用于增量更新 catalog
        self.detailed = 0

    # ---------- 队列管理 ----------
    def key(self, media_type, tid):
        return "%s:%s" % (media_type, tid)

    def discover(self):
        """从发现源拉候选，去重后入队（低优先，排在 watchlist 之后）。"""
        added = 0
        seen = set(self.key(t, i) for t, i in self._queue_pairs())
        # 先把上轮失败、未达重试上限的条目重新入队（分页游标已前进，不能指望它们再出现在发现页）
        for k, f in list(self.state["failed"].items()):
            retries = int(f.get("retries", 0))
            mt, tid = f.get("type"), f.get("id")
            if mt in ("movie", "tv") and tid and retries < config.MAX_RETRIES:
                if k not in seen and k not in self.state["processed"]:
                    self.state["queue"].append({"type": mt, "id": int(tid), "source": "retry"})
                    seen.add(k)
                    added += 1
        # watchlist 优先
        for item in self.watchlist:
            mt, tid = item.get("type"), item.get("id")
            if mt in ("movie", "tv") and tid:
                k = self.key(mt, int(tid))
                if k not in seen:
                    self.state["queue"].append({"type": mt, "id": int(tid), "source": "watchlist"})
                    seen.add(k)
                    added += 1

        dp = self.state["discover_page"]
        for source in config.DISCOVER_SOURCES:
            for media_type in ("movie", "tv"):
                # trending 是 all，只跑一次 movie 通道即可（结果含 tv）
                if source.startswith("trending") and media_type == "tv":
                    continue
                if source in ("now_playing",) and media_type != "movie":
                    continue
                if source in ("on_the_air",) and media_type != "tv":
                    continue
                page_key = "%s:%s" % (source, media_type)
                start_page = int(dp.get(page_key, 1))
                for p in range(start_page, start_page + config.DISCOVER_PAGES):
                    ids, total = self.client.discover(source, media_type, p)
                    if not ids:
                        break
                    for t, tid in ids:
                        if t not in ("movie", "tv"):
                            continue
                        k = self.key(t, tid)
                        if k in seen:
                            continue
                        if k in self.state["processed"]:
                            continue
                        # 失败项：未达重试上限则放行回队列，下次运行重试；达上限才永久跳过
                        f = self.state["failed"].get(k)
                        if f and int(f.get("retries", 0)) >= config.MAX_RETRIES:
                            continue
                        self.state["queue"].append({"type": t, "id": tid, "source": source})
                        seen.add(k)
                        added += 1
                    dp[page_key] = p + 1
                    if p >= (total or 0):
                        break
        # 队列封顶，防止无限膨胀
        if len(self.state["queue"]) > config.QUEUE_CAP:
            self.state["queue"] = self.state["queue"][:config.QUEUE_CAP]
        return added

    def _queue_pairs(self):
        out = []
        for q in self.state["queue"]:
            try:
                out.append((q["type"], int(q["id"])))
            except Exception:
                continue
        return out

    def pop_next(self):
        """取下一个待抓条目；跳过已处理/超限失败项。"""
        while self.state["queue"]:
            q = self.state["queue"].pop(0)
            mt, tid = q.get("type"), q.get("id")
            k = self.key(mt, tid)
            if k in self.state["processed"]:
                continue
            f = self.state["failed"].get(k)
            if f and int(f.get("retries", 0)) >= config.MAX_RETRIES:
                continue
            return mt, int(tid), q.get("source", "")
        return None, None, None

    def budget_ok(self):
        return self.client.request_count < config.REQUEST_BUDGET

    # ---------- 抓取单条 ----------
    def scrape_one(self, media_type, tid, source):
        k = self.key(media_type, tid)
        append = ("credits,videos,keywords,release_dates,external_ids,images"
                  if media_type == "movie" else
                  "credits,videos,keywords,content_ratings,external_ids,images")
        try:
            d, used_fb = self.client.get_details(media_type, tid, append=append)
        except TMDBError as e:
            self._fail(k, media_type, tid, str(e))
            return False
        if not d or not d.get("id"):
            self._fail(k, media_type, tid, "空详情/404", soft=False)
            return False

        title = d.get("title") if media_type == "movie" else d.get("name")
        year = (d.get("release_date") or d.get("first_air_date") or "")[:4]
        folder = nfo.folder_for(title, year, media_type, tid)
        nfo.ensure(folder)

        poster = fanart = logo = None
        pp = d.get("poster_path")
        if pp:
            poster = os.path.join(folder, "poster" + os.path.splitext(pp)[1])
            self.client.download_image(pp, poster, config.POSTER_SIZE)
        bp = d.get("backdrop_path")
        if bp:
            fanart = os.path.join(folder, "fanart" + os.path.splitext(bp)[1])
            self.client.download_image(bp, fanart, config.BACKDROP_SIZE)
        # clearlogo
        images = d.get("images") or {}
        logos = images.get("logos") or []
        logo_path = None
        for lg in logos:
            if lg.get("file_path") and lg.get("language") in (None, "", "en", "zh", "zh-CN"):
                logo_path = lg["file_path"]
                break
        if logo_path:
            logo = os.path.join(folder, "logo" + os.path.splitext(logo_path)[1])
            self.client.download_image(logo_path, logo, config.LOGO_SIZE)

        # 写 NFO + JSON
        if media_type == "movie":
            nfo.write_movie_nfo(folder, d, poster, fanart, logo)
            self._write_json("movie", tid, d, poster, fanart, logo, source, used_fb, None)
        else:
            season_posters = {}
            for s in (d.get("seasons") or []):
                sn = s.get("season_number")
                sp = s.get("poster_path")
                if sn is not None and sp and 0 <= sn <= config.MAX_SEASONS:
                    dest = os.path.join(folder, "season-%02d-poster%s" % (sn, os.path.splitext(sp)[1]))
                    if self.client.download_image(sp, dest, config.POSTER_SIZE):
                        season_posters[sn] = dest
            nfo.write_tvshow_nfo(folder, d, poster, fanart, logo, season_posters, None)

            # 每集 NFO（TMM 标准：剧集目录 Season XX/）
            ep_count = 0
            for s in (d.get("seasons") or []):
                sn = s.get("season_number")
                if sn is None or sn < 1 or sn > config.MAX_SEASONS:
                    continue
                if not self.budget_ok():
                    break
                sd = self.client.get_json("/tv/%s/season/%s" % (tid, sn),
                                          {"language": config.LANGUAGE}, allow_fail=True)
                if not sd:
                    continue
                sfolder = os.path.join(folder, "Season %02d" % sn)
                nfo.ensure(sfolder)
                nfo.write_season_nfo(sfolder, sn, sd, season_posters)
                for ep in (sd.get("episodes") or []):
                    en = ep.get("episode_number")
                    if en is None:
                        continue
                    safe = nfo.clean_name(title)
                    epname = "%s S%02dE%02d" % (safe, sn, en)
                    epthumb = None
                    if config.FETCH_EPISODE_STILLS and ep.get("still_path"):
                        sp = ep["still_path"]
                        epthumb = os.path.join(sfolder, epname + "-thumb" + os.path.splitext(sp)[1])
                        self.client.download_image(sp, epthumb, config.BACKDROP_SIZE)
                    nfo.write_episode_nfo(os.path.join(sfolder, epname + ".nfo"), ep, epthumb)
                    ep_count += 1
            self._write_json("tv", tid, d, poster, fanart, logo, source, used_fb,
                             {"seasons": len(d.get("seasons") or []), "episodes": ep_count})

        self.state["processed"][k] = {
            "title": title, "year": year, "ts": now_iso(),
            "used_fallback": bool(used_fb), "source": source,
        }
        self.state["failed"].pop(k, None)
        self.new_index.append({
            "id": str(tid), "type": media_type, "title": title, "year": year,
            "rating": self._rating(d), "poster": self._relpath(poster),
        })
        self.detailed += 1
        return True

    def _write_json(self, mt, tid, d, poster, fanart, logo, source, used_fb, extra):
        """写中立 JSON（TMDB 原始语义 + 本地资源路径），不绑定任何播放器。"""
        out = {
            "schema": "tmdb-media-source/v1",
            "tmdb": d,
            "local": {
                "poster": self._relpath(poster),
                "fanart": self._relpath(fanart),
                "logo": self._relpath(logo),
            },
            "meta": {
                "fetched_at": now_iso(),
                "language": config.LANGUAGE,
                "used_fallback_language": bool(used_fb),
                "discovered_via": source,
            },
        }
        if extra:
            out["local"].update(extra)
        sub = "movies" if mt == "movie" else "tv"
        atomic_json(os.path.join(config.JSON_DIR, sub, "%s.json" % tid), out)

    def _relpath(self, p):
        if not p:
            return None
        return os.path.relpath(p, config.ROOT).replace("\\", "/")

    def _rating(self, d):
        try:
            return float(d.get("vote_average")) if d.get("vote_average") else None
        except (TypeError, ValueError):
            return None

    def _fail(self, k, mt, tid, reason, soft=True):
        f = self.state["failed"].setdefault(k, {"retries": 0})
        f.update({"reason": reason[:300], "ts": now_iso(), "type": mt, "id": tid})
        f["retries"] = int(f.get("retries", 0)) + 1
        self.state["processed"].pop(k, None)
        # soft 失败保留在 failed 计数，硬失败(404)直接封顶
        if not soft:
            f["retries"] = config.MAX_RETRIES

    # ---------- 索引与状态 ----------
    def rebuild_catalog(self):
        """扫描本地 json/ 全量重建索引，保证与磁盘一致（含往期运行）。"""
        all_items = []
        for sub, mt in (("movies", "movie"), ("tv", "tv")):
            d = os.path.join(config.JSON_DIR, sub)
            for fn in os.listdir(d) if os.path.isdir(d) else []:
                if not fn.endswith(".json"):
                    continue
                obj = load_json(os.path.join(d, fn), None)
                if not obj or not obj.get("tmdb"):
                    continue
                t = obj["tmdb"]
                all_items.append({
                    "id": fn[:-5], "type": mt,
                    "title": t.get("title") or t.get("name"),
                    "original_title": t.get("original_title") or t.get("original_name"),
                    "year": (t.get("release_date") or t.get("first_air_date") or "")[:4],
                    "rating": t.get("vote_average"),
                    "genres": [g.get("name") for g in (t.get("genres") or []) if g.get("name")],
                    "poster": obj.get("local", {}).get("poster"),
                    "fetched_at": obj.get("meta", {}).get("fetched_at"),
                })
        all_items.sort(key=lambda x: (x.get("fetched_at") or ""), reverse=True)
        movies = [i for i in all_items if i["type"] == "movie"]
        tv = [i for i in all_items if i["type"] == "tv"]
        atomic_json(os.path.join(config.CATALOG_DIR, "all.json"), {
            "count": len(all_items), "items": all_items})
        atomic_json(os.path.join(config.CATALOG_DIR, "movies.json"), {
            "count": len(movies), "items": movies})
        atomic_json(os.path.join(config.CATALOG_DIR, "tv.json"), {
            "count": len(tv), "items": tv})

        self.state["stats"]["movies"] = len(movies)
        self.state["stats"]["tv"] = len(tv)

        manifest = {
            "schema": "tmdb-media-source/v1",
            "generated_at": now_iso(),
            "description": "Self-hosted TMDB mirror. Library = Kodi/TMM-compatible NFO + local images; json/ = neutral metadata; catalog/ = indexes.",
            "source": "TheMovieDB",
            "count": {"total": len(all_items), "movies": len(movies), "tv": len(tv)},
            "layout": {
                "library": "library/{movies,tvshows}/<Title (Year) [tmdb-id]>/  (movie.nfo|tvshow.nfo + poster/fanart/logo)",
                "json": "json/{movies,tv}/<tmdb_id>.json",
                "catalog": "catalog/{all,movies,tv}.json",
            },
            "consumption": {
                "note": "Scan library/ with any NFO-capable player (Kodi/Jellyfin/Emby/Plex/TMM), or read json/ + catalog/ for custom clients.",
                "image_paths": "relative to repo root, e.g. library/movies/.../poster.jpg; prefix with raw.githubusercontent or jsDelivr CDN base at runtime.",
            },
        }
        atomic_json(os.path.join(config.ROOT, "manifest.json"), manifest)

    def save_state(self):
        self.state["updated_at"] = now_iso()
        atomic_json(config.STATE_FILE, self.state)

    # ---------- 主流程 ----------
    def run(self):
        print("[%s] 开始运行 | 凭据: %s | 队列: %d | 已处理: %d" % (
            now_iso(),
            "Bearer" if config.TMDB_BEARER_TOKEN else "api_key",
            len(self.state["queue"]), len(self.state["processed"])))

        discovered = self.discover()
        print("发现源新增候选: %d | 队列现: %d" % (discovered, len(self.state["queue"])))

        quota = config.DAILY_QUOTA
        ok = fail = 0
        while self.detailed < quota and self.budget_ok():
            mt, tid, src = self.pop_next()
            if not mt:
                print("队列已空，本轮结束。")
                break
            if self.scrape_one(mt, tid, src):
                ok += 1
            else:
                fail += 1
            # 每条后立即落盘，保证断点续传
            self.save_state()

        self.state["stats"]["runs"] = int(self.state["stats"].get("runs", 0)) + 1
        self.rebuild_catalog()
        self.save_state()
        print("完成: 新增 %d 条, 失败 %d 条, API 请求 %d 次 | 完成时间 %s" % (
            ok, fail, self.client.request_count, now_iso()))


def main():
    try:
        Scraper().run()
    except TMDBError as e:
        print("致命错误: %s" % e, file=sys.stderr)
        sys.exit(2)
    except Exception as e:
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
