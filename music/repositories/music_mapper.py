"""music 表行数据 → 字典（各 Repository 共用的输出字段，避免重复实现）。

约定：
    - 字典 key 保持下划线命名（song_name / is_like / is_favorite ...），最终由 ResultUtil 统一转驼峰；
    - 只下发 MUSIC_COLUMNS 里的列，play_url（网络播放地址）不下发（会员掩码 B 方案）；
    - ORM 对象（MusicModel）与原生 SQL 的 Row/Mapping 都适用：Row 按列名取，ORM 对象按属性取。
"""
from typing import Any, Dict

# music 表下发的列（与旧 MusicRepository._music_to_dict 完全一致）
MUSIC_COLUMNS = (
    "id",
    "album_id",
    "song_name",
    "author_name",
    "author_id",
    "album_name",
    "version",
    "language",
    "publish_date",
    "wide_audio_id",
    "is_publish",
    "big_pack_id",
    "final_id",
    "audio_id",
    "similar_audio_id",
    "is_hot",
    "album_audio_id",
    "audio_group_id",
    "cover",
    "local_play_url",
    "source_name",
    "source_url",
    "create_time",
    "update_time",
    "label",
    "lyrics",
    "need_vip",
    "price",
    "duration",
    "local_preview_url",
)


def music_to_dict(music: Any) -> Dict[str, Any]:
    """MusicModel 对象或原生 SQL 的 Row/Mapping → 字典（只取 MUSIC_COLUMNS 里的列）。

    price 是 MySQL DECIMAL(10,2)，这里统一转成两位小数的字符串（如 "0.00" / "3.50"）返回给前端：
    JSON 数字无法保留末尾的 0（3.00 会被前端当整型 3），字符串才能带小数点；
    0=不单卖，need_vip=1 且 price>0 才允许单曲购买。
    """
    if hasattr(music, "keys"):
        keys = music.keys()
        result = {k: music[k] for k in MUSIC_COLUMNS if k in keys}
    else:
        result = {k: getattr(music, k, None) for k in MUSIC_COLUMNS}
    price = result.get("price")
    if price is not None:
        # 统一返回两位小数字符串（如 "3.50"）：JSON 数字 3.00 前端会被当成 3（看起来像整型），
        # 字符串能保留小数点；前端展示直接显示，需要计算时 Number(price)
        try:
            result["price"] = f"{float(price):.2f}"
        except (TypeError, ValueError):
            result["price"] = None
    return result


def music_row_to_dict(row: Any) -> Dict[str, Any]:
    """原生 SQL 的 Row/Mapping → 字典（music_to_dict 的别名，语义更明确，供多表查询使用）。"""
    return music_to_dict(row)
