"""QQ音乐公开 API 模块（直连官方接口）

- 搜索：POST https://u.y.qq.com/cgi-bin/musics.fcg（加密端点，带 sign）
        module=music.search.SearchCgiService method=DoSearchForQQMusicMobile
- 歌曲详情（raw 重建）：musics.fcg module=music.pf_song_detail_svr
- 歌词：GET https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg（base64）
- 歌单：GET https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg

签名/加密逻辑复用 musicdl 的 QQMusicClientUtils（依赖 musicdl，项目必装）。
"""
import base64
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

try:
    from musicdl.modules.utils.qqutils import QQMusicClientUtils, Credential
except ImportError:  # 直接以脚本运行时的兜底
    import sys
    from pathlib import Path
    _venv_site = Path(__file__).resolve().parents[2] / '.venv' / 'lib' / 'python3.14' / 'site-packages'
    sys.path.insert(0, str(_venv_site))
    from musicdl.modules.utils.qqutils import QQMusicClientUtils, Credential

_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36'
_HEADERS = {'User-Agent': _UA, 'Referer': 'https://y.qq.com/', 'Origin': 'https://y.qq.com/'}

_ENC_SEARCH_ENDPOINT = 'https://u.y.qq.com/cgi-bin/musics.fcg'
_DETAIL_ENDPOINT = 'https://u.y.qq.com/cgi-bin/musicu.fcg'
_LYRIC_URL = 'https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg'
_PLAYLIST_URL = 'https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg'


# ==================== 标准化 ====================

def normalize_qq(raw: dict, target_platform: str = 'qq') -> Dict[str, Any]:
    """QQ native 歌曲 dict（item_song）→ 统一前端格式"""
    artists = ', '.join(s.get('name', '') for s in (raw.get('singer') or []) if isinstance(s, dict) and s.get('name'))
    album_obj = raw.get('album') or {}
    album_mid = album_obj.get('mid', '') or raw.get('albummid', '')
    duration_ms = int(float(raw.get('interval') or 0)) * 1000

    # 从 file 字段构建 qualityMap（size_flac / size_hires / size_320 / size_128）
    quality_map: Dict[str, Any] = {}
    file_info = raw.get('file') or {}
    if file_info.get('size_hires'):
        quality_map['hires'] = {'br': 2411, 'size': file_info['size_hires']}
    if file_info.get('size_flac'):
        quality_map['lossless'] = {'br': 1411, 'size': file_info['size_flac']}
    if file_info.get('size_320'):
        quality_map['exhigh'] = {'br': 320, 'size': file_info['size_320']}
    if file_info.get('size_128'):
        quality_map['standard'] = {'br': 128, 'size': file_info['size_128']}

    pay = raw.get('pay') or {}
    song_id = str(raw.get('mid') or raw.get('songmid') or '')
    return {
        'id': song_id,
        'name': raw.get('name') or raw.get('songname') or '',
        'artist': artists,
        'artists': artists,
        'album': album_obj.get('title', '') or raw.get('albumname', '') or '',
        'picUrl': f'https://y.gtimg.cn/music/photo_new/T002R800x800M000{album_mid}.jpg' if album_mid else '',
        'duration': duration_ms,
        'source': target_platform,
        'api_source': 'musicu.fcg',
        'fee': 1 if pay.get('pay_down') or pay.get('pay_track') else 0,
        'pay': bool(pay.get('pay_down') or pay.get('pay_track')),
        'qualityMap': quality_map,
    }


# ==================== 签名请求 ====================

def _signed_post(payload: dict, timeout: int = 10) -> dict:
    """musics.fcg 加密端点请求（自动加 sign）"""
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    resp = requests.post(
        _ENC_SEARCH_ENDPOINT, data=body, params={'sign': QQMusicClientUtils.sign(payload)},
        headers=_HEADERS, timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


# ==================== 搜索 ====================

def search(keyword: str, limit: int = 50, offset: int = 0) -> Tuple[List[dict], Dict[str, dict]]:
    """公开搜索，返回 (统一格式列表, {song_mid: native raw})"""
    page_size = min(limit, 50)
    page_num = offset // page_size + 1 if offset else 1
    params = {
        'searchid': QQMusicClientUtils.randomsearchid(),
        'query': keyword,
        'search_type': 0,          # 歌曲搜索
        'num_per_page': page_size,
        'page_num': page_num,
        'highlight': 1,
        'grp': 1,
    }
    payload = QQMusicClientUtils.buildrequestdata(
        params=params, module='music.search.SearchCgiService',
        method='DoSearchForQQMusicMobile', credential=Credential(),
    )
    data = _signed_post(payload).get('music.search.SearchCgiService.DoSearchForQQMusicMobile', {})
    raws = (((data.get('data') or {}).get('body') or {}).get('item_song')) or []

    songs, raw_by_id = [], {}
    for raw in raws:
        if not isinstance(raw, dict) or not (raw.get('mid') or raw.get('songmid')):
            continue
        try:
            song = normalize_qq(raw)
            songs.append(song)
            raw_by_id[song['id']] = raw
        except Exception as e:
            logger.debug(f'normalize_qq 跳过异常结果: {e}')
    return songs, raw_by_id


# ==================== 详情 / 歌词 ====================

def get_raw(song_mid: str) -> Optional[dict]:
    """获取 native 歌曲详情（raw 缓存 miss 时重建，返回 item_song 同构 dict）"""
    payload = {
        'songinfo': {
            'method': 'get_song_detail_yqq',
            'module': 'music.pf_song_detail_svr',
            'param': {'song_mid': str(song_mid)},
        }
    }
    try:
        resp = requests.post(_DETAIL_ENDPOINT, json=payload, headers=_HEADERS, timeout=10)
        resp.raise_for_status()
        return resp.json().get('songinfo', {}).get('data', {}).get('track_info') or None
    except Exception as e:
        logger.warning(f'qq get_raw({song_mid}) 失败: {e}')
        return None


def get_lyric(song_mid: str) -> str:
    """获取歌词（LRC，base64 解码），失败返回空串"""
    params = {
        'songmid': str(song_mid), 'g_tk': '5381', 'loginUin': '0', 'hostUin': '0',
        'format': 'json', 'inCharset': 'utf8', 'outCharset': 'utf-8', 'platform': 'yqq',
    }
    try:
        resp = requests.get(_LYRIC_URL, params=params,
                            headers={**_HEADERS, 'Referer': 'https://y.qq.com/portal/player.html'},
                            timeout=10)
        resp.raise_for_status()
        lyric_b64 = resp.json().get('lyric') or ''
        return base64.b64decode(lyric_b64).decode('utf-8') if lyric_b64 else ''
    except Exception as e:
        logger.debug(f'qq get_lyric({song_mid}) 失败: {e}')
        return ''


# ==================== 歌单 ====================

def parse_playlist(playlist_id: str, page: int = 1, size: int = 100) -> Optional[dict]:
    """解析 QQ 歌单（官方 fcg 接口）"""
    try:
        resp = requests.get(
            _PLAYLIST_URL,
            params={'disstid': str(playlist_id), 'type': '1', 'json': '1', 'utf8': '1',
                    'onlysong': '0', 'format': 'json'},
            headers={**_HEADERS, 'Referer': f'https://y.qq.com/n/ryqq/playlist/{playlist_id}'},
            timeout=15,
        )
        resp.raise_for_status()
        cdlist = resp.json().get('cdlist') or []
    except Exception as e:
        logger.warning(f'qq parse_playlist({playlist_id}) 请求失败: {e}')
        return None
    if not cdlist:
        return None

    pl = cdlist[0] or {}
    name = pl.get('dissname') or pl.get('title') or ''
    cover = pl.get('logo') or pl.get('cover') or ''
    raw_tracks = pl.get('songlist') or []
    start = (page - 1) * size

    tracks = []
    for raw in raw_tracks[start:start + size]:
        if not isinstance(raw, dict):
            continue
        try:
            track = normalize_qq(raw)
            if track.get('id') and track.get('name'):
                tracks.append(track)
        except Exception:
            continue

    return {
        'name': name,
        'creator': '',
        'cover': cover,
        'trackCount': len(raw_tracks),
        'tracks': tracks,
        'api_source': 'official_fcg',
    }
