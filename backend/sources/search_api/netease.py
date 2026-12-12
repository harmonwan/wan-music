"""网易云音乐公开 API 模块（直连官方接口，无第三方依赖链）

- 搜索：POST https://music.163.com/api/cloudsearch/pc
- 歌曲详情（raw 重建）：POST https://interface3.music.163.com/api/v3/song/detail
- 歌词：POST https://interface3.music.163.com/api/song/lyric
- 歌单：POST https://music.163.com/api/v6/playlist/detail + v3/song/detail 批量补全

搜索结果保留原始 dict（native 格式），供 musicdl adapter 取 URL 和
网易自用版 cookie 取 URL 复用（缓存放在 song_info_cache，payload['_raw']）。
"""
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

import requests

from ..cookies import load_netease_cookies, cookie_header
from ..quality_config import match_quality

logger = logging.getLogger(__name__)

_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36'
_HEADERS = {'User-Agent': _UA, 'Referer': 'https://music.163.com'}
# 用户 cookie 提权（VIP 可见 hires/私密歌单等），启动时加载一次
_cookie = load_netease_cookies()
_HEADERS_WITH_COOKIE = {**_HEADERS, **cookie_header(_cookie)}

_SEARCH_URL = 'https://music.163.com/api/cloudsearch/pc'
_DETAIL_URL = 'https://interface3.music.163.com/api/v3/song/detail'
_LYRIC_URL = 'https://interface3.music.163.com/api/song/lyric'
_PLAYLIST_URL = 'https://music.163.com/api/v6/playlist/detail'


# ==================== 标准化 ====================

def normalize_netease(raw: dict) -> Dict[str, Any]:
    """网易云 native 歌曲 dict → 统一前端格式

    native 字段（cloudsearch / v3 detail 同构）：
      id / name / ar[{name}] / al{name, picUrl} / dt(ms) / fee
      h(320k) / m(128k) / l(低) / hr(hires) / sq(lossless)
    """
    artists = ', '.join(a.get('name', '') for a in (raw.get('ar') or []) if isinstance(a, dict) and a.get('name'))
    album_obj = raw.get('al') or {}
    duration_ms = int(raw.get('dt') or 0)

    # 从音质提示字段构建 qualityMap（hr/sq/h/m/l 可能是 dict 或 list，统一取 size）
    def _size(field: str) -> int:
        v = raw.get(field)
        if isinstance(v, dict):
            return int(v.get('size') or 0)
        if isinstance(v, list) and v and isinstance(v[0], dict):
            return int(v[0].get('size') or 0)
        return 0

    quality_map: Dict[str, Any] = {}
    if raw.get('sq'):
        quality_map['lossless'] = {'br': 1411, 'size': _size('sq')}
    if raw.get('hr'):
        quality_map['hires'] = {'br': 2411, 'size': _size('hr')}
    if raw.get('h'):
        quality_map['exhigh'] = {'br': 320, 'size': _size('h')}
    if raw.get('m') or raw.get('l'):
        quality_map['standard'] = {'br': 128, 'size': _size('m') or _size('l')}

    fee = int(raw.get('fee') or 0)
    best = match_quality(quality_map, 'lossless')
    entry = quality_map.get(best) or {}
    return {
        'id': str(raw.get('id', '')),
        'name': raw.get('name', '') or '',
        'artist': artists,
        'artists': artists,
        'album': album_obj.get('name', '') or '',
        'picUrl': album_obj.get('picUrl', '') or '',
        'duration': duration_ms,
        'source': 'netease',
        'api_source': 'cloudsearch/pc',
        'fee': fee,
        'pay': fee in (1, 4, 8),
        'qualityMap': quality_map,
        'matchQuality': {
            'quality': best,
            'br': entry.get('br', 0),
            'size': entry.get('size', 0),
        } if best else {},
    }


# ==================== 搜索 ====================

def search(keyword: str, limit: int = 50, offset: int = 0) -> Tuple[List[dict], Dict[str, dict]]:
    """公开搜索，返回 (统一格式列表, {song_id: native raw})"""
    resp = requests.post(
        _SEARCH_URL,
        data={'s': keyword, 'type': 1, 'limit': limit, 'offset': offset},
        headers=_HEADERS_WITH_COOKIE, timeout=10,
    )
    resp.raise_for_status()
    result = resp.json().get('result') or {}
    raws = result.get('songs') or []

    songs, raw_by_id = [], {}
    for raw in raws:
        if not isinstance(raw, dict) or not raw.get('id'):
            continue
        try:
            song = normalize_netease(raw)
            songs.append(song)
            raw_by_id[song['id']] = raw
        except Exception as e:
            logger.debug(f'normalize_netease 跳过异常结果: {e}')
    return songs, raw_by_id


# ==================== 详情 / 歌词 ====================

def get_raw(song_id) -> Optional[dict]:
    """获取 native 歌曲详情（raw 缓存 miss 时重建，返回 cloudsearch 同构 dict）"""
    try:
        resp = requests.post(_DETAIL_URL, data={'c': json.dumps([{'id': int(song_id), 'v': 0}])},
                             headers=_HEADERS_WITH_COOKIE, timeout=10)
        resp.raise_for_status()
        songs = resp.json().get('songs') or []
        return songs[0] if songs else None
    except Exception as e:
        logger.warning(f'netease get_raw({song_id}) 失败: {e}')
        return None


def get_lyric(song_id) -> str:
    """获取歌词（LRC），失败返回空串"""
    data = {'id': song_id, 'cp': 'false', 'tv': '0', 'lv': '0',
            'rv': '0', 'kv': '0', 'yv': '0', 'ytv': '0', 'yrv': '0'}
    try:
        resp = requests.post(_LYRIC_URL, data=data, headers=_HEADERS_WITH_COOKIE, timeout=10)
        resp.raise_for_status()
        return (resp.json().get('lrc') or {}).get('lyric', '') or ''
    except Exception as e:
        logger.debug(f'netease get_lyric({song_id}) 失败: {e}')
        return ''


# ==================== 歌单 ====================

def _normalize_track_list(raw_tracks: list) -> list:
    tracks = []
    for raw in raw_tracks or []:
        if not isinstance(raw, dict):
            continue
        try:
            track = normalize_netease(raw)
            if track.get('id') and track.get('name'):
                tracks.append(track)
        except Exception:
            continue
    return tracks


def _fetch_tracks_by_ids(track_ids: list, size: int) -> list:
    """v3/song/detail 分批补全歌曲（每批 200 首）"""
    tracks = []
    ids = [t.get('id') for t in track_ids if isinstance(t, dict) and t.get('id')][:size]
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        try:
            c = json.dumps([{'id': sid, 'v': 0} for sid in chunk])
            resp = requests.post(_DETAIL_URL, data={'c': c}, headers=_HEADERS_WITH_COOKIE, timeout=15)
            resp.raise_for_status()
            tracks.extend(_normalize_track_list(resp.json().get('songs') or []))
        except Exception as e:
            logger.warning(f'netease 批量详情失败（{len(chunk)} 首）: {e}')
    return tracks


def parse_playlist(playlist_id: str, page: int = 1, size: int = 100) -> Optional[dict]:
    """解析网易云歌单（官方 API）

    大歌单 detail 只内嵌前 N 首，需要 trackIds + v3/song/detail 补全。
    """
    try:
        resp = requests.post(_PLAYLIST_URL,
                             data={'id': playlist_id, 'n': 1000, 's': 8},
                             headers=_HEADERS_WITH_COOKIE, timeout=15)
        resp.raise_for_status()
        pl = resp.json().get('playlist') or {}
    except Exception as e:
        logger.warning(f'netease parse_playlist({playlist_id}) 请求失败: {e}')
        return None
    if not pl:
        return None

    name = pl.get('name') or ''
    cover = pl.get('coverImgUrl') or ''
    track_count = int(pl.get('trackCount') or 0)
    creator = ((pl.get('creator') or {}).get('nickname') or '')
    start = (page - 1) * size

    # trackIds 超出内嵌 tracks 时走批量补全
    track_ids = pl.get('trackIds') or []
    if track_count > len(pl.get('tracks') or []) and track_ids:
        tracks = _fetch_tracks_by_ids(track_ids[start:start + size], size)
    else:
        tracks = _normalize_track_list((pl.get('tracks') or [])[start:start + size])

    return {
        'name': name,
        'creator': creator,
        'cover': cover,
        'trackCount': track_count or len(tracks),
        'tracks': tracks,
        'api_source': 'official_api',
    }
