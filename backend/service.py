"""业务服务层

- MusicService: 搜索 / 歌曲（路由层直接调用的 2 个方法）
- BatchDownloadService: 批量下载（任务管理 + 异步下载 + 状态源）

设计原则：
- 公开 API：路由层唯一直接调用的方法
- 私有方法：仅服务内部使用，前缀 `_`
- 客户端调用：直接调 `sources.music_client` 提供的函数
"""
import json
import logging
import os
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Any, Optional

import requests

from sources.music_client import music_client, search_music, get_song, get_platforms, parse_playlist
from utils.url_parser import parse_url
from utils.filename import (
    sanitize_filename as _sanitize_filename,
    build_filename as _build_filename,
)
from utils.app_config import QUALITY_LEVELS

logger = logging.getLogger(__name__)


def _get_level_display(quality: str, file_ext: str = '') -> Dict[str, str]:
    """把 quality key 转成前端展示所需的字段

    Returns:
        {'name': 显示名, 'format': 格式描述, 'file_ext': 扩展名（不带点）}
    """
    cfg = QUALITY_LEVELS.get(quality) or QUALITY_LEVELS.get('standard', {})
    ext = file_ext.lstrip('.').lower() if file_ext else cfg.get('format', 'mp3').split('/')[0].lower()
    return {
        'name': cfg.get('label', quality),
        'format': cfg.get('description', ''),
        'file_ext': ext,
    }

from utils.audio_utils import (
    get_extension as _get_extension,
    detect_audio_type as _detect_audio_type,
    safe_remove as _safe_remove,
)
from utils.metadata import write_metadata as _write_metadata


# ==================== Music Service ====================

class MusicService:
    """音乐业务服务 - 2 个公开方法供路由调用：search / get_song_info"""

    # ==================== 公开 API（路由直接调用） ====================

    def search(self, keyword: str, platform: str = None,
               limit: int = 50, quality: str = 'lossless') -> Dict[str, Any]:
        """统一搜索

        1. keyword 是 URL → 解析后拿歌曲/歌单详情
        2. 否则按关键词搜歌曲（官方公开 API 直连）
        """
        parsed = parse_url(keyword)
        if parsed:
            return self._resolve_from_url(parsed)
        return self._search_by_keyword(keyword, platform, limit, quality=quality)

    def get_song_info(self, song_id, quality: str = 'lossless',
                      platform: str = None,
                      quality_map: dict = None,
                      with_lyric: bool = True) -> Optional[Dict[str, Any]]:
        """获取歌曲完整信息（基本信息 + 按请求音质的播放 URL + 可选歌词）"""
        return get_song(song_id, quality, platform, quality_map=quality_map, with_lyric=with_lyric)

    def get_platforms(self) -> List[Dict[str, str]]:
        """获取可用平台列表（前端从 /platforms 接口读取，避免硬编码）"""
        try:
            return music_client.get_platforms()
        except Exception as e:
            logger.error(f"获取平台列表失败: {e}")
            return []

    # ==================== 私有方法（仅服务内部使用） ====================

    def _resolve_from_url(self, parsed: Dict[str, str]) -> Dict[str, Any]:
        """URL 解析后获取详情（支持歌曲链接和歌单链接）"""
        resource_type = parsed.get('type')
        resource_id = parsed['id']
        source_platform = parsed['platform']

        if resource_type == 'music':
            song_info = self.get_song_info(resource_id, 'lossless', source_platform)
            if song_info and song_info.get('id') and song_info.get('url'):
                return {
                    'data': [song_info],
                    'type': 'song',
                    'warnings': [],
                }
            return {
                'data': [],
                'type': 'song',
                'error': '未找到歌曲信息（可能 URL 已失效）',
                'warnings': [],
            }

        if resource_type == 'playlist':
            playlist = parse_playlist(resource_id, platform=source_platform)
            if playlist and playlist.get('tracks'):
                return {
                    'data': playlist['tracks'],
                    'type': 'playlist',
                    'detail': {
                        'name': playlist.get('name') or '歌单',
                        'creator': playlist.get('creator') or '',
                        'cover': playlist.get('cover') or '',
                        'trackCount': playlist.get('trackCount') or len(playlist['tracks']),
                    },
                    'warnings': [],
                }
            return {
                'data': [],
                'type': 'playlist',
                'error': f'{source_platform} 平台暂不支持歌单解析',
                'warnings': [],
            }

        return {
            'data': [],
            'type': 'unknown',
            'error': f'暂不支持解析 {resource_type} 类型的链接',
            'warnings': [],
        }

    def _search_by_keyword(self, keyword: str, platform: str, limit: int,
                           quality: str = 'lossless') -> Dict[str, Any]:
        """关键字搜索歌曲"""
        try:
            result = search_music(keyword, platform, limit, quality=quality)
            songs = result.get('data', []) if isinstance(result, dict) else result
            return {'data': songs, 'type': 'song', 'search_source': 'official_api', 'warnings': []}
        except Exception as e:
            logger.error(f"搜索失败: {keyword!r}, platform={platform}, error={e}")
            return {
                'data': [],
                'type': 'song',
                'error': f'搜索失败: {str(e)[:100]}',
                'warnings': [],
            }


def _build_detailed_error(song_info: Optional[dict], source: str,
                          quality: str, actual_quality: str,
                          quality_map: dict) -> str:
    """构建详细的失败信息（透传给前端展示）"""
    plat_names = {'netease': '网易云', 'qq': 'QQ音乐', 'netease_self': '网易自用版'}
    plat_name = plat_names.get(source, source or '未知平台')
    qmap = quality_map or {}
    available = [k for k, v in qmap.items() if isinstance(v, dict) and v]

    parts = [f'{plat_name}平台未找到可用的播放链接（请求音质: {quality}）']
    if available:
        parts.append(f'该歌曲可用音质: {", ".join(available)}')
    if song_info and song_info.get('_tried_levels'):
        parts.append(f'已尝试音质档位: {", ".join(song_info["_tried_levels"])}')
    parts.append('可能原因: 版权限制 / VIP 歌曲 / 该音质无资源')
    return '；'.join(parts)


# ==================== Batch Download Service ====================

class BatchDownloadService:
    """批量下载服务
    职责：
    - 管理任务状态（task_id → {status, progress, file_path, ...}）
    - 后台并发下载 + 写 metadata + 打包 ZIP
    - 提供状态查询接口
    - 提供文件下载信息接口
    """

    # 任务完成后自动清理的秒数（2 小时）
    TASK_TTL = 7200

    # 并发下载线程数
    MAX_WORKERS = 10

    # 音频扩展名 → MIME 类型
    EXT_MIME_TYPES = {
        '.mp3': 'audio/mpeg',
        '.flac': 'audio/flac',
        '.m4a': 'audio/mp4',
        '.ogg': 'audio/ogg',
        '.wav': 'audio/wav',
    }

    # 持久化目录（跨 gunicorn worker 共享），可通过环境变量 TASKS_DIR 覆盖
    _TASKS_DIR = os.environ.get('TASKS_DIR', '/app/logs/batch_tasks')

    def __init__(self):
        self._tasks: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._ensure_store_dir()
        self._load_existing_tasks()

    # ==================== 磁盘持久化 ====================

    def _ensure_store_dir(self):
        try:
            os.makedirs(self._TASKS_DIR, exist_ok=True)
        except Exception as e:
            logger.warning(f'无法创建任务持久化目录 {self._TASKS_DIR}: {e}')

    def _task_path(self, task_id: str) -> str:
        return os.path.join(self._TASKS_DIR, f'{task_id}.json')

    def _save_to_disk(self, task_id: str, task: dict):
        path = self._task_path(task_id)
        try:
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(task, f, ensure_ascii=False, default=str)
            os.replace(tmp, path)
        except Exception as e:
            logger.warning(f'保存任务 {task_id} 到磁盘失败: {e}')

    def _delete_from_disk(self, task_id: str):
        path = self._task_path(task_id)
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception as e:
            logger.warning(f'删除任务 {task_id} 磁盘文件失败: {e}')

    def _load_existing_tasks(self):
        try:
            if not os.path.isdir(self._TASKS_DIR):
                return
            now = time.time()
            for name in os.listdir(self._TASKS_DIR):
                if not name.endswith('.json'):
                    continue
                task_id = name[:-5]
                path = self._task_path(task_id)
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        task = json.load(f)
                    if task_id not in self._tasks:
                        if task.get('status') == 'running' and now - task.get('created_at', 0) > 300:
                            task['status'] = 'error'
                            task['error'] = '任务中断（服务重启）'
                            self._save_to_disk(task_id, task)
                        self._tasks[task_id] = task
                except Exception as e:
                    logger.warning(f'加载任务 {task_id} 失败: {e}')
        except Exception as e:
            logger.warning(f'加载已有任务失败: {e}')

    def _disk_task_ids(self) -> set:
        try:
            if not os.path.isdir(self._TASKS_DIR):
                return set()
            return {
                name[:-5] for name in os.listdir(self._TASKS_DIR)
                if name.endswith('.json')
            }
        except Exception:
            return set()

    def _get_task(self, task_id: str) -> dict | None:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is not None:
            return task
        path = self._task_path(task_id)
        try:
            with open(path, 'r', encoding='utf-8') as f:
                task = json.load(f)
            with self._lock:
                self._tasks[task_id] = task
            return task
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        except Exception as e:
            logger.warning(f'读取任务 {task_id} 失败: {e}')
            return None

    def _all_tasks(self) -> list[tuple[str, dict]]:
        seen = set()
        result = []
        with self._lock:
            for tid, t in self._tasks.items():
                seen.add(tid)
                result.append((tid, t))
        for tid in self._disk_task_ids():
            if tid not in seen:
                t = self._get_task(tid)
                if t is not None:
                    result.append((tid, t))
        return result

    # ==================== 公开 API（路由直接调用） ====================

    def start(self, items: list, zip_name: str, settings: dict) -> dict:
        """启动批量下载任务，立即返回 task_id 等信息"""
        if not items:
            raise ValueError("缺少 items 参数")

        settings_quality = settings.get('selectedQuality', '')
        if settings_quality:
            for item in items:
                if not item.get('quality'):
                    item['quality'] = settings_quality

        task_id = f"task_{uuid.uuid4().hex[:16]}"

        initial_songs = []
        for item in items:
            item_quality = item.get('quality', 'lossless')
            display = _get_level_display(item_quality, '')
            initial_songs.append({
                'id': item.get('id', ''),
                'name': item.get('name', '未知歌曲'),
                'artist': item.get('artist', item.get('artists', '')),
                'platform': item.get('platform') or item.get('source', ''),
                'level': item_quality,
                'level_name': display['name'],
                'file_ext': '',
                'file_format': display['format'],
                'status': 'pending',
                'file_size': 0,
                'error': '',
                'started_at': 0,
                'completed_at': 0,
            })

        with self._lock:
            self._tasks[task_id] = {
                'status': 'running',
                'total': len(items),
                'completed': 0,
                'failed': 0,
                'current': '',
                'zip_path': None,
                'zip_name': zip_name,
                'errors': [],
                'cancelled': False,
                'created_at': time.time(),
                'completed_at': 0,
                'file_size': 0,
                'songs': initial_songs,
            }
            self._save_to_disk(task_id, self._tasks[task_id])

        thread = threading.Thread(
            target=self._run_batch_task,
            args=(task_id, items, zip_name, settings)
        )
        thread.daemon = True
        thread.start()

        return {
            'task_id': task_id,
            'total': len(items),
            'file_size': 0,
        }

    def get_list(self) -> list:
        """列出所有任务（按创建时间倒序）"""
        items = [self._task_to_dict(tid, t) for tid, t in self._all_tasks()]
        items.sort(key=lambda x: x.get('created_at', 0), reverse=True)
        return items

    def cancel(self, task_id: str):
        """取消/删除任务"""
        with self._lock:
            task = self._tasks.get(task_id)
        if not task:
            return None

        with self._lock:
            task['cancelled'] = True
            status = task['status']
            zip_path = task.get('zip_path')

        if zip_path and os.path.exists(zip_path):
            _safe_remove(zip_path)

        if status == 'running':
            time.sleep(0.3)

        self._delete_from_disk(task_id)

        with self._lock:
            self._tasks.pop(task_id, None)

        return {'task_id': task_id, 'previous_status': status}

    def get_state(self, task_id: str):
        """获取当前任务状态，返回 None 表示任务不存在"""
        task = self._get_task(task_id)
        if not task:
            return None
        return {
            'status': task['status'],
            'total': task['total'],
            'completed': task['completed'],
            'failed': task['failed'],
            'current': task['current'],
            'file_size': task.get('file_size', 0),
            'errors': task.get('errors', []),
            'error': task.get('error', ''),
            'songs': task.get('songs', []),
        }

    def get_file_info(self, task_id: str):
        """获取下载文件信息（供 send_file 使用）"""
        task = self._get_task(task_id)
        if not task:
            return None
        is_single = task.get('single_file', False)
        path = task.get('zip_path')
        name = task.get('zip_name', 'playlist')
        if is_single and path:
            ext = os.path.splitext(path)[1]
            mime_type = self.EXT_MIME_TYPES.get(ext, 'audio/mpeg')
        else:
            mime_type = 'application/zip'
        return {
            'status': task['status'],
            'path': path,
            'name': name,
            'is_single': is_single,
            'mime_type': mime_type,
        }

    def cleanup(self, task_id: str):
        """下载完成后清理：移除任务 + 删除文件"""
        self._delete_from_disk(task_id)
        with self._lock:
            t = self._tasks.pop(task_id, None)
        if t:
            _safe_remove(t.get('zip_path', ''))

    # ==================== 私有方法 ====================

    @staticmethod
    def _task_to_dict(task_id: str, task: dict) -> dict:
        """对外暴露的任务状态（不包含 zip_path 等敏感字段）"""
        return {
            'task_id': task_id,
            'status': task['status'],
            'name': task.get('zip_name', ''),
            'total': task['total'],
            'completed': task['completed'],
            'failed': task['failed'],
            'current': task.get('current', ''),
            'errors': task.get('errors', []),
            'error': task.get('error', ''),
            'created_at': task.get('created_at', 0),
            'completed_at': task.get('completed_at', 0),
            'single_file': task.get('single_file', False),
            'file_size': task.get('file_size', 0),
            'songs': task.get('songs', []),
        }

    def _update_song_status(self, task_id: str, song_id: str, **updates):
        """更新 task.songs 数组中某首歌的状态字段（线程安全）"""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            saved = False
            for s in task.get('songs', []):
                if s.get('id') == song_id:
                    s.update(updates)
                    saved = True
                    break
            if saved:
                self._save_to_disk(task_id, task)

    def _process_song(self, item: dict, settings: dict, task_id: str = None):
        """处理单首歌曲：获取对应音质 URL → 下载音频 → 写 metadata → 返回结果"""
        song_id = item.get('id')
        if not song_id:
            return None

        quality = item.get('quality', 'lossless')
        source = item.get('source', '').strip() or None
        name = item.get('name', 'song')
        artist = item.get('artist', '')
        album = item.get('album', '')
        item_quality_map = item.get('qualityMap') or {}

        mp3_hash = item.get('mp3_hash', '')
        song_id_arg = song_id

        if task_id:
            self._update_song_status(task_id, song_id,
                status='processing',
                started_at=time.time(),
            )

        try:
            song_info = music_service.get_song_info(
                song_id_arg, quality, source,
                quality_map=item_quality_map,
                with_lyric=True,
            )
            url = song_info.get('url') if song_info else None
            if not url:
                actual_level = (song_info.get('level') or quality) if song_info else quality
                detail_msg = _build_detailed_error(
                    song_info, source, quality, actual_level, item_quality_map
                )
                if task_id:
                    self._update_song_status(task_id, song_id,
                        status='failed',
                        error=detail_msg,
                        completed_at=time.time(),
                    )
                return None

            # 拿到 url 后立刻推音质/格式/扩展名信息
            extension = _get_extension(url, fallback=song_info.get('fileType', 'mp3'))
            if not extension.startswith('.'):
                extension = '.' + extension
            actual_level = song_info.get('level') or quality
            display = _get_level_display(actual_level, extension)
            if task_id:
                self._update_song_status(task_id, song_id,
                    level=actual_level,
                    level_name=display['name'],
                    file_ext=display['file_ext'],
                    file_format=display['format'],
                )

            fd, tmp_path = tempfile.mkstemp(suffix=extension, prefix='wan-music-batch-')
            os.close(fd)

            try:
                resp = requests.get(url, stream=True, timeout=60,
                                    headers={'User-Agent': 'Mozilla/5.0'})
                resp.raise_for_status()
                with open(tmp_path, 'wb') as f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)

                # 用 magic bytes 检测真实类型，覆盖错误扩展名
                detected = _detect_audio_type(tmp_path)
                if detected and '.' + detected != extension:
                    new_path = os.path.splitext(tmp_path)[0] + '.' + detected
                    try:
                        os.rename(tmp_path, new_path)
                        tmp_path = new_path
                        extension = '.' + detected
                    except Exception:
                        pass

                # 写 metadata（song_id 优先用原始 item['id']）
                lyric = song_info.get('lyric', '') or ''
                if settings.get('writeMetadata', True):
                    _write_metadata(
                        tmp_path, extension,
                        name or song_info.get('name', ''),
                        artist or song_info.get('artists', ''),
                        album or song_info.get('album', ''),
                        lyric,
                        song_info.get('picUrl', ''),
                        platform=song_info.get('source', source or ''),
                        song_id=str(song_id) or song_info.get('id', ''),
                    )

                arcname = _sanitize_filename(
                    _build_filename(artist or song_info.get('artists', ''),
                                    name or song_info.get('name', 'song'),
                                    extension,
                                    settings.get('filenameFormat', 'song-artist'))
                )

                actual_size = os.path.getsize(tmp_path)
                if task_id:
                    self._update_song_status(task_id, song_id,
                        status='done',
                        file_size=actual_size,
                        completed_at=time.time(),
                    )

                return {
                    'tmp_path': tmp_path,
                    'arcname': arcname,
                    'lrc_content': None,
                    'name': name,
                }
            except Exception:
                _safe_remove(tmp_path)
                raise

        except Exception as e:
            err_str = str(e)[:200]
            logger.warning(f'批量下载: [{song_id}] 失败: {err_str}')
            if task_id:
                self._update_song_status(task_id, song_id,
                    status='failed',
                    error=err_str,
                    completed_at=time.time(),
                )
            return None

    def _run_batch_task(self, task_id: str, items: list, zip_name: str, settings: dict):
        """后台批量下载任务（Phase 1 并发下载 → Phase 2 单线程打包）"""
        with self._lock:
            task = self._tasks.get(task_id)
        if not task:
            return

        completed_results: list[dict] = []
        failed_items: list[dict] = []

        with ThreadPoolExecutor(max_workers=self.MAX_WORKERS) as executor:
            future_to_item = {executor.submit(self._process_song, item, settings, task_id): item for item in items}
            for future in as_completed(future_to_item):
                with self._lock:
                    if task.get('cancelled'):
                        executor.shutdown(wait=False, cancel_futures=True)
                        break

                item = future_to_item[future]
                try:
                    result = future.result()
                    if result:
                        completed_results.append(result)
                    else:
                        failed_items.append({
                            'id': item.get('id'),
                            'name': item.get('name', ''),
                            'reason': '无法获取下载链接（可能因版权问题）'
                        })
                except Exception as e:
                    failed_items.append({
                        'id': item.get('id'),
                        'name': item.get('name', ''),
                        'reason': str(e)
                    })

                with self._lock:
                    if task.get('cancelled'):
                        break
                    task['completed'] = len(completed_results)
                    task['failed'] = len(failed_items)
                    task['current'] = item.get('name', '')
                    self._save_to_disk(task_id, task)

        with self._lock:
            if task.get('cancelled'):
                task['status'] = 'cancelled'
                self._save_to_disk(task_id, task)
                for r in completed_results:
                    _safe_remove(r.get('tmp_path', ''))
                return

        # Phase 2: 单曲直接保留，多首打包 zip
        zip_path = None
        try:
            if len(completed_results) == 1:
                result = completed_results[0]
                final_path = result['tmp_path']
                final_name = result['arcname']
                with self._lock:
                    task['status'] = 'done'
                    task['zip_path'] = final_path
                    task['zip_name'] = final_name
                    task['single_file'] = True
                    task['errors'] = failed_items
                    task['completed_at'] = time.time()
                    self._save_to_disk(task_id, task)
            else:
                fd, zip_path = tempfile.mkstemp(suffix='.zip', prefix='wan-music-batch-')
                os.close(fd)

                with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                    for result in completed_results:
                        zf.write(result['tmp_path'], result['arcname'])

                with self._lock:
                    task['status'] = 'done'
                    task['zip_path'] = zip_path
                    task['errors'] = failed_items
                    task['completed_at'] = time.time()
                    self._save_to_disk(task_id, task)

            timer = threading.Timer(self.TASK_TTL, self.cleanup, args=[task_id])
            timer.daemon = True
            timer.start()
        except Exception as e:
            if zip_path:
                _safe_remove(zip_path)
            for r in completed_results:
                _safe_remove(r['tmp_path'])
            with self._lock:
                task['status'] = 'error'
                task['error'] = str(e)
                self._save_to_disk(task_id, task)


# ==================== 单例 ====================

music_service = MusicService()
batch_download_service = BatchDownloadService()
