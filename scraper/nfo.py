"""
生成 Kodi/TMM 兼容的 NFO（XML）与目录布局。

产物结构（通用标准，任意播放器/媒体服务器可扫描）：
  library/movies/<Title (Year)> [tmdb-ID]/
      movie.nfo, poster.jpg, fanart.jpg, logo.png
  library/tvshows/<Title (Year)> [tmdb-ID]/
      tvshow.nfo, poster.jpg, fanart.jpg, logo.png
      season.nfo, season-XX-poster.jpg
      Season 01/<Show> S01E01.nfo, <Show> S01E01-thumb.jpg ...
"""
import os
import re
from xml.sax.saxutils import escape, quoteattr

import config


_ILLEGAL = re.compile(r'[\\/:*?"<>|]')


def clean_name(s):
    """清洗成 Windows/Unix 通用安全文件名。"""
    s = _ILLEGAL.sub(" ", s or "")
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    return s or "untitled"


def folder_for(title, year, media_type, tmdb_id):
    base = "%s (%s) [tmdb-%s-%s]" % (
        clean_name(title), year or "0000", "movie" if media_type == "movie" else "tv", tmdb_id)
    if media_type == "movie":
        return os.path.join(config.LIBRARY_DIR, "movies", base)
    return os.path.join(config.LIBRARY_DIR, "tvshows", base)


def ensure(d):
    os.makedirs(d, exist_ok=True)


def _node(tag, value, attrs=None):
    if value is None or value == "":
        return ""
    a = ""
    if attrs:
        a = " " + " ".join("%s=%s" % (k, quoteattr(str(v))) for k, v in attrs.items())
    return "  <%s%s>%s</%s>\n" % (tag, a, escape(str(value)), tag)


def write_movie_nfo(folder, d, poster, fanart, logo):
    ensure(folder)
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<movie>\n']
    lines.append(_node("title", d.get("title")))
    lines.append(_node("originaltitle", d.get("original_title")))
    lines.append(_node("sorttitle", d.get("title")))
    lines.append(_node("year", _year(d.get("release_date"))))
    lines.append(_node("releasedate", d.get("release_date")))
    lines.append(_node("runtime", d.get("runtime")))
    lines.append(_node("mpaa", _certification(d)))
    lines.append(_node("rating", _rating(d)))
    lines.append(_node("votes", d.get("vote_count")))
    lines.append(_node("imdbid", d.get("imdb_id")))
    lines.append(_node("tmdbid", d.get("id")))
    lines.append(_node("plot", d.get("overview")))
    lines.append(_node("tagline", d.get("tagline")))
    for g in (d.get("genres") or []):
        lines.append(_node("genre", g.get("name")))
    for kw in (d.get("keywords") or {}).get("keywords", []) if isinstance(d.get("keywords"), dict) else []:
        lines.append(_node("tag", kw.get("name")))
    for c in (d.get("credits", {}).get("crew") or []):
        if c.get("job") == "Director":
            lines.append(_node("director", c.get("name")))
        if c.get("job") == "Writer":
            lines.append(_node("writer", c.get("name")))
    for a in (d.get("credits", {}).get("cast") or [])[:30]:
        lines.append("  <actor>\n")
        lines.append(_node("name", a.get("name")))
        lines.append(_node("role", a.get("character")))
        if a.get("profile_path"):
            lines.append("    <thumb>%s</thumb>\n" % escape(
                config.TMDB_IMAGE_BASE + "/h632" + a["profile_path"]))
        lines.append("  </actor>\n")
    if poster:
        lines.append(_node("thumb", os.path.basename(poster), {"aspect": "poster"}))
    if fanart:
        lines.append(_node("fanart", os.path.basename(fanart)))
    if logo:
        lines.append(_node("thumb", os.path.basename(logo), {"aspect": "clearlogo"}))
    lines.append("</movie>\n")
    _write(os.path.join(folder, "movie.nfo"), "".join(lines))


def write_tvshow_nfo(folder, d, poster, fanart, logo, season_posters, episode_files):
    ensure(folder)
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<tvshow>\n']
    lines.append(_node("title", d.get("name")))
    lines.append(_node("originaltitle", d.get("original_name")))
    lines.append(_node("sorttitle", d.get("name")))
    lines.append(_node("year", _year(d.get("first_air_date"))))
    lines.append(_node("releasedate", d.get("first_air_date")))
    lines.append(_node("status", d.get("status")))
    lines.append(_node("mpaa", _certification(d)))
    lines.append(_node("rating", _rating(d)))
    lines.append(_node("votes", d.get("vote_count")))
    lines.append(_node("imdbid", d.get("imdb_id")))
    lines.append(_node("tmdbid", d.get("id")))
    lines.append(_node("plot", d.get("overview")))
    for g in (d.get("genres") or []):
        lines.append(_node("genre", g.get("name")))
    for c in (d.get("created_by") or []):
        lines.append(_node("director", c.get("name")))
    for a in (d.get("credits", {}).get("cast") or [])[:30]:
        lines.append("  <actor>\n")
        lines.append(_node("name", a.get("name")))
        lines.append(_node("role", a.get("character")))
        lines.append("  </actor>\n")
    # episodeguide：Kodi 用它定位每集，同时内嵌 season 海报
    eg = []
    for s in (d.get("seasons") or []):
        num = s.get("season_number")
        if num is None or num < 0:
            continue
        sp = season_posters.get(num)
        attrs = {"num": num}
        if s.get("air_date"):
            attrs["aired"] = s["air_date"]
        eg.append("    <season%s>%s</season>\n" % (
            " " + " ".join("%s=%s" % (k, quoteattr(str(v))) for k, v in attrs.items()),
            escape(s.get("name") or "")))
    if eg:
        lines.append("  <episodeguide>\n" + "".join(eg) + "  </episodeguide>\n")
    if poster:
        lines.append(_node("thumb", os.path.basename(poster), {"aspect": "poster"}))
    if fanart:
        lines.append(_node("fanart", os.path.basename(fanart)))
    if logo:
        lines.append(_node("thumb", os.path.basename(logo), {"aspect": "clearlogo"}))
    lines.append("</tvshow>\n")
    _write(os.path.join(folder, "tvshow.nfo"), "".join(lines))


def write_season_nfo(folder, season_num, d, season_posters):
    ensure(folder)
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<season>\n']
    lines.append(_node("seasonnumber", season_num))
    lines.append(_node("title", d.get("name")))
    lines.append(_node("plot", d.get("overview")))
    lines.append(_node("releasedate", d.get("air_date")))
    lines.append(_node("rating", d.get("vote_average")))
    sp = season_posters.get(season_num)
    if sp:
        lines.append(_node("thumb", os.path.basename(sp)))
    lines.append("</season>\n")
    _write(os.path.join(folder, "season.nfo"), "".join(lines))


def write_episode_nfo(path, ep, thumb_path=None):
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<episode>\n']
    lines.append(_node("title", ep.get("name")))
    lines.append(_node("season", ep.get("season_number")))
    lines.append(_node("episode", ep.get("episode_number")))
    lines.append(_node("aired", ep.get("air_date")))
    lines.append(_node("runtime", ep.get("runtime")))
    lines.append(_node("rating", ep.get("vote_average")))
    lines.append(_node("votes", ep.get("vote_count")))
    lines.append(_node("plot", ep.get("overview")))
    lines.append(_node("tmdbid", ep.get("id")))
    for g in (ep.get("guest_stars") or [])[:10]:
        lines.append("  <actor>\n" + _node("name", g.get("name")) + _node("role", "Guest") + "  </actor>\n")
    if thumb_path:
        lines.append(_node("thumb", os.path.basename(thumb_path)))
    lines.append("</episode>\n")
    _write(path, "".join(lines))


def _year(date_str):
    return (date_str or "")[:4]


def _rating(d):
    v = d.get("vote_average")
    if v is None:
        return None
    try:
        return "%.1f" % float(v)
    except (TypeError, ValueError):
        return None


def _certification(d):
    for r in (d.get("release_dates", {}).get("results") or []):
        for rel in (r.get("release_dates") or []):
            if rel.get("certification"):
                return rel["certification"]
    for r in (d.get("content_ratings", {}).get("results") or []):
        if r.get("rating"):
            return r["rating"]
    return None


def _write(path, content):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
