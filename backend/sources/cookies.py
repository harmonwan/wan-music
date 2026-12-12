"""cookie 加载公共模块（网易云用户 cookie，Netscape 或 k=v; 格式）"""
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_COOKIE_CANDIDATES = [
    Path(__file__).resolve().parent / 'cookie' / 'netease_cookie.txt',
    Path('/app/cookie/netease_cookie.txt'),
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
                logger.info(f'[cookies] 加载 {p}（{len(cookies)} 个字段）')
                return cookies
        except Exception as e:
            logger.warning(f'[cookies] 加载失败 {p}: {e}')
    logger.warning('[cookies] 未找到网易云 cookie 文件')
    return {}


def cookie_header(cookies: dict) -> dict:
    """把 cookie dict 转成 requests 的 Cookie header（供网易云公开 API 提权）"""
    if not cookies:
        return {}
    return {'Cookie': '; '.join(f'{k}={v}' for k, v in cookies.items())}
