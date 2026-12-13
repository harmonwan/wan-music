"""platforms —— 合并 NetEase / QQ 两个公开搜索 API 模块

原来的 sources/search_api/netease.py 和 sources/search_api/qq.py 各自逻辑不变，
只是用 NetEase / QQ 类包装，模块级暴露 netease_api / qq_api 单例。
"""
import base64
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from utils import load_netease_cookies, cookie_header, match_quality

logger = logging.getLogger(__name__)


# ================================================================
# NetEase
# ================================================================

class NetEase:
    """网易云音乐公开 API（直连官方接口）

    - 搜索：POST https://music.163.com/api/cloudsearch/pc
    - 歌曲详情（raw 重建）：POST https://interface3.music.163.com/api/v3/song/detail
    - 歌词：POST https://interface3.music.163.com/api/song/lyric
    - 歌单：POST https://music.163.com/api/v6/playlist/detail + v3/song/detail 批量补全

    搜索结果保留原始 dict（native 格式），供 musicdl adapter 取 URL 和
    网易自用版 cookie 取 URL 复用（缓存放在 song_info_cache，payload['_raw']）。
    """

    _UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36'
    _HEADERS = {'User-Agent': _UA, 'Referer': 'https://music.163.com'}
    # 用户 cookie 提权（VIP 可见 hires/私密歌单等），实例化时加载一次
    _SEARCH_URL = 'https://music.163.com/api/cloudsearch/pc'
    _DETAIL_URL = 'https://interface3.music.163.com/api/v3/song/detail'
    _LYRIC_URL = 'https://interface3.music.163.com/api/song/lyric'
    _PLAYLIST_URL = 'https://music.163.com/api/v6/playlist/detail'

    def __init__(self):
        _cookie = load_netease_cookies()
        self._HEADERS_WITH_COOKIE = {**self._HEADERS, **cookie_header(_cookie)}
        self.logger = logging.getLogger(__name__ + '.NetEase')

    # ==================== 标准化 ====================

    def normalize_netease(self, raw: dict) -> Dict[str, Any]:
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

    def search(self, keyword: str, limit: int = 50, offset: int = 0) -> Tuple[List[dict], Dict[str, dict]]:
        """公开搜索，返回 (统一格式列表, {song_id: native raw})"""
        resp = requests.post(
            self._SEARCH_URL,
            data={'s': keyword, 'type': 1, 'limit': limit, 'offset': offset},
            headers=self._HEADERS_WITH_COOKIE, timeout=10,
        )
        resp.raise_for_status()
        result = resp.json().get('result') or {}
        raws = result.get('songs') or []

        songs, raw_by_id = [], {}
        for raw in raws:
            if not isinstance(raw, dict) or not raw.get('id'):
                continue
            try:
                song = self.normalize_netease(raw)
                songs.append(song)
                raw_by_id[song['id']] = raw
            except Exception as e:
                self.logger.debug(f'normalize_netease 跳过异常结果: {e}')
        return songs, raw_by_id

    # ==================== 详情 / 歌词 ====================

    def get_raw(self, song_id) -> Optional[dict]:
        """获取 native 歌曲详情（raw 缓存 miss 时重建，返回 cloudsearch 同构 dict）"""
        try:
            resp = requests.post(self._DETAIL_URL, data={'c': json.dumps([{'id': int(song_id), 'v': 0}])},
                                 headers=self._HEADERS_WITH_COOKIE, timeout=10)
            resp.raise_for_status()
            songs = resp.json().get('songs') or []
            return songs[0] if songs else None
        except Exception as e:
            self.logger.warning(f'netease get_raw({song_id}) 失败: {e}')
            return None

    def get_lyric(self, song_id) -> str:
        """获取歌词（LRC），失败返回空串"""
        data = {'id': song_id, 'cp': 'false', 'tv': '0', 'lv': '0',
                'rv': '0', 'kv': '0', 'yv': '0', 'ytv': '0', 'yrv': '0'}
        try:
            resp = requests.post(self._LYRIC_URL, data=data, headers=self._HEADERS_WITH_COOKIE, timeout=10)
            resp.raise_for_status()
            return (resp.json().get('lrc') or {}).get('lyric', '') or ''
        except Exception as e:
            self.logger.debug(f'netease get_lyric({song_id}) 失败: {e}')
            return ''

    # ==================== 歌单 ====================

    def _normalize_track_list(self, raw_tracks: list) -> list:
        tracks = []
        for raw in raw_tracks or []:
            if not isinstance(raw, dict):
                continue
            try:
                track = self.normalize_netease(raw)
                if track.get('id') and track.get('name'):
                    tracks.append(track)
            except Exception:
                continue
        return tracks

    def _fetch_tracks_by_ids(self, track_ids: list, size: int) -> list:
        """v3/song/detail 分批补全歌曲（每批 200 首）"""
        tracks = []
        ids = [t.get('id') for t in track_ids if isinstance(t, dict) and t.get('id')][:size]
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            try:
                c = json.dumps([{'id': sid, 'v': 0} for sid in chunk])
                resp = requests.post(self._DETAIL_URL, data={'c': c}, headers=self._HEADERS_WITH_COOKIE, timeout=15)
                resp.raise_for_status()
                tracks.extend(self._normalize_track_list(resp.json().get('songs') or []))
            except Exception as e:
                self.logger.warning(f'netease 批量详情失败（{len(chunk)} 首）: {e}')
        return tracks

    def parse_playlist(self, playlist_id: str, page: int = 1, size: int = 100) -> Optional[dict]:
        """解析网易云歌单（官方 API）

        大歌单 detail 只内嵌前 N 首，需要 trackIds + v3/song/detail 补全。
        """
        try:
            resp = requests.post(self._PLAYLIST_URL,
                                 data={'id': playlist_id, 'n': 1000, 's': 8},
                                 headers=self._HEADERS_WITH_COOKIE, timeout=15)
            resp.raise_for_status()
            pl = resp.json().get('playlist') or {}
        except Exception as e:
            self.logger.warning(f'netease parse_playlist({playlist_id}) 请求失败: {e}')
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
            tracks = self._fetch_tracks_by_ids(track_ids[start:start + size], size)
        else:
            tracks = self._normalize_track_list((pl.get('tracks') or [])[start:start + size])

        return {
            'name': name,
            'creator': creator,
            'cover': cover,
            'trackCount': track_count or len(tracks),
            'tracks': tracks,
            'api_source': 'official_api',
        }


# ================================================================
# QQ
# ================================================================

class QQ:
    """QQ音乐公开 API（直连官方接口）

    - 搜索：POST https://u.y.qq.com/cgi-bin/musics.fcg（加密端点，带 sign）
            module=music.search.SearchCgiService method=DoSearchForQQMusicMobile
    - 歌曲详情（raw 重建）：musics.fcg module=music.pf_song_detail_svr
    - 歌词：GET https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg（base64）
    - 歌单：GET https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg

    签名/加密逻辑复用 musicdl 的 QQMusicClientUtils（依赖 musicdl，项目必装）。
    """

    _UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36'
    _HEADERS = {'User-Agent': _UA, 'Referer': 'https://y.qq.com/', 'Origin': 'https://y.qq.com/'}

    _ENC_SEARCH_ENDPOINT = 'https://u.y.qq.com/cgi-bin/musics.fcg'
    _DETAIL_ENDPOINT = 'https://u.y.qq.com/cgi-bin/musicu.fcg'
    _LYRIC_URL = 'https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg'
    _PLAYLIST_URL = 'https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg'

    def __init__(self):
        self.logger = logging.getLogger(__name__ + '.QQ')

    # musicdl 依赖（与原 qq.py 保持完全相同的兜底路径）
    try:
        from musicdl.modules.utils.qqutils import QQMusicClientUtils, Credential
    except ImportError:  # 直接以脚本运行时的兜底
        _venv_site = Path(__file__).resolve().parents[2] / '.venv' / 'lib' / 'python3.14' / 'site-packages'
        sys.path.insert(0, str(_venv_site))
        from musicdl.modules.utils.qqutils import QQMusicClientUtils, Credential

    # ==================== 标准化 ====================

    def normalize_qq(self, raw: dict, target_platform: str = 'qq') -> Dict[str, Any]:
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

    def _signed_post(self, payload: dict, timeout: int = 10) -> dict:
        """musics.fcg 加密端点请求（自动加 sign）"""
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        resp = requests.post(
            self._ENC_SEARCH_ENDPOINT, data=body, params={'sign': self.QQMusicClientUtils.sign(payload)},
            headers=self._HEADERS, timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()

    # ==================== 搜索 ====================

    def search(self, keyword: str, limit: int = 50, offset: int = 0) -> Tuple[List[dict], Dict[str, dict]]:
        """公开搜索，返回 (统一格式列表, {song_mid: native raw})"""
        page_size = min(limit, 50)
        page_num = offset // page_size + 1 if offset else 1
        params = {
            'searchid': self.QQMusicClientUtils.randomsearchid(),
            'query': keyword,
            'search_type': 0,          # 歌曲搜索
            'num_per_page': page_size,
            'page_num': page_num,
            'highlight': 1,
            'grp': 1,
        }
        payload = self.QQMusicClientUtils.buildrequestdata(
            params=params, module='music.search.SearchCgiService',
            method='DoSearchForQQMusicMobile', credential=self.Credential(),
        )
        data = self._signed_post(payload).get('music.search.SearchCgiService.DoSearchForQQMusicMobile', {})
        raws = (((data.get('data') or {}).get('body') or {}).get('item_song')) or []

        songs, raw_by_id = [], {}
        for raw in raws:
            if not isinstance(raw, dict) or not (raw.get('mid') or raw.get('songmid')):
                continue
            try:
                song = self.normalize_qq(raw)
                songs.append(song)
                raw_by_id[song['id']] = raw
            except Exception as e:
                self.logger.debug(f'normalize_qq 跳过异常结果: {e}')
        return songs, raw_by_id

    # ==================== 详情 / 歌词 ====================

    def get_raw(self, song_mid: str) -> Optional[dict]:
        """获取 native 歌曲详情（raw 缓存 miss 时重建，返回 item_song 同构 dict）"""
        payload = {
            'songinfo': {
                'method': 'get_song_detail_yqq',
                'module': 'music.pf_song_detail_svr',
                'param': {'song_mid': str(song_mid)},
            }
        }
        try:
            resp = requests.post(self._DETAIL_ENDPOINT, json=payload, headers=self._HEADERS, timeout=10)
            resp.raise_for_status()
            return resp.json().get('songinfo', {}).get('data', {}).get('track_info') or None
        except Exception as e:
            self.logger.warning(f'qq get_raw({song_mid}) 失败: {e}')
            return None

    def get_lyric(self, song_mid: str) -> str:
        """获取歌词（LRC，base64 解码），失败返回空串"""
        params = {
            'songmid': str(song_mid), 'g_tk': '5381', 'loginUin': '0', 'hostUin': '0',
            'format': 'json', 'inCharset': 'utf8', 'outCharset': 'utf-8', 'platform': 'yqq',
        }
        try:
            resp = requests.get(self._LYRIC_URL, params=params,
                                headers={**self._HEADERS, 'Referer': 'https://y.qq.com/portal/player.html'},
                                timeout=10)
            resp.raise_for_status()
            lyric_b64 = resp.json().get('lyric') or ''
            return base64.b64decode(lyric_b64).decode('utf-8') if lyric_b64 else ''
        except Exception as e:
            self.logger.debug(f'qq get_lyric({song_mid}) 失败: {e}')
            return ''

    # ==================== 歌单 ====================

    def parse_playlist(self, playlist_id: str, page: int = 1, size: int = 100) -> Optional[dict]:
        """解析 QQ 歌单（官方 fcg 接口）"""
        try:
            resp = requests.get(
                self._PLAYLIST_URL,
                params={'disstid': str(playlist_id), 'type': '1', 'json': '1', 'utf8': '1',
                        'onlysong': '0', 'format': 'json'},
                headers={**self._HEADERS, 'Referer': f'https://y.qq.com/n/ryqq/playlist/{playlist_id}'},
                timeout=15,
            )
            resp.raise_for_status()
            cdlist = resp.json().get('cdlist') or []
        except Exception as e:
            self.logger.warning(f'qq parse_playlist({playlist_id}) 请求失败: {e}')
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
                track = self.normalize_qq(raw)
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


# ================================================================
# 模块级实例（保持与原来 from sources.search_api import netease as netease_api 同风格）
# ================================================================

netease_api = NetEase()
qq_api = QQ()
