"""utils —— 合并 cookies / quality_config / config / logging_config / url_parser / filename / audio_utils / metadata"""

# ===== COOKIES =====
"""cookie 加载公共模块（网易云用户 cookie，Netscape 或 k=v; 格式）"""
import logging as _logging
from pathlib import Path as _Path

_c_logger = _logging.getLogger(__name__)

_COOKIE_CANDIDATES = [
    _Path(__file__).resolve().parent / 'cookie' / 'netease_cookie.txt',
    _Path('/app/cookie/netease_cookie.txt'),
]


def load_netease_cookies() -> dict:
    for p in _COOKIE_CANDIDATES:
        if not p.exists():
            continue
        try:
            content = p.read_text(encoding='utf-8', errors='ignore').strip()
            if not content:
                continue
            cookies: dict = {}
            if '\t' in content:  # Netscape 格式
                for line in content.splitlines():
                    if not line.strip() or line.startswith('#'):
                        continue
                    parts = line.split('\t')
                    if len(parts) >= 7:
                        cookies[parts[5]] = parts[6]
            else:  # k=v; 格式
                for pair in content.split(';'):
                    pair = pair.strip()
                    if '=' in pair:
                        k, v = pair.split('=', 1)
                        cookies[k.strip()] = v.strip()
            if cookies:
                _c_logger.info(f'[cookies] 加载 {p}（{len(cookies)} 个字段）')
                return cookies
        except Exception as e:
            _c_logger.warning(f'[cookies] 加载失败 {p}: {e}')
    _c_logger.warning('[cookies] 未找到网易云 cookie 文件')
    return {}


def cookie_header(cookies: dict) -> dict:
    """把 cookie dict 转成 requests 的 Cookie header（供网易云公开 API 提权）"""
    if not cookies:
        return {}
    return {'Cookie': '; '.join(f'{k}={v}' for k, v in cookies.items())}


# ===== QUALITY CONFIG =====
"""音质等级配置模块"""

from enum import Enum
from typing import Dict


class QualityLevel(Enum):
    """音质等级枚举"""
    STANDARD = "standard"
    EXHIGH = "exhigh"
    LOSSLESS = "lossless"
    HIRES = "hires"
    SKY = "sky"
    JYEFFECT = "jyeffect"
    JYSURROUND = "jysurround"
    JYMASTER = "jymaster"
    DOLBY = "dolby"


QUALITY_DEFS = {
    # key: {label, description, format, priority}
    "jymaster":  {"label": "超清母带", "description": "FLAC 24bit/96kHz",  "format": "FLAC 24bit/96kHz", "priority": 1},
    "jysurround":{"label": "臻音全景声", "description": "Surround 3D Audio", "format": "Surround 3D",      "priority": 2},
    "dolby":     {"label": "杜比全景声", "description": "Dolby Atmos",      "format": "Dolby Atmos",      "priority": 3},
    "sky":       {"label": "沉浸环绕声", "description": "Surround Audio",   "format": "Surround",         "priority": 4},
    "jyeffect":  {"label": "高清环绕声", "description": "Spatial Audio",    "format": "Spatial",          "priority": 5},
    "hires":     {"label": "Hi-Res",     "description": "FLAC 24bit",       "format": "FLAC 24bit",       "priority": 6},
    "lossless":  {"label": "无损",       "description": "FLAC",            "format": "FLAC",             "priority": 7},
    "exhigh":    {"label": "极高",       "description": "320kbps",         "format": "MP3/AAC",          "priority": 8},
    "standard":  {"label": "标准",       "description": "128kbps",         "format": "MP3",              "priority": 9},
}


QUALITY_PRIORITY = [q[0] for q in sorted(QUALITY_DEFS.items(), key=lambda x: x[1]['priority'])]


def get_quality_label(quality: str) -> str:
    return QUALITY_DEFS.get(quality, {}).get('label', quality)


def get_quality_description(quality: str) -> str:
    return QUALITY_DEFS.get(quality, {}).get('description', '')


def get_quality_format(quality: str) -> str:
    return QUALITY_DEFS.get(quality, {}).get('format', 'mp3')


def get_quality_display(quality: str, file_ext: str = '') -> Dict[str, str]:
    """获取前端展示字段 {name, format, file_ext}"""
    cfg = QUALITY_DEFS.get(quality) or QUALITY_DEFS.get('standard', {})
    ext = file_ext.lstrip('.').lower() if file_ext else cfg.get('format', 'mp3').split('/')[0].lower()
    return {
        'name': cfg.get('label', quality),
        'format': cfg.get('description', ''),
        'file_ext': ext,
    }


def get_all_qualities() -> list:
    """返回前端 /config 需要的 qualities 列表"""
    return [
        {
            'value': q,
            'label': cfg['label'],
            'description': cfg['description'],
            'priority': cfg['priority'],
            'format': cfg['format'],
        }
        for q, cfg in sorted(QUALITY_DEFS.items(), key=lambda x: x[1]['priority'])
    ]


def is_valid_quality(quality: str) -> bool:
    return quality in QUALITY_DEFS


def get_quality_priority(quality: str) -> int:
    try:
        return QUALITY_PRIORITY.index(quality)
    except ValueError:
        return len(QUALITY_PRIORITY)


def get_qualities_to_try(quality: str) -> list:
    try:
        start_idx = QUALITY_PRIORITY.index(quality)
        return QUALITY_PRIORITY[start_idx:]
    except ValueError:
        return [quality] + QUALITY_PRIORITY


def get_default_quality() -> str:
    return "lossless"


# 统一音质优先级（从高到低，用于 bestQuality 匹配）
_UNIFIED_QUALITY_PRIORITY = [
    "jymaster", "jysurround", "jyeffect", "hires", "lossless", "dolby", "sky", "exhigh", "standard"
]


def match_quality(quality_map: dict, requested: str = 'lossless') -> str:
    """根据用户请求的音质，在 quality_map 中匹配最佳可用音质"""
    if not quality_map:
        return ''
    if requested in quality_map:
        return requested
    try:
        start = _UNIFIED_QUALITY_PRIORITY.index(requested)
    except ValueError:
        start = len(_UNIFIED_QUALITY_PRIORITY)
    for qk in _UNIFIED_QUALITY_PRIORITY[start:]:
        if qk in quality_map:
            return qk
    for qk in _UNIFIED_QUALITY_PRIORITY:
        if qk in quality_map:
            return qk
    return next(iter(quality_map), '')


# ===== CONFIG =====
"""统一配置加载工具

所有环境变量集中在项目根 config.json，端口解析等被前后端共享。

优先级：环境变量 > config.json > 默认值
"""
import json
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# 候选 config.json 路径（按优先级）
# utils.py 位于 backend/，parent.parent = 项目根
_CONFIG_CANDIDATES = [
    Path('/app/config.json'),                                          # Docker 部署
    Path(__file__).resolve().parent.parent / 'config.json',           # 本地开发（backend/../config.json）
]


def find_config_path() -> Optional[Path]:
    """查找 config.json 实际位置"""
    for p in _CONFIG_CANDIDATES:
        if p.is_file():
            return p
    return None


def load_config() -> dict:
    """读取 config.json 全部内容；失败返回空 dict"""
    cfg_path = find_config_path()
    if not cfg_path:
        return {}
    try:
        with cfg_path.open(encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"读取 config.json 失败 ({cfg_path}): {e}")
        return {}


def resolve_port(mode: str = 'prod', default: Optional[int] = None) -> int:
    """解析后端服务端口

    Args:
        mode: 'dev' 用 devBackendPort（Flask dev server），'prod' 用 prodBackendPort（gunicorn / Docker）
        default: 兜底端口；dev 默认 5005，prod 默认 6005

    优先级：环境变量 PORT / BACKEND_PORT > config.json:backend.{mode}BackendPort > default
    """
    if default is None:
        default = 5005 if mode == 'dev' else 6005

    env_port = os.environ.get('PORT') or os.environ.get('BACKEND_PORT')
    if env_port:
        return int(env_port)

    cfg = load_config().get('backend', {})
    key = 'devBackendPort' if mode == 'dev' else 'prodBackendPort'
    if p := cfg.get(key):
        return int(p)

    return default


# ===== LOGGING CONFIG =====
"""统一日志配置

日志同时输出到：
  1. stderr（容器标准输出，docker logs 可看）
  2. 文件 logs/wan-music.log（持久化，可用 `docker exec` 进容器查看）

按大小自动轮转：单文件最大 10 MB，保留 5 个备份。
"""
import sys
from logging.handlers import RotatingFileHandler

# 日志目录：utils.py 位于 backend/，logs/ 与其同级
LOG_DIR = Path(__file__).resolve().parent / 'logs'
LOG_FILE = LOG_DIR / 'wan-music.log'

# 格式
CONSOLE_FORMAT = '%(asctime)s - %(levelname)-5s - %(name)s - %(message)s'
FILE_FORMAT = '%(asctime)s - %(levelname)-5s - %(name)s - %(message)s'

# 轮转参数
MAX_BYTES = 10 * 1024 * 1024  # 10 MB
BACKUP_COUNT = 5


def setup_logging(level: int = logging.INFO) -> None:
    """初始化日志：清掉已存在的 handler，统一接管所有 logger。"""
    # 1. 确保日志目录存在
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    # 2. 根 logger
    root = logging.getLogger()
    root.setLevel(level)
    # 清掉已配置的 handler（避免重复输出）
    for h in list(root.handlers):
        root.removeHandler(h)

    # 3. 控制台 handler（stderr）
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(level)
    console.setFormatter(logging.Formatter(CONSOLE_FORMAT, datefmt='%Y-%m-%d %H:%M:%S'))
    root.addHandler(console)

    # 4. 文件 handler（滚动）
    try:
        file_handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=MAX_BYTES,
            backupCount=BACKUP_COUNT,
            encoding='utf-8',
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(logging.Formatter(FILE_FORMAT, datefmt='%Y-%m-%d %H:%M:%S'))
        root.addHandler(file_handler)
    except OSError as e:
        # 文件日志不可用时退化为只输出到 stderr，不阻塞启动
        logging.getLogger(__name__).warning(f'文件日志初始化失败 ({LOG_FILE}): {e}')

    # 5. 静默一些过吵的第三方 logger
    logging.getLogger('urllib3').setLevel(logging.WARNING)
    logging.getLogger('requests').setLevel(logging.WARNING)
    # werkzeug 自带 access log 与 __main__.after_request 双行重复，静默 werkzeug
    logging.getLogger('werkzeug').setLevel(logging.WARNING)

    # 6. clients 子系统开启 DEBUG（缓存命中/源排序等内部细节）
    clients_logger = logging.getLogger('clients')
    clients_logger.setLevel(logging.DEBUG)
    clients_logger.propagate = False
    clients_ch = logging.StreamHandler(sys.stderr)
    clients_ch.setLevel(logging.DEBUG)
    clients_ch.setFormatter(logging.Formatter(CONSOLE_FORMAT, datefmt='%Y-%m-%d %H:%M:%S'))
    clients_logger.addHandler(clients_ch)


# ===== URL PARSER =====
"""URL 解析工具

集中处理各平台音乐/歌单/专辑链接的解析，提取 ID 和识别平台。
"""
import re
from typing import Dict, Optional, Tuple

# 各平台 URL 匹配模式
URL_PATTERNS = {
    'netease': {
        'music': [
            r'https?://music\.163\.com/song\?id=(\d+)',
            r'https?://y\.music\.163\.com/m/song/(\d+)',
            r'https?://y\.music\.163\.com/m/song\?id=(\d+)',
            r'https?://music\.163\.com/#/song\?id=(\d+)',
        ],
        'playlist': [
            r'https?://music\.163\.com/playlist\?id=(\d+)',
            r'https?://y\.music\.163\.com/m/playlist\?id=(\d+)',
            r'https?://y\.music\.163\.com/m/playlist/(\d+)',
            r'https?://music\.163\.com/#/playlist\?id=(\d+)',
            r'https?://music\.163\.com/discover/toplist\?id=(\d+)',
        ],
        'album': [
            r'https?://music\.163\.com/album\?id=(\d+)',
            r'https?://music\.163\.com/album/(\d+)',
            r'https?://y\.music\.163\.com/m/album\?id=(\d+)',
            r'https?://music\.163\.com/#/album\?id=(\d+)',
            r'https?://music\.163\.com/#/album/(\d+)',
        ],
        'short': r'https?://163cn\.tv/([a-zA-Z0-9]+)',
    },
    'qq': {
        'music': [
            r'https?://y\.qq\.com/n/ryqq/songDetail/([a-zA-Z0-9]+)',
            r'https?://i\.y\.qq\.com/n2/m/share/details/song\.html\?.*songid=(\d+)',
            r'https?://c\.y\.qq\.com/base/cgi-bin/u\.cgi\?.*url=.*songDetail/([a-zA-Z0-9]+)',
        ],
        'playlist': [
            r'https?://y\.qq\.com/n/ryqq/playlist/(\d+)',
            r'https?://i\.y\.qq\.com/n2/m/share/details/taoge\.html\?.*id=(\d+)',
        ],
    },
}


def _extract_url(text: str) -> str:
    """从文本中提取 URL"""
    if not text:
        return text or ''
    match = re.search(r'(https?://[^\s"<>]+)', text)
    return match.group(0) if match else text


def parse_url(text: str) -> Optional[Dict[str, str]]:
    """
    解析 URL，识别平台、类型和资源 ID

    Args:
        text: 原始文本（可以是 URL 或包含 URL 的文本）

    Returns:
        {
            'platform': 'netease' | 'qq' | 'kugou' | 'kuwo',
            'type': 'music' | 'playlist' | 'album',
            'id': '资源 ID'
        } 或 None（如果无法识别）
    """
    if not text:
        return None
    url = _extract_url(str(text))
    if not url or not url.startswith('http'):
        return None

    for platform, type_patterns in URL_PATTERNS.items():
        for resource_type, patterns in type_patterns.items():
            if not isinstance(patterns, list):
                continue
            for pattern in patterns:
                match = re.search(pattern, url)
                if match:
                    return {
                        'platform': platform,
                        'type': resource_type,
                        'id': match.group(1)
                    }
    return None


# ===== FILENAME =====
"""文件名处理工具

提供文件名清理、构建、规范化等功能
"""
import unicodedata
from typing import Optional


# 多个歌手之间的分隔符（被错误使用的）
ARTIST_SEPARATORS = [',', '，', ';', '；', '&', '\\', '、', '|', '_']
CORRECT_SEPARATOR = '/'


def normalize_artist_name(artist: Optional[str]) -> str:
    """统一多歌手的拼接格式为 /"""
    if not artist:
        return artist or ''

    for sep in [',', '，', ';', '；', '&', '\\', '、', '|']:
        pattern = r'\s*' + re.escape(sep) + r'\s*'
        artist = re.sub(pattern, lambda m, s=sep: s, artist)

    for sep in ARTIST_SEPARATORS:
        artist = artist.replace(sep, CORRECT_SEPARATOR)

    artist = re.sub(r'/+', '/', artist)
    return artist.strip().strip(CORRECT_SEPARATOR)


_INVALID_FILENAME_CHARS = r'[<>:"/\\|?*\x00-\x1f]'
_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
}


def sanitize_filename(name: str, max_length: int = 200) -> str:
    """清理文件名中的非法字符（跨平台兼容）"""
    if not name:
        return 'untitled'

    name = re.sub(_INVALID_FILENAME_CHARS, '_', name)
    name = ''.join(c for c in name if unicodedata.category(c)[0] != 'C' or c in (' ',))
    name = name.strip().strip('.')

    base_name = name.split('.')[0].upper()
    if base_name in _RESERVED_NAMES:
        name = '_' + name

    if len(name) > max_length:
        if '.' in name:
            base, ext = name.rsplit('.', 1)
            base = base[:max_length - len(ext) - 1]
            name = f'{base}.{ext}'
        else:
            name = name[:max_length]

    return name or 'untitled'


def build_filename(artist: str, name: str, extension: str, filename_format: str = 'song-artist') -> str:
    """根据文件命名格式构造文件名"""
    artist = normalize_artist_name(artist)
    if filename_format != 'song':
        name = normalize_artist_name(name)

    if filename_format == 'artist-song':
        return f"{artist} - {name}{extension}" if artist else f"{name}{extension}"
    elif filename_format == 'song':
        return f"{name}{extension}"
    else:  # 'song-artist'
        return f"{name} - {artist}{extension}" if artist else f"{name}{extension}"


# ===== AUDIO UTILS =====
"""音频工具函数

提供音频文件类型检测、比特率检测、封面下载等功能
"""
import io
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

COVER_SIZE_LIMIT = 500 * 1024

AUDIO_SIGNATURES = [
    (b'ID3', 'mp3'),
    (b'\xff\xfb', 'mp3'),
    (b'\xff\xf3', 'mp3'),
    (b'\xff\xf2', 'mp3'),
    (b'fLaC', 'flac'),
    (b'\x00\x00\x00', 'mp4'),
    (b'OggS', 'ogg'),
    (b'RIFF', 'wav'),
]

MP3_BITRATES_V2_L3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]


def get_extension(url: str, fallback: str = '.mp3') -> str:
    """从 URL 中提取文件扩展名"""
    path = urlparse(url).path
    if '.' in path:
        ext = '.' + path.rsplit('.', 1)[-1].lower()
        if ext in ('.mp3', '.flac', '.m4a', '.mp4', '.ogg', '.wav', '.opus'):
            return ext
    return fallback if fallback.startswith('.') else '.' + fallback


def detect_audio_type(file_path: str) -> Optional[str]:
    """通过 magic bytes 检测音频文件真实类型"""
    try:
        with open(file_path, 'rb') as f:
            header = f.read(16)

        for sig, ext in AUDIO_SIGNATURES:
            if header.startswith(sig):
                if ext == 'mp4':
                    f.seek(4)
                    box_size = int.from_bytes(f.read(4), 'big')
                    f.seek(box_size)
                    if f.read(4) == b'ftyp':
                        return ext
                else:
                    return ext
    except Exception as e:
        logger.debug(f"检测音频类型失败: {e}")
    return None


def _sips_resize(input_path: str, output_path: str, max_dim: int, quality: int) -> bool:
    """调用 sips 缩放图片（macOS 系统工具）"""
    try:
        cmd = [
            'sips',
            '-s', 'format', 'jpeg',
            '-s', 'formatOptions', str(quality),
            '--resampleHeightWidthMax', str(max_dim),
            input_path,
            '--out', output_path,
        ]
        result = subprocess.run(cmd, capture_output=True, timeout=30)
        return result.returncode == 0 and os.path.exists(output_path)
    except Exception as e:
        logger.debug(f"sips 失败: {e}")
        return False


def compress_cover(raw_bytes: bytes, max_size: int = COVER_SIZE_LIMIT) -> bytes:
    """压缩图片到指定体积以下（默认 500K）"""
    import os as _os
    if not raw_bytes or len(raw_bytes) <= max_size:
        return raw_bytes

    tmpdir = tempfile.mkdtemp(prefix='cover_')
    try:
        input_path = os.path.join(tmpdir, 'input')
        with open(input_path, 'wb') as f:
            f.write(raw_bytes)

        for max_dim, qualities in [
            (1400, (85, 75, 65, 55, 45, 35, 25)),
            (1200, (85, 75, 65, 55, 45, 35)),
            (1000, (85, 75, 65, 55, 45, 35)),
            (800,  (85, 75, 65, 55, 45, 35)),
            (600,  (85, 75, 65, 55, 45, 35)),
            (500,  (85, 75, 65, 55, 45, 35, 25, 20)),
        ]:
            for quality in qualities:
                output_path = os.path.join(tmpdir, f'out_{max_dim}_{quality}.jpg')
                if not _sips_resize(input_path, output_path, max_dim, quality):
                    continue
                size = os.path.getsize(output_path)
                if size <= max_size:
                    with open(output_path, 'rb') as f:
                        return f.read()
                try:
                    os.remove(output_path)
                except OSError:
                    pass
        return b''
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def download_cover(cover_url: str, max_size: int = COVER_SIZE_LIMIT) -> Optional[bytes]:
    """下载封面图片，自动压缩到 500K 以下"""
    if not cover_url:
        return None
    try:
        download_limit = 10 * 1024 * 1024
        resp = requests.get(cover_url, timeout=15, stream=True, headers={'User-Agent': 'Mozilla/5.0'})
        resp.raise_for_status()
        content = b''
        for chunk in resp.iter_content(chunk_size=8192):
            content += chunk
            if len(content) > download_limit:
                logger.warning(f"封面图片超过下载上限 ({download_limit} bytes)")
                return None

        if len(content) <= max_size:
            return content

        compressed = compress_cover(content, max_size)
        if compressed:
            logger.debug(f"封面压缩 {len(content)} -> {len(compressed)} bytes")
            return compressed

        logger.warning(f"封面压缩失败，返回原图 ({len(content)} bytes)")
        return content
    except Exception as e:
        logger.warning(f"下载封面失败: {e}")
        return None


def safe_remove(path: str) -> bool:
    """安全删除文件（忽略错误）"""
    import os as _os
    try:
        if _os.path.exists(path):
            _os.remove(path)
        return True
    except Exception:
        return False


# ===== METADATA =====
"""音频元数据写入工具

支持 MP3 (ID3), FLAC (Vorbis), M4A (iTunes) 三种格式
"""
import logging

import mutagen.mp4
from mutagen.flac import FLAC, Picture
from mutagen.id3 import ID3, TIT2, TPE1, TALB, USLT, APIC, TXXX, error as ID3Error
from mutagen.mp4 import MP4, MP4Cover


def write_metadata(
    file_path: str,
    extension: str,
    name: str,
    artist: str,
    album: str,
    lyric: str = '',
    cover_url: str = '',
    platform: str = '',
    song_id: str = '',
) -> bool:
    """给音频文件写入 metadata（mp3/flac/m4a），支持封面图片"""
    artist = normalize_artist_name(artist)

    try:
        cover_data = download_cover(cover_url) if cover_url else None
    except Exception as e:
        logger.warning(f"下载封面失败: {e}")
        cover_data = None

    try:
        if extension == '.mp3':
            _write_mp3(file_path, name, artist, album, lyric, cover_data, platform, song_id)
        elif extension == '.flac':
            _write_flac(file_path, name, artist, album, lyric, cover_data, platform, song_id)
        elif extension in ('.m4a', '.mp4'):
            _write_m4a(file_path, name, artist, album, lyric, cover_data, platform, song_id)
        else:
            logger.warning(f"不支持的音频格式: {extension}")
            return False
        return True
    except Exception as e:
        logger.warning(f"写入 metadata 失败 ({extension}): {e}")
        return False


def _write_mp3(file_path, name, artist, album, lyric, cover_data, platform, song_id):
    """写入 MP3 (ID3) 标签"""
    try:
        audio = ID3(file_path)
    except ID3Error:
        audio = ID3()

    audio.delall('TIT2')
    audio.delall('TPE1')
    audio.delall('TALB')
    audio.delall('USLT')
    audio.delall('APIC')
    audio.delall('TXXX:PLATFORM')
    audio.delall('TXXX:SONG_ID')

    if name: audio.add(TIT2(encoding=3, text=[name]))
    if artist: audio.add(TPE1(encoding=3, text=[artist]))
    if album: audio.add(TALB(encoding=3, text=[album]))
    if lyric: audio.add(USLT(encoding=3, lang='chi', desc='', text=lyric))
    if cover_data:
        audio.add(APIC(encoding=3, mime='image/jpeg', type=3, desc='Cover', data=cover_data))
    if platform: audio.add(TXXX(encoding=3, desc='PLATFORM', text=[str(platform)]))
    if song_id: audio.add(TXXX(encoding=3, desc='SONG_ID', text=[str(song_id)]))

    audio.save(file_path)


def _write_flac(file_path, name, artist, album, lyric, cover_data, platform, song_id):
    """写入 FLAC (Vorbis Comment) 标签"""
    audio = FLAC(file_path)
    audio['title'] = name
    audio['artist'] = artist
    audio['album'] = album

    lyrics_keys = [k for k in audio.keys() if k.lower() in ('lyrics', 'lyric')]
    for k in lyrics_keys:
        del audio[k]

    if lyric:
        audio['lyrics'] = lyric

    if 'PLATFORM' in audio:
        del audio['PLATFORM']
    if 'SONG_ID' in audio:
        del audio['SONG_ID']

    if platform:
        audio['PLATFORM'] = str(platform)
    if song_id:
        audio['SONG_ID'] = str(song_id)

    if cover_data:
        audio.clear_pictures()
        picture = Picture()
        picture.data = cover_data
        picture.type = 3
        picture.mime = 'image/jpeg'
        picture.desc = 'Cover'
        audio.add_picture(picture)

    audio.save()


def _write_m4a(file_path, name, artist, album, lyric, cover_data, platform, song_id):
    """写入 M4A/MP4 (iTunes) 标签"""
    audio = MP4(file_path)
    audio['\xa9nam'] = [name]
    audio['\xa9ART'] = [artist]
    audio['\xa9alb'] = [album]
    if lyric:
        audio['\xa9lyr'] = [lyric]

    if platform:
        platform_key = '----:com.apple.iTunes:PLATFORM'
        if platform_key in audio:
            del audio[platform_key]
        audio[platform_key] = [
            mutagen.mp4.MP4FreeForm(str(platform).encode('utf-8'))
        ]

    if song_id:
        song_id_key = '----:com.apple.iTunes:SONG_ID'
        if song_id_key in audio:
            del audio[song_id_key]
        audio[song_id_key] = [
            mutagen.mp4.MP4FreeForm(str(song_id).encode('utf-8'))
        ]

    if cover_data:
        audio['covr'] = [MP4Cover(cover_data, MP4Cover.FORMAT_JPEG)]

    audio.save()
