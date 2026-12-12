"""音乐客户端总控模块

2 个平台：
  - netease 网易云音乐（搜索 cloudsearch/pc + 竞速取 URL：musicdl 第三方源 vs cookie 官方 EAPI）
  - qq      QQ音乐（搜索 musicu.fcg + musicdl 串行取 URL）

搜索/详情/歌词直连官方公开接口。
"""
import logging
from typing import Any, Dict, List, Optional

from sources.search_api import netease as netease_api, qq as qq_api
from sources.musicdl_source import adapter as musicdl_adapter
from sources.quality_config import match_quality
from utils.app_config import QUALITY_LEVELS

logger = logging.getLogger(__name__)

# song_info_cache（search → get_song 传递 native raw 与元信息）
try:
    from . import song_info_cache
except ImportError:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from sources import song_info_cache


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
        """搜索歌曲（官方公开 API 直连）

        返回 {'data': [...], 'search_source': 'official_api'}
        每首歌的 native raw 写入 song_info_cache（payload['_raw']）供 /song 复用
        """
        platform = self._validate_platform(platform)
        search_api = netease_api if platform == 'netease' else qq_api
        songs, raw_by_id = search_api.search(keyword, limit=limit)

        for song in songs:
            sid = song.get('id')
            raw = raw_by_id.get(sid)
            # matchQuality：按用户请求音质在 qualityMap 中降级匹配
            qmap = song.get('qualityMap') or {}
            best = match_quality(qmap, quality)
            entry = qmap.get(best) or {}
            song['matchQuality'] = {
                'quality': best,
                'br': entry.get('br', 0),
                'size': entry.get('size', 0),
            } if best else {}
            if sid:
                payload = {'_raw': raw} if raw else {}
                song_info_cache.put(platform, str(sid), payload)

        return {'data': songs, 'search_source': 'official_api'}

    # ==================== 歌曲详情（播放/下载） ====================

    def get_song(self, song_id: Any, quality: str = 'lossless',
                 platform: str = None, with_lyric: bool = True,
                 quality_map: dict = None) -> Optional[Dict[str, Any]]:
        """一次性获取歌曲完整信息：元信息 + 按请求音质的播放 URL + 可选歌词

        音质降级由底层引擎完成：
          - netease: 竞速（musicdl 第三方源 vs cookie 官方 EAPI 降级链）
          - qq: musicdl 音质截断串行
        """
        platform = self._validate_platform(platform)
        song_id_str = str(song_id.get('id') if isinstance(song_id, dict) else song_id)
        if isinstance(song_id, dict) and not quality_map:
            quality_map = song_id.get('qualityMap')

        cached = song_info_cache.get(platform, song_id_str)
        raw = (cached or {}).get('_raw')

        result = musicdl_adapter.get_song(song_id_str, platform, quality=quality,
                                          raw=raw, with_lyric=with_lyric)
        if not result:
            return None

        # 缓存元信息补全（search 阶段的 picUrl/album 等）
        if cached:
            for k in ('name', 'artists', 'album', 'picUrl', 'duration'):
                cv = cached.get(k)
                if cv and not result.get(k):
                    result[k] = cv

        # 实际音质展示信息
        actual_level = result.get('level') or quality
        level_cfg = QUALITY_LEVELS.get(actual_level) or {}
        result['level'] = actual_level
        result['level_name'] = level_cfg.get('label', actual_level)
        result['level_format'] = level_cfg.get('description', '')
        if not result.get('file_ext'):
            result['file_ext'] = result.get('fileType', 'mp3')

        # 精简 qualityMap（前端只展示请求/实际两档）
        result['qualityMap'] = {
            'requested': {'quality': quality},
            'actual': {'quality': actual_level},
        }
        return result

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
