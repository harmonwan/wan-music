"""adapter —— 合并 cookies / netease_official / musicdl_source.adapter / music_client"""

import copy
import contextlib
import enum
import importlib
import json
import logging
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from musicdl import musicdl
from musicdl.modules.utils.neteaseutils import EapiCryptoUtils

from utils import QUALITY_PRIORITY, match_quality, load_netease_cookies, cookie_header
from platforms import netease_api, qq_api

logger = logging.getLogger(__name__)


# ===== NETEASE OFFICIAL (COOKIE URL) =====
"""网易云 cookie 官方取 URL 线（竞速线程 B）

使用用户 cookie（MUSIC_U）直连官方 EAPI 接口：
  POST https://interface3.music.163.com/eapi/song/enhance/player/url/v1

- VIP 账号可拿 hires/lossless；接口返回的 `level` 为实际音质
- 按 hires → lossless → exhigh → standard 降级
- 歌词复用 netease_api.get_lyric（公开接口）
"""

_PLAYER_URL_API = 'https://interface3.music.163.com/eapi/song/enhance/player/url/v1'

# 降级链（从高到低）
_QUALITY_CHAIN = ('hires', 'lossless', 'exhigh', 'standard')

_cookies = load_netease_cookies()

# cookie 有效性状态：None=未检测 / True=有效 / False=无效
_cookie_status: Optional[bool] = None

_ACCOUNT_API = 'https://music.163.com/api/nuser/account/get'


def check_cookie(force: bool = False) -> bool:
    """检测 cookie 是否有效（调官方账号接口），结果进程内缓存"""
    global _cookie_status
    if _cookie_status is not None and not force:
        return _cookie_status
    if not _cookies.get('MUSIC_U'):
        _cookie_status = False
        logger.warning('[netease_official] cookie 检测: 无 MUSIC_U，官方线不可用')
        return False
    try:
        # 必须携带 os/appver/deviceId 设备 cookie：网易账号接口在缺少这些字段时
        # 会返回 code=200 但 profile=None，导致有效 cookie 被误判为失效，
        # 进而跳过官方 EAPI 无损线、退化为第三方源 320k mp3。
        account_cookies = {'os': 'pc', 'appver': '', 'osver': '', 'deviceId': 'pyncm!'}
        account_cookies.update(copy.deepcopy(_cookies))
        resp = requests.post(
            _ACCOUNT_API, cookies=account_cookies,
            headers={'User-Agent': netease_api._HEADERS['User-Agent'],
                     'Referer': 'https://music.163.com'},
            timeout=5,
        )
        data = resp.json()
        valid = data.get('code') == 200 and bool(data.get('profile'))
    except Exception as e:
        logger.warning(f'[netease_official] cookie 检测异常: {e}')
        valid = False
    _cookie_status = valid
    logger.info(f'[netease_official] cookie 检测: {"有效" if valid else "无效/过期"}')
    return valid


def is_cookie_valid() -> bool:
    """返回已缓存的检测结果（不发起网络请求；未检测时返回 False）"""
    return _cookie_status is True


def cookie_status_label() -> str:
    if _cookie_status is None:
        return 'unchecked'
    return 'valid' if _cookie_status else 'invalid'


def _rank(quality: str) -> int:
    try:
        return QUALITY_PRIORITY.index(quality)
    except ValueError:
        return len(QUALITY_PRIORITY)


def _request_player_url(song_id: str, level: str) -> Optional[dict]:
    """EAPI 加密请求 player/url/v1，返回 data[0] 或 None"""
    params = {
        'ids': [int(song_id) if str(song_id).isdigit() else song_id],
        'level': level,
        'encodeType': 'flac',
        'header': json.dumps({'os': 'pc', 'appver': '', 'osver': '',
                              'deviceId': 'pyncm!', 'requestId': '21000000'}),
    }
    enc = EapiCryptoUtils.encryptparams(url=_PLAYER_URL_API, payload=params)
    cookies_dict = {'os': 'pc', 'appver': '', 'osver': '', 'deviceId': 'pyncm!'}
    cookies_dict.update(copy.deepcopy(_cookies))
    resp = requests.post(
        _PLAYER_URL_API, data={'params': enc}, cookies=cookies_dict,
        headers={'User-Agent': netease_api._HEADERS['User-Agent'],
                 'Referer': 'https://music.163.com'},
        timeout=10,
    )
    resp.raise_for_status()
    data = (resp.json().get('data') or [{}])[0]
    url = data.get('url') or ''
    if not url.startswith('http'):
        return None
    return data


def _quality_chain(requested: str) -> tuple:
    """从请求档开始构建降级链"""
    if requested in _QUALITY_CHAIN:
        return _QUALITY_CHAIN[_QUALITY_CHAIN.index(requested):]
    return _QUALITY_CHAIN


def netease_official_get_song(song_id: str, quality: str = 'lossless',
                              raw: Optional[dict] = None, with_lyric: bool = True) -> Optional[Dict[str, Any]]:
    """cookie 官方接口取播放/下载 URL

    返回 /song 统一格式（source=netease, api_source=cookie_official_eapi）；
    全部档位失败返回 None
    """
    quality = quality if quality in _QUALITY_CHAIN else 'lossless'
    song_id = str(song_id)

    # 元信息：raw（native cloudsearch 同构）> 详情接口重建
    if not isinstance(raw, dict) or not raw.get('name'):
        raw = netease_api.get_raw(song_id)
    if not raw:
        return None

    # 按降级链逐档请求官方接口
    actual: Optional[dict] = None
    tried_levels = []
    for level in _quality_chain(quality):
        try:
            data = _request_player_url(song_id, level)
        except Exception as e:
            logger.warning(f'[netease_official] player_url({song_id}, {level}) 异常: {e}')
            data = None
        tried_levels.append(level)
        if data:
            actual = data
            break
    if not actual:
        logger.info(f'[netease_official] {song_id} 全档位无 URL（tried={tried_levels}）')
        return None

    url = actual['url']
    ext = (actual.get('type') or 'mp3').lower()
    actual_level = actual.get('level') or quality
    file_size = int(actual.get('size') or 0)
    url_ext = Path(urlparse(url).path).suffix.lstrip('.').lower()
    if url_ext in ('mp3', 'm4a', 'flac', 'ogg', 'ape', 'wav') and url_ext != ext:
        ext = url_ext  # URL 后缀优先（接口 type 偶尔不准）

    lyric = netease_api.get_lyric(song_id) if with_lyric else ''

    quality_map = {
        actual_level: {'br': 1411 if ext in ('flac', 'ape', 'wav', 'm4a') else 320, 'size': file_size},
    }
    requested_rank = _rank(quality)
    actual_rank = _rank(actual_level)

    return {
        'id': song_id,
        'name': raw.get('name', '') or '',
        'artist': ', '.join(a.get('name', '') for a in (raw.get('ar') or []) if isinstance(a, dict)),
        'artists': ', '.join(a.get('name', '') for a in (raw.get('ar') or []) if isinstance(a, dict)),
        'album': (raw.get('al') or {}).get('name', '') or '',
        'picUrl': (raw.get('al') or {}).get('picUrl', '') or '',
        'duration': int(raw.get('dt') or 0),
        'url': url,
        'level': actual_level,
        'requested_level': quality,
        'level_fallback': actual_rank < requested_rank,
        'fileType': ext,
        'source': 'netease',
        'api_source': 'cookie_official_eapi',
        'available': True,
        'lyric': lyric,
        'size': file_size,
        'qualityMap': quality_map,
        '_tried_levels': tried_levels,
    }


# ===== MUSICDL URL ADAPTER =====
"""musicdl 取 URL 引擎

职责：网易云 / QQ 平台按用户请求的音质解析播放/下载 URL。
- 搜索不走 musicdl（搜索在 search_api 公开 API 模块）
- 网易：竞速 = musicdl 第三方源（音质截断） vs cookie 官方 EAPI（hires→…降级）
- QQ：不竞速，只走 musicdl（第三方源 → 官方 vkey 串行）
- native raw dict 由上层传入（search 阶段缓存，miss 时调官方详情接口重建）
"""

# 截断/恢复操作的全局锁 —— musicdl 音质列表是进程内全局共享的，
# 多线程同时截断会互相污染
_TRUNCATION_LOCK = threading.Lock()

# 平台名 → musicdl 内部 client class 名
PLATFORM_MAP = {
    'netease': 'NeteaseMusicClient',
    'qq': 'QQMusicClient',
}

# musicdl 音质截断配置
_QUALITY_LIST_CONF = {
    'qq': ('musicdl.modules.utils.qqutils', 'SongFileType', 'SORTED_QUALITIES',
           {'lossless': 3, 'exhigh': 8, 'standard': 9}),
    'netease': ('musicdl.modules.utils.neteaseutils', None, 'MUSIC_QUALITIES',
                {'hires': 3, 'lossless': 4, 'exhigh': 6, 'standard': 7}),
}

# 单例 client 缓存
_clients: dict[str, musicdl.MusicClient] = {}


def _get_client(source: str) -> Optional[musicdl.MusicClient]:
    """获取或创建对应平台的 MusicClient 实例（仅用于取 URL 解析）"""
    client_name = PLATFORM_MAP.get(source)
    if not client_name:
        return None
    if client_name not in _clients:
        _clients[client_name] = musicdl.MusicClient(
            music_sources=[client_name],
            init_music_clients_cfg={client_name: {'search_size_per_source': 5}},
        )
    return _clients[client_name]


def _cleanup_output(client: musicdl.MusicClient):
    """删除 musicdl 自动创建的 work_dirs"""
    for _src, work_dir in getattr(client, 'work_dirs', {}).items():
        if work_dir and Path(work_dir).is_dir():
            shutil.rmtree(work_dir, ignore_errors=True)


def _normalize_download_url(url) -> str:
    """将 musicdl 的各种 download_url 格式归一化为字符串"""
    if not url:
        return ''
    if isinstance(url, str):
        return url
    if isinstance(url, list):
        for item in url:
            if isinstance(item, dict):
                u = item.get('url') or item.get('dlurl') or ''
                if u:
                    return u
        return ''
    if isinstance(url, dict):
        return url.get('url') or url.get('dlurl') or ''
    return str(url)


def _is_valid_info(song_info) -> bool:
    """musicdl SongInfo 是否带有可用的下载 URL"""
    u = getattr(song_info, 'download_url', None)
    return bool(u and str(u).startswith('http'))


# ==================== 截断控制 ====================

def _apply_truncation(source: str, quality: str):
    """按请求音质截断 musicdl 全局音质列表"""
    conf = _QUALITY_LIST_CONF.get(source)
    raw_idx = conf[3].get(quality) if conf else None

    try:
        mod = importlib.import_module(conf[0])
        container = getattr(mod, conf[1]) if conf[1] else mod
    except Exception:
        logger.warning(f'音质截断: 无法加载 {conf[0]}.{conf[1] or ""}，不截断')
        return conf, None, None, None, False

    ql = getattr(container, conf[2], None)
    if ql is None:
        logger.warning(f'音质截断: {conf[0]}.{conf[2]} 不存在')
        return conf, container, None, None, False

    ql_len = len(ql.value) if isinstance(ql, enum.Enum) else len(ql)

    if raw_idx is None or conf is None:
        logger.debug(f'音质截断: {source}/{quality} 无需截断')
        return conf, container, ql, None, False

    truncate_idx = min(raw_idx, ql_len - 1) if ql_len > 0 else 0
    logger.debug(f'音质截断: {source}/{quality} 截断索引={truncate_idx} (硬编码={raw_idx}, 列表长={ql_len})')

    if truncate_idx <= 0 or truncate_idx >= ql_len:
        logger.debug(f'音质截断: {source}/{quality} 索引无意义，跳过')
        return conf, container, ql, None, False

    if isinstance(ql, enum.Enum):
        snapshot = list(ql.value)
        ql.value[:] = ql.value[truncate_idx:]
        return conf, container, ql, snapshot, False
    if isinstance(ql, tuple):
        snapshot = ql
        setattr(container, conf[2], ql[truncate_idx:])
        return conf, container, ql, snapshot, True
    snapshot = list(ql)
    ql[:] = ql[truncate_idx:]
    return conf, container, ql, snapshot, False


def _restore_truncation(conf, container, ql, snapshot, is_tuple):
    """恢复被截断的全局音质列表"""
    if snapshot is None or container is None or conf is None:
        return
    try:
        if isinstance(ql, enum.Enum):
            ql.value[:] = snapshot
        elif is_tuple:
            setattr(container, conf[2], snapshot)
        else:
            ql[:] = snapshot
    except Exception as e:
        logger.warning(f'恢复音质截断失败: {e}')


# ==================== raw 重建 ====================

def _rebuild_raw(source: str, song_id: str) -> Optional[dict]:
    """raw 缓存 miss 时，调官方详情接口重建 native search_result"""
    if source == 'netease':
        return netease_api.get_raw(song_id)
    if source == 'qq':
        return qq_api.get_raw(song_id)
    return None


# ==================== QQ：musicdl 串行 ====================

def _resolve_qq(raw: dict, song_id: str, quality: str) -> Optional[dict]:
    """musicdl 串行解析（第三方源 → 官方 vkey 链式比较）"""
    client = _get_client('qq')
    platform_client = client.music_clients.get('QQMusicClient') if client else None
    if not platform_client:
        return None

    with _TRUNCATION_LOCK:
        conf, container, ql, snapshot, is_tuple = _apply_truncation('qq', quality)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                platform_client._initsession()
                song_info = platform_client._parsewiththirdpartapis(
                    search_result=raw, request_overrides={},
                )
                song_info = platform_client._parsewithofficialapiv1(
                    search_result=raw,
                    song_info_flac=song_info,
                    lossless_quality_is_sufficient=conf is None,
                    lossless_quality_definitions={'flac', 'ogg'},
                    request_overrides={},
                )
        except Exception as e:
            logger.warning(f'resolve_qq error for {song_id}: {e}')
            return None
        finally:
            _restore_truncation(conf, container, ql, snapshot, is_tuple)
            _cleanup_output(client)

    if not _is_valid_info(song_info):
        return None
    return _songinfo_to_resolved(song_info)


def _songinfo_to_resolved(song_info) -> dict:
    """musicdl SongInfo → resolved dict"""
    return {
        'download_url': _normalize_download_url(song_info.download_url),
        'ext': song_info.ext or 'mp3',
        'bitrate': song_info.bitrate or 0,
        'file_size_bytes': song_info.file_size_bytes or 0,
        'lyric': song_info.lyric or '',
        'cover_url': song_info.cover_url or '',
        'duration_s': song_info.duration_s or 0,
    }


# ==================== 网易：竞速 ====================

def _resolve_netease(raw: dict, song_id: str, quality: str,
                     with_lyric: bool) -> Optional[dict]:
    """网易竞速解析"""
    t_start = time.time()
    cookie_ok = check_cookie()

    def _run_thirdpart():
        client = _get_client('netease')
        platform_client = client.music_clients.get('NeteaseMusicClient') if client else None
        if not platform_client:
            return None
        with _TRUNCATION_LOCK:
            conf, container, ql, snapshot, is_tuple = _apply_truncation('netease', quality)
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    platform_client._initsession()
                    return platform_client._parsewiththirdpartapis(
                        search_result=raw, request_overrides={},
                    )
            finally:
                _restore_truncation(conf, container, ql, snapshot, is_tuple)
                _cleanup_output(client)

    def _run_thirdpart_safe():
        try:
            return _run_thirdpart()
        except Exception as e:
            logger.warning(f'resolve_netease thirdpart error for {song_id}: {e}')
            return None

    pool = ThreadPoolExecutor(max_workers=2)
    f_tp = pool.submit(_run_thirdpart_safe)
    f_official = pool.submit(netease_official_get_song, song_id, quality, raw, with_lyric) if cookie_ok else None

    tp_resolved = None
    try:
        song_info = f_tp.result(timeout=10)
    except Exception:
        song_info = None
    if _is_valid_info(song_info):
        tp_resolved = _songinfo_to_resolved(song_info)
    tp_elapsed = time.time() - t_start

    if not tp_resolved and not cookie_ok:
        try:
            client = _get_client('netease')
            platform_client = client.music_clients.get('NeteaseMusicClient') if client else None
            if platform_client:
                with contextlib.redirect_stdout(sys.stderr):
                    song_info = platform_client._parsewithofficialapiv1(
                        search_result=raw,
                        song_info_flac=None,
                        lossless_quality_is_sufficient=True,
                        lossless_quality_definitions={'flac', 'm4a', 'ogg', 'ape', 'wav'},
                        request_overrides={},
                    )
                if _is_valid_info(song_info):
                    tp_resolved = _songinfo_to_resolved(song_info)
        except Exception as e:
            logger.warning(f'resolve_netease official-v1 fallback error: {e}')

    official_info = None
    if f_official is not None:
        try:
            official_info = f_official.result(timeout=4)
        except Exception:
            official_info = None
    pool.shutdown(wait=False)
    logger.debug(
        f'竞速: cookie={"OK" if cookie_ok else "无"}, '
        f'tp={tp_elapsed:.1f}s{"✓" if tp_resolved else "✗"}, '
        f'off={time.time()-t_start:.1f}s{"✓" if official_info else "✗"}'
    )

    if tp_resolved and official_info:
        tp_size = tp_resolved.get('file_size_bytes', 0) or 0
        off_size = official_info.get('size', 0) or 0
        chosen = 'thirdpart' if tp_size >= off_size else 'official'
    elif tp_resolved:
        chosen = 'thirdpart'
    elif official_info:
        chosen = 'official'
    else:
        return None

    if chosen == 'thirdpart':
        return tp_resolved
    return {
        'download_url': official_info['url'],
        'ext': official_info.get('fileType', 'mp3'),
        'bitrate': 0,
        'file_size_bytes': official_info.get('size', 0) or 0,
        'lyric': official_info.get('lyric', '') or '',
        'cover_url': official_info.get('picUrl', ''),
        'duration_s': (official_info.get('duration', 0) or 0) / 1000,
        '_level': official_info.get('level', quality),
        '_requested_level': official_info.get('requested_level', quality),
        '_level_fallback': official_info.get('level_fallback', False),
        '_api_source': official_info.get('api_source', 'cookie_official_eapi'),
    }


# ==================== 公开接口 ====================

def musicdl_get_song(song_id: str, source: str, quality: str = 'lossless',
                     raw: Optional[dict] = None, with_lyric: bool = True) -> Optional[dict]:
    """获取单曲播放/下载信息

    raw: native 平台搜索结果（search 阶段缓存传入；miss 时调详情接口重建）
    返回 /song 接口格式，完全失败返回 None
    """
    if source not in PLATFORM_MAP:
        return None

    if not isinstance(raw, dict) or not raw:
        raw = _rebuild_raw(source, song_id)
        if not raw:
            logger.warning(f'[{source}] {song_id} raw 重建失败（详情接口无结果）')
            return None

    resolved = raw.get('_resolved')
    official_from_cache = bool(resolved and resolved.get('_api_source'))
    if not resolved:
        if source == 'netease':
            resolved = _resolve_netease(raw, song_id, quality, with_lyric)
        else:
            resolved = _resolve_qq(raw, song_id, quality)
        if resolved:
            raw['_resolved'] = resolved
    if not resolved or not resolved.get('download_url'):
        return None

    ext = resolved.get('ext', 'mp3') or 'mp3'
    url = resolved['download_url']
    url_ext = Path(urlparse(url).path).suffix.lstrip('.').lower()
    if url_ext in ('mp3', 'm4a', 'ogg', 'opus') and ext in ('flac', 'ape', 'wav'):
        ext = url_ext

    if resolved.get('_level'):
        level = resolved['_level']
        level_fallback = resolved.get('_level_fallback', False)
        api_source = resolved.get('_api_source', 'cookie_official_eapi')
    else:
        level = quality
        _EXT_MAX_LEVEL = {'mp3': 'exhigh', 'm4a': 'exhigh', 'ogg': 'exhigh', 'opus': 'exhigh'}
        if ext in _EXT_MAX_LEVEL and quality in ('hires', 'lossless'):
            level = 'exhigh'
        level_fallback = level != quality
        api_source = 'musicdl'
    if official_from_cache:
        api_source = resolved.get('_api_source', api_source)

    return {
        'id': str(song_id),
        'name': raw.get('name') or raw.get('title') or raw.get('songname') or '',
        'artist': _artists_str(source, raw),
        'artists': _artists_str(source, raw),
        'album': _album_str(source, raw),
        'picUrl': _cover_url(source, raw) or resolved.get('cover_url', ''),
        'duration': int(float(raw.get('dt') or 0)) or int(float(raw.get('interval') or 0)) * 1000,
        'url': url,
        'level': level,
        'requested_level': quality,
        'level_fallback': level_fallback,
        'fileType': ext,
        'source': source,
        'api_source': api_source,
        'available': True,
        'lyric': resolved.get('lyric', '') or '',
        'size': resolved.get('file_size_bytes', 0) or 0,
        'bitrate': resolved.get('bitrate', 0) or 0,
    }


def _artists_str(source: str, raw: dict) -> str:
    if source == 'netease':
        return ', '.join(a.get('name', '') for a in (raw.get('ar') or []) if isinstance(a, dict))
    return ', '.join(s.get('name', '') for s in (raw.get('singer') or []) if isinstance(s, dict))


def _album_str(source: str, raw: dict) -> str:
    if source == 'netease':
        return (raw.get('al') or {}).get('name', '') or ''
    return (raw.get('album') or {}).get('title', '') or raw.get('albumname', '') or ''


def _cover_url(source: str, raw: dict) -> str:
    if source == 'netease':
        return (raw.get('al') or {}).get('picUrl', '') or ''
    album_mid = (raw.get('album') or {}).get('mid', '') or raw.get('albummid', '')
    return f'https://y.gtimg.cn/music/photo_new/T002R800x800M000{album_mid}.jpg' if album_mid else ''


# ===== MUSIC CLIENT (UNIFIED API) =====
"""音乐客户端总控模块

2 个平台：
  - netease 网易云音乐（搜索 cloudsearch/pc + 竞速取 URL）
  - qq      QQ音乐（搜索 musicu.fcg + musicdl 串行取 URL）

搜索/详情/歌词直连官方公开接口。
"""

PLATFORM_REGISTRY = [
    ('netease', '网易云音乐', '#e72d2c', '网易云音乐平台'),
    ('qq', 'QQ音乐', '#31c27c', 'QQ音乐平台'),
]


class MusicClient:
    """统一的音乐客户端总控类"""

    def __init__(self):
        self.default_platform = 'netease'

    def get_platforms(self) -> List[Dict[str, str]]:
        return [
            {'id': pid, 'name': name, 'color': color, 'description': desc}
            for pid, name, color, desc in PLATFORM_REGISTRY
        ]

    def _validate_platform(self, platform: str) -> str:
        platform = platform or self.default_platform
        if platform not in [p[0] for p in PLATFORM_REGISTRY]:
            raise ValueError(f"不支持的平台: {platform}")
        return platform

    # ==================== 搜索 ====================

    def search(self, keyword: str, platform: str = None,
               limit: int = 50, quality: str = 'lossless') -> Dict[str, Any]:
        """搜索歌曲（官方公开 API 直连）"""
        platform = self._validate_platform(platform)
        search_api = netease_api if platform == 'netease' else qq_api
        songs, _ = search_api.search(keyword, limit=limit)

        for song in songs:
            qmap = song.get('qualityMap') or {}
            best = match_quality(qmap, quality)
            entry = qmap.get(best) or {}
            song['matchQuality'] = {
                'quality': best,
                'br': entry.get('br', 0),
                'size': entry.get('size', 0),
            } if best else {}

        return {'data': songs, 'search_source': 'official_api'}

    # ==================== 歌曲详情（播放/下载） ====================

    def get_song(self, song_id: Any, quality: str = 'lossless',
                 platform: str = None, with_lyric: bool = True,
                 quality_map: dict = None) -> Optional[Dict[str, Any]]:
        """一次性获取歌曲完整信息：元信息 + 按请求音质的播放 URL + 可选歌词"""
        platform = self._validate_platform(platform)
        song_id_str = str(song_id.get('id') if isinstance(song_id, dict) else song_id)

        result = musicdl_get_song(song_id_str, platform, quality=quality,
                                  with_lyric=with_lyric)
        if not result:
            return None

        actual_level = result.get('level') or quality
        result['level'] = actual_level
        if not result.get('file_ext'):
            result['file_ext'] = result.get('fileType', 'mp3')

        result['qualityMap'] = {
            'requested': {'quality': quality},
            'actual': {'quality': actual_level},
        }
        return result

    # ==================== 歌词 ====================

    def get_lyric(self, song_id: str, platform: str = None) -> Dict[str, Any]:
        """获取歌词（官方公开 API 直连）"""
        platform = self._validate_platform(platform)
        api = netease_api if platform == 'netease' else qq_api
        try:
            raw = api.get_lyric(str(song_id))
            return {
                'lyric': raw or '',
                'nolyric': not bool(raw),
                'uncollected': False,
                'platform': platform,
            }
        except Exception as e:
            logger.error(f'get_lyric({song_id}, {platform}) 失败: {e}')
            return {'lyric': '', 'nolyric': True, 'uncollected': False, 'platform': platform, 'error': str(e)}

    # ==================== 歌单 ====================

    def parse_playlist(self, playlist_id: str, platform: str = None,
                       page: int = 1, size: int = 100) -> Optional[Dict[str, Any]]:
        """解析歌单（netease 官方 API，qq 官方 fcg）"""
        platform = self._validate_platform(platform)
        if platform == 'qq':
            playlist = qq_api.parse_playlist(playlist_id, page=page, size=size)
        else:
            playlist = netease_api.parse_playlist(playlist_id, page=page, size=size)
        if not playlist:
            return None
        for t in playlist.get('tracks') or []:
            if not t.get('source'):
                t['source'] = platform
        return playlist


# 全局单例
music_client = MusicClient()


# ==================== 兼容函数接口 ====================

def search_music(keywords: str, platform: str = None, limit: int = 50,
                 quality: str = 'lossless') -> Dict[str, Any]:
    return music_client.search(keywords, platform, limit=limit, quality=quality)


def get_song(song_id: str, quality: str, platform: str = None,
             with_lyric: bool = True, quality_map: dict = None) -> Optional[Dict[str, Any]]:
    return music_client.get_song(song_id, quality, platform,
                                 with_lyric=with_lyric, quality_map=quality_map)


def parse_playlist(playlist_id: str, platform: str = None,
                   page: int = 1, size: int = 100) -> Optional[Dict[str, Any]]:
    return music_client.parse_playlist(playlist_id, platform, page=page, size=size)


def get_platforms() -> List[Dict[str, str]]:
    return music_client.get_platforms()


def get_lyric(song_id: str, platform: str = None) -> Dict[str, Any]:
    return music_client.get_lyric(song_id, platform)
