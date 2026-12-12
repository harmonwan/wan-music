"""musicdl 取 URL 引擎

职责：网易云 / QQ 平台按用户请求的音质解析播放/下载 URL。
- 搜索不走 musicdl（搜索在 search_api 公开 API 模块）
- 网易：竞速 = musicdl 第三方源（音质截断） vs cookie 官方 EAPI（hires→…降级）
- QQ：不竞速，只走 musicdl（第三方源 → 官方 vkey 串行）
- native raw dict 由上层传入（search 阶段缓存，miss 时调官方详情接口重建）
"""
import contextlib
import enum
import importlib
import logging
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from musicdl import musicdl

from ..cookie_source import netease_official
from ..search_api import netease as netease_api, qq as qq_api

logger = logging.getLogger(__name__)

# 平台名 → musicdl 内部 client class 名
PLATFORM_MAP = {
    'netease': 'NeteaseMusicClient',
    'qq': 'QQMusicClient',
}

# musicdl 音质截断配置（保留自旧版，已实测调优）
# key: platform, value: (模块路径, 类/变量名, 属性名, {quality → 截断下标})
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
    """删除 musicdl 自动创建的 work_dirs（search_results.pkl 等）"""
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
    """按请求音质截断 musicdl 全局音质列表

    返回 (conf, quality_container, ql, ql_snapshot, ql_is_tuple)，用于 finally 恢复
    """
    conf = _QUALITY_LIST_CONF.get(source)
    truncate_idx = conf[3].get(quality) if conf else None
    logger.info(f'音质截断: source={source}, quality={quality}, 截断索引={truncate_idx}')
    if truncate_idx is None or conf is None:
        return conf, None, None, None, False

    try:
        mod = importlib.import_module(conf[0])
        container = getattr(mod, conf[1]) if conf[1] else mod
    except Exception:
        logger.warning(f'音质截断: 无法加载 {conf[0]}.{conf[1] or ""}，不截断')
        return conf, None, None, None, False

    ql = getattr(container, conf[2], None)
    if ql is None:
        return conf, container, None, None, False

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
    if isinstance(ql, enum.Enum):
        ql.value[:] = snapshot
    elif is_tuple:
        setattr(container, conf[2], snapshot)
    else:
        ql[:] = snapshot


# ==================== raw 重建 ====================

def _rebuild_raw(source: str, song_id: str) -> Optional[dict]:
    """raw 缓存 miss 时，调官方详情接口重建 native search_result"""
    if source == 'netease':
        return netease_api.get_raw(song_id)
    if source == 'qq':
        return qq_api.get_raw(song_id)
    return None


# ==================== QQ：musicdl 串行（第三方 → 官方 vkey） ====================

def _resolve_qq(raw: dict, song_id: str, quality: str) -> Optional[dict]:
    """musicdl 串行解析（第三方源 → 官方 vkey 链式比较），返回 resolved dict 或 None"""
    client = _get_client('qq')
    platform_client = client.music_clients.get('QQMusicClient') if client else None
    if not platform_client:
        return None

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


# ==================== 网易：竞速（musicdl 第三方 vs cookie 官方 EAPI） ====================

def _resolve_netease(raw: dict, song_id: str, quality: str,
                     with_lyric: bool) -> Optional[dict]:
    """网易竞速解析，返回 resolved dict 或 None

    cookie 有效 → 竞速：
      线程 A：musicdl 第三方源（音质截断），能拿 FLAC/hires 但源大量失效
      线程 B：cookie 官方 EAPI（hires→lossless→exhigh→standard），稳定快速
      两者都成功时取更大的文件；10s 内第三方未到货则用官方结果
    cookie 无效 → 直接走 musicdl（第三方源 → 官方 v1 无 cookie 兜底）
    """
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    t_start = _time.time()
    cookie_ok = netease_official.check_cookie()

    def _run_thirdpart():
        client = _get_client('netease')
        platform_client = client.music_clients.get('NeteaseMusicClient') if client else None
        if not platform_client:
            return None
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
    f_official = pool.submit(netease_official.get_song, song_id, quality, raw, with_lyric) if cookie_ok else None

    # 等第三方（最多 10s，超时放弃）
    tp_resolved = None
    try:
        song_info = f_tp.result(timeout=10)
    except Exception:
        song_info = None
    if _is_valid_info(song_info):
        tp_resolved = _songinfo_to_resolved(song_info)
    tp_elapsed = _time.time() - t_start

    # 第三方失败且 cookie 无效 → musicdl 官方 v1 兜底（无 cookie，通常 exhigh mp3）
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

    # 等官方竞速结果（官方通常 1-3s；最多再等 4s）
    official_info = None
    if f_official is not None:
        try:
            official_info = f_official.result(timeout=4)
        except Exception:
            official_info = None
    pool.shutdown(wait=False)
    logger.info(
        f'竞速结果 netease/{song_id}: cookie={"有效" if cookie_ok else "无效"} '
        f'第三方={tp_elapsed:.1f}s ({"有效" if tp_resolved else "无效/超时"}) '
        f'官方={_time.time()-t_start:.1f}s ({"有效" if official_info else "无效"})'
    )

    # 选择：两者有效比文件大小，取更大；只有一方有效用该方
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
    # 官方结果本身就是完整的 /song 格式，转成 resolved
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

def get_song(song_id: str, source: str, quality: str = 'lossless',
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

    # raw 已解析过（缓存命中）直接用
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

    # 用 URL 后缀修正 ext（部分源声明 flac 但实际返 mp3）
    ext = resolved.get('ext', 'mp3') or 'mp3'
    url = resolved['download_url']
    url_ext = Path(urlparse(url).path).suffix.lstrip('.').lower()
    if url_ext in ('mp3', 'm4a', 'ogg', 'opus') and ext in ('flac', 'ape', 'wav'):
        ext = url_ext

    # 实际音质：官方线以接口返回 level 为准；第三方线按 ext 修正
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
