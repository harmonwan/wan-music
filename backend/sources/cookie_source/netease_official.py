"""网易云 cookie 官方取 URL 线（竞速线程 B）

使用用户 cookie（MUSIC_U）直连官方 EAPI 接口：
  POST https://interface3.music.163.com/eapi/song/enhance/player/url/v1

- VIP 账号可拿 hires/lossless；接口返回的 `level` 为实际音质
- 按 hires → lossless → exhigh → standard 降级
- 歌词复用 search_api.netease.get_lyric（公开接口）
"""
import copy
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

from musicdl.modules.utils.neteaseutils import EapiCryptoUtils

from ..cookies import load_netease_cookies
from ..search_api import netease as netease_api
from ..quality_config import QUALITY_PRIORITY

logger = logging.getLogger(__name__)

_PLAYER_URL_API = 'https://interface3.music.163.com/eapi/song/enhance/player/url/v1'

# 降级链（从高到低）
_QUALITY_CHAIN = ('hires', 'lossless', 'exhigh', 'standard')

_cookies = load_netease_cookies()

# cookie 有效性状态：None=未检测 / True=有效 / False=无效（进程内缓存，启动时检测一次）
_cookie_status: Optional[bool] = None

_ACCOUNT_API = 'https://music.163.com/api/nuser/account/get'


def check_cookie(force: bool = False) -> bool:
    """检测 cookie 是否有效（调官方账号接口），结果进程内缓存

    服务启动时由 main.py 后台线程预热；adapter 竞速前也会惰性调用。
    """
    global _cookie_status
    if _cookie_status is not None and not force:
        return _cookie_status
    if not _cookies.get('MUSIC_U'):
        _cookie_status = False
        logger.warning('[netease_official] cookie 检测: 无 MUSIC_U，官方线不可用')
        return False
    try:
        resp = requests.post(
            _ACCOUNT_API, cookies=copy.deepcopy(_cookies),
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
    cookies = {'os': 'pc', 'appver': '', 'osver': '', 'deviceId': 'pyncm!'}
    cookies.update(copy.deepcopy(_cookies))
    resp = requests.post(
        _PLAYER_URL_API, data={'params': enc}, cookies=cookies,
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


def get_song(song_id: str, quality: str = 'lossless',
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
