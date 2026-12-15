"""
TMDB HTTP 客户端：纯标准库实现，无第三方依赖。

负责：认证(v3 api_key / v4 Bearer)、限速、429/5xx 指数退避重试、图片下载。
不做任何业务语义处理——那在 scrape.py 里。
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import config


class TMDBError(Exception):
    pass


class TMDBClient:
    def __init__(self):
        if not config.TMDB_API_KEY and not config.TMDB_BEARER_TOKEN:
            raise TMDBError(
                "未配置 TMDB 凭据。请设置环境变量 TMDB_BEARER_TOKEN (推荐, v4) "
                "或 TMDB_API_KEY (v3)。"
            )
        self._opener = urllib.request.build_opener()
        self._opener.addheaders = [("User-Agent", "tmdb-media-source/1.0 (+self-hosted)")]
        self.request_count = 0  # 本次运行累计请求数，用于请求预算控制

    # ---------- 认证 ----------
    def _auth_params(self, params):
        p = dict(params or {})
        if config.TMDB_BEARER_TOKEN:
            # v4 Bearer：认证走 header，params 不塞 api_key
            return p, {"Authorization": "Bearer " + config.TMDB_BEARER_TOKEN}
        p["api_key"] = config.TMDB_API_KEY
        return p, {}

    # ---------- 通用 GET JSON ----------
    def get_json(self, path, params=None, allow_fail=False):
        """返回解析后的 JSON；重试耗尽后 allow_fail=True 返回 None，否则抛异常。"""
        url = config.TMDB_API_BASE + path
        params, extra_headers = self._auth_params(params)
        if params:
            url += "?" + urllib.parse.urlencode(params)

        last_err = None
        for attempt in range(1, config.MAX_RETRIES + 1):
            req = urllib.request.Request(url)
            for k, v in extra_headers.items():
                req.add_header(k, v)
            try:
                with self._opener.open(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                self.request_count += 1
                time.sleep(config.REQUEST_INTERVAL)
                try:
                    return json.loads(raw)
                except json.JSONDecodeError as e:
                    raise TMDBError("TMDB 返回非 JSON: %s ... %s" % (raw[:120], e))
            except urllib.error.HTTPError as e:
                self.request_count += 1
                last_err = e
                if e.code == 429:
                    retry_after = e.headers.get("Retry-After")
                    try:
                        wait = float(retry_after) if retry_after else min(
                            config.BACKOFF_CAP, config.BACKOFF_BASE * (2 ** (attempt - 1))
                        )
                    except (TypeError, ValueError):
                        wait = min(config.BACKOFF_CAP, config.BACKOFF_BASE * (2 ** (attempt - 1)))
                    wait = min(wait, config.BACKOFF_CAP) + 0.5
                elif 500 <= e.code < 600:
                    wait = min(config.BACKOFF_CAP, config.BACKOFF_BASE * (2 ** (attempt - 1))) + 0.3
                elif e.code == 404:
                    if allow_fail:
                        return None
                    raise TMDBError("TMDB 404: %s" % url)
                else:
                    if allow_fail:
                        return None
                    raise TMDBError("TMDB HTTP %s: %s" % (e.code, url))
                if attempt < config.MAX_RETRIES:
                    time.sleep(wait)
                    continue
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                self.request_count += 1
                last_err = e
                if attempt < config.MAX_RETRIES:
                    time.sleep(min(config.BACKOFF_CAP, config.BACKOFF_BASE * (2 ** (attempt - 1))))
                    continue

        if allow_fail:
            return None
        raise TMDBError("请求 TMDB 失败(重试 %d 次): %s | %s" % (
            config.MAX_RETRIES, url, last_err))

    # ---------- 带语言回退的详情 ----------
    def get_details(self, media_type, tmdb_id, append=""):
        """先按主语言取，缺失字段用回退语言补齐。返回 (data, used_fallback)。"""
        path = "/%s/%s" % (media_type, tmdb_id)
        params = {"language": config.LANGUAGE}
        if append:
            params["append_to_response"] = append
        data = self.get_json(path, params, allow_fail=True) or {}

        fallback_fields = ("title", "name", "original_title", "original_name", "overview", "tagline")
        need_fallback = any(not data.get(f) for f in fallback_fields) or not data.get("genres")
        used_fb = False
        if need_fallback and config.FALLBACK_LANGUAGE != config.LANGUAGE:
            fb = self.get_json(path, {
                "language": config.FALLBACK_LANGUAGE,
                "append_to_response": append,
            }, allow_fail=True)
            if fb:
                used_fb = True
                for f in ("title", "name", "overview", "tagline", "genres"):
                    if not data.get(f) and fb.get(f):
                        data[f] = fb[f]
                # genres 用回退语言的名字补齐（中文缺失时）
                if data.get("genres") and all(not g.get("name") for g in data["genres"]):
                    if fb.get("genres"):
                        data["genres"] = fb["genres"]
        return data, used_fb

    # ---------- 发现（候选池） ----------
    def discover(self, source, media_type="movie", page=1):
        """返回 (id_list, total_pages)。source 见 config.DISCOVER_SOURCES。"""
        path = None
        params = {"language": config.LANGUAGE, "page": page}
        if source == "popular":
            path = "/%s/popular" % media_type
        elif source == "top_rated":
            path = "/%s/top_rated" % media_type
        elif source == "now_playing" and media_type == "movie":
            path = "/movie/now_playing"
        elif source == "on_the_air" and media_type == "tv":
            path = "/tv/on_the_air"
        elif source.startswith("trending"):
            window = source.split("_", 1)[1] if "_" in source else "day"
            path = "/trending/all/%s" % window
            params = {"page": page}
        elif source.startswith("genre:"):
            gid = source.split(":", 1)[1]
            path = "/discover/%s" % media_type
            params["with_genres"] = gid
        else:
            return [], 0

        data = self.get_json(path, params, allow_fail=True) or {}
        results = data.get("results") or []
        ids = []
        for it in results:
            t = it.get("media_type") or media_type
            if t == "person":
                continue
            mid = it.get("id")
            if mid:
                ids.append((t, int(mid)))
        return ids, int(data.get("total_pages") or 0)

    # ---------- 图片下载 ----------
    def download_image(self, img_path, dest_abs, size=None):
        """下载 TMDB 图片到本地绝对路径，成功返回 True。"""
        if not img_path:
            return False
        size = size or config.POSTER_SIZE
        url = "%s/%s%s" % (config.TMDB_IMAGE_BASE, size, img_path)
        tmp = dest_abs + ".part"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "tmdb-media-source/1.0"})
            with self._opener.open(req, timeout=40) as resp:
                content_type = resp.headers.get("Content-Type", "")
                if "image" not in content_type.lower():
                    return False
                data = resp.read()
            if not data:
                return False
            with open(tmp, "wb") as f:
                f.write(data)
            os_replace(tmp, dest_abs)
            return True
        except Exception:
            try:
                import os
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return False


def os_replace(src, dst):
    import os
    os.replace(src, dst)
