"""音乐查询 SQL 的统一拼装（agent 的 NL2SQL 执行 + music 智能搜索共用）。

大模型生成的 sql_condition 只描述 WHERE 部分，表名固定是 music，且可能引用
music_like / music_favorite_list（收藏、点赞）—— 所以这里统一补上 JOIN，
避免「提示词让模型引用 music_like，但执行 SQL 里没有 JOIN」这类问题。

约定：
- :keyword 由调用方传入 %关键词%
- :user_id 传当前用户ID（收藏/点赞状态）
- :limit / :offset 用于分页
"""
from typing import Optional

from common.services.llm_service import normalize_condition

# 统一 FROM + JOIN：
#   music_like            有 user_id，直接关联
#   music_favorite_list   没有 user_id（只有 favorite_id），用户归属在 music_favorite_directory 上
#   music_play_stat       播放量，用于排序
MUSIC_FROM_JOINS = """
    FROM music
    LEFT JOIN music_like ml ON ml.music_id = music.id AND ml.user_id = :user_id
    LEFT JOIN music_favorite_list mfl ON mfl.music_id = music.id
    LEFT JOIN music_favorite_directory mfd ON mfd.id = mfl.favorite_id AND mfd.user_id = :user_id
    LEFT JOIN music_play_stat ps ON ps.music_id = music.id
"""

# 排序：播放量降序 → 上架时间升序 → music.id 升序兜底。
# 最后这个 id 很关键：前两个键并列时（大量歌曲 play_count 都是 0），
# 没有唯一兜底键 MySQL 翻页会出现「第 1 页和第 2 页重复 / 漏数据」。
MUSIC_ORDER_BY = "ORDER BY IFNULL(ps.play_count, 0) DESC, music.create_time ASC, music.id ASC"


def build_where(condition: Optional[str]) -> str:
    """归一化 WHERE 条件；空条件退化成 1=1。"""
    cond = normalize_condition(condition)
    return cond if cond else "1=1"


def build_music_base_sql(condition: Optional[str]) -> str:
    """完整 SQL（SELECT + JOIN + WHERE + ORDER，**不含 LIMIT**）。

    这份 SQL 会随 sql_condition 一起写进 music_search_sql.full_sql，
    方便在库里直接看到当时拼装出的完整语句；分页时在它后面追加 LIMIT/OFFSET。
    """
    # 逐行拼接（不带缩进/前导换行），与 Spring 的 MusicSmartSqlBuilder.baseSql 文本完全一致，
    # 这样两端写进 music_search_sql.full_sql 的内容是同一份文本
    return "\n".join([
        "SELECT DISTINCT music.id AS id, IFNULL(ps.play_count, 0) AS play_count,",
        "       music.create_time AS create_time",
        "FROM music",
        "LEFT JOIN music_like ml ON ml.music_id = music.id AND ml.user_id = :user_id",
        "LEFT JOIN music_favorite_list mfl ON mfl.music_id = music.id",
        "LEFT JOIN music_favorite_directory mfd ON mfd.id = mfl.favorite_id AND mfd.user_id = :user_id",
        "LEFT JOIN music_play_stat ps ON ps.music_id = music.id",
        "WHERE " + build_where(condition),
        "ORDER BY IFNULL(ps.play_count, 0) DESC, music.create_time ASC, music.id ASC",
    ])


def build_music_page_sql(condition: Optional[str]) -> str:
    """分页取当页音乐 id（DISTINCT 防止 JOIN 造成重复行）。"""
    return build_music_base_sql(condition) + " LIMIT :limit OFFSET :offset"


def build_music_count_sql(condition: Optional[str]) -> str:
    """统计满足条件的音乐总数。"""
    return f"""
        SELECT COUNT(DISTINCT music.id) AS total
        {MUSIC_FROM_JOINS}
        WHERE {build_where(condition)}
    """


def build_music_select_sql(condition: Optional[str], limit_only: bool = True) -> str:
    """agent 侧使用的简洁查询（字段带驼峰别名，结果可直接当 dict 用）。"""
    limit_clause = "LIMIT :limit"
    return f"""
        SELECT DISTINCT
            music.id, music.song_name AS songName, music.author_name AS authorName,
            music.album_name AS albumName, music.cover, music.play_url AS playUrl, music.label,
            music.duration AS duration, music.need_vip AS need_vip,
            music.local_play_url AS local_play_url,
            music.local_preview_url AS local_preview_url,
            (CASE WHEN ml.music_id IS NOT NULL THEN 1 ELSE 0 END) AS is_like,
            (CASE WHEN mfd.id IS NOT NULL THEN 1 ELSE 0 END) AS is_favorite,
            music.create_time AS createTime,
            IFNULL(ps.play_count, 0) AS playCount
        {MUSIC_FROM_JOINS}
        WHERE {build_where(condition)}
        {MUSIC_ORDER_BY}
        {limit_clause}
    """
