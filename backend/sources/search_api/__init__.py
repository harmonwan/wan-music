"""公开 API 搜索模块（网易云 cloudsearch/pc + QQ musicu.fcg）

搜索/歌单/详情/歌词全部直连官方公开接口，结果统一标准化，
native raw dict 交由上层写入 song_info_cache 供取 URL 阶段复用。
"""
from . import netease, qq

__all__ = ['netease', 'qq']
