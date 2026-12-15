#!/usr/bin/env python3
"""
离线自测：用假数据注入 TMDBClient，跑通全链路，不需要 API key / 网络。
用途：验证 NFO/JSON/索引/队列/断点续传逻辑，防止改代码后回归。
运行：python scraper/selftest.py
"""
import json
import os
import sys
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("TMDB_API_KEY", "selftest-fake-key")

import config

# 把产物重定向到临时目录，不污染真实数据
_TMP = tempfile.mkdtemp(prefix="tmdb-selftest-")
config.ROOT = _TMP
config.LIBRARY_DIR = os.path.join(_TMP, "library")
config.JSON_DIR = os.path.join(_TMP, "json")
config.CATALOG_DIR = os.path.join(_TMP, "catalog")
config.STATE_FILE = os.path.join(_TMP, "scraper", "state.json")
config.WATCHLIST_FILE = os.path.join(_TMP, "scraper", "watchlist.json")
config.DISCOVER_SOURCES = ["popular"]
config.DISCOVER_PAGES = 1
config.DAILY_QUOTA = 4
config.REQUEST_BUDGET = 100

import scrape as scrape_mod
from scrape import Scraper


def fake_movie(tid):
    return {
        "id": tid, "title": "测试电影 %s" % tid, "original_title": "Test Movie %s" % tid,
        "release_date": "2024-01-15", "runtime": 118, "overview": "一段测试简介。",
        "tagline": "Tagline", "vote_average": 8.3, "vote_count": 1234,
        "imdb_id": "tt%07d" % tid,
        "genres": [{"id": 18, "name": "剧情"}, {"id": 878, "name": "科幻"}],
        "poster_path": "/poster%s.jpg" % tid, "backdrop_path": "/backdrop%s.jpg" % tid,
        "credits": {"cast": [{"name": "演员A", "character": "角色A", "profile_path": None}],
                    "crew": [{"name": "导演B", "job": "Director"}]},
        "keywords": {"keywords": [{"name": "测试"}]},
        "images": {"logos": [{"file_path": "/logo%s.png" % tid, "language": "en"}]},
        "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "PG-13"}]}]},
    }


def fake_tv(tid):
    return {
        "id": tid, "name": "测试剧集 %s" % tid, "original_name": "Test Show %s" % tid,
        "first_air_date": "2023-05-20", "status": "Returning Series", "overview": "剧集简介。",
        "vote_average": 9.0, "vote_count": 500, "imdb_id": "tt%07d" % tid,
        "genres": [{"id": 18, "name": "剧情"}],
        "poster_path": "/tvposter%s.jpg" % tid, "backdrop_path": "/tvbackdrop%s.jpg" % tid,
        "created_by": [{"name": "创作者C"}],
        "credits": {"cast": [{"name": "演员D", "character": "角色D"}]},
        "images": {"logos": []},
        "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]},
        "seasons": [{"season_number": 1, "name": "第 1 季", "air_date": "2023-05-20",
                     "poster_path": "/season1%s.jpg" % tid}],
    }


def run():
    s = Scraper()

    # 注入假 client 行为
    def fake_get_details(mt, tid, append=""):
        return (fake_movie(tid) if mt == "movie" else fake_tv(tid)), False

    def fake_discover(source, media_type="movie", page=1):
        # 每次返回不同 ID，制造持续候选
        base = 100 if media_type == "movie" else 200
        return [(media_type, base + page * 10 + i) for i in range(6)], 3

    def fake_get_json(path, params=None, allow_fail=False):
        if "/season/" in path:
            tid, sn = path.split("/")[2], path.split("/")[4]
            return {"id": int("%s%s" % (tid, sn)), "name": "第 %s 季" % sn,
                    "season_number": int(sn), "air_date": "2023-05-20", "overview": "季简介",
                    "vote_average": 8.8,
                    "episodes": [{"id": 900 + int(sn), "name": "第1集", "season_number": int(sn),
                                  "episode_number": 1, "air_date": "2023-05-20", "runtime": 45,
                                  "overview": "集简介", "vote_average": 8.5, "vote_count": 100}]}
        return {}

    s.client.get_details = fake_get_details
    s.client.discover = fake_discover
    s.client.get_json = fake_get_json
    s.client.download_image = lambda *a, **k: True
    s.client.request_count = 0

    s.run()

    # 断言
    assert s.detailed == config.DAILY_QUOTA, "抓取数量不符: %s" % s.detailed
    assert len(s.state["queue"]) > 0, "队列应仍有剩余候选(轮转保留)"
    assert len(s.state["processed"]) == config.DAILY_QUOTA, "processed 数量不符"

    # 检查产物
    man = json.load(open(os.path.join(_TMP, "manifest.json"), encoding="utf-8"))
    assert man["count"]["total"] == config.DAILY_QUOTA, "manifest 统计不符: %s" % man["count"]
    cat = json.load(open(os.path.join(_TMP, "catalog", "all.json"), encoding="utf-8"))
    assert cat["count"] == config.DAILY_QUOTA, "catalog 统计不符"

    # NFO 存在且含 tmdbid
    movies_root = os.path.join(config.LIBRARY_DIR, "movies")
    nfos = []
    for root, _, files in os.walk(config.LIBRARY_DIR):
        for f in files:
            if f.endswith(".nfo"):
                nfos.append(os.path.join(root, f))
    assert len(nfos) >= config.DAILY_QUOTA, "NFO 数量不足: %d" % len(nfos)
    sample = open(nfos[0], encoding="utf-8").read()
    assert "<tmdbid>" in sample and "<title>" in sample, "NFO 缺关键字段"

    # JSON 中立结构
    jf = os.path.join(config.JSON_DIR, "movies", os.listdir(os.path.join(config.JSON_DIR, "movies"))[0])
    jobj = json.load(open(jf, encoding="utf-8"))
    assert jobj["schema"] == "tmdb-media-source/v1" and "tmdb" in jobj and "local" in jobj

    # 断点续传：再跑一次应继续抓新的，不重复已处理
    before = len(s.state["processed"])
    s2 = Scraper()
    s2.state = json.loads(json.dumps(s.state))
    s2.client.get_details = fake_get_details
    s2.client.discover = fake_discover
    s2.client.get_json = fake_get_json
    s2.client.download_image = lambda *a, **k: True
    s2.client.request_count = 0
    s2.watchlist = []
    s2.run()
    after = len(s2.state["processed"])
    assert after > before, "断点续传未推进: %s -> %s" % (before, after)
    # 无重复 key
    assert len(s2.state["processed"]) == len(set(s2.state["processed"]))

    print("SELFTEST PASS | 抓 %d 条 | NFO %d 个 | 二次运行 %d->%d | 产物 %s" % (
        s.detailed, len(nfos), before, after, _TMP))
    shutil.rmtree(_TMP, ignore_errors=True)


if __name__ == "__main__":
    run()
