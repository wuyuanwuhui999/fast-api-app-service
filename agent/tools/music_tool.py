"""ReAct 音乐工具（langchain 原生 @tool，一次请求构造一次，userId 由服务端绑定）。

工具清单（7 个，与 Spring 侧 AgentMusicTool 的 @Tool 方法一一对应）：
    1. queryMusic(keyword, limit)                      按关键词模糊查歌（歌名/歌手/专辑/标签/分类）
    2. searchMusicBySqlCondition(sqlCondition, keyword) 用 SQL WHERE 条件精确查歌（走只读白名单校验）
    3. createFavoriteDirectory(name)                   创建收藏夹
    4. addMusicToFavorite(favoriteName?, songName?, authorName?, albumName?, musicIds?)  把歌加进收藏夹
    5. deleteFavoriteDirectory(name)                   删除收藏夹（连歌一起删）
    6. renameFavoriteDirectory(oldName, newName)       重命名收藏夹
    7. shareMusicToCircle(songName?, authorName?, musicIds?, content?, permission?)       把歌分享到音乐圈

文件里分两块：
    - 文件顶部：收藏夹 / 音乐圈 / 歌曲查询的写库实现（保留的是原 execute_tool 的实现与话术）
    - build_music_tools()：把上面 7 个操作用 @tool 包成给大模型看的工具（参数 schema + 上下文 + 话术）

工具间数据传递：上一批歌曲 id / 上一步收藏夹名记在 ReActContext，工具参数可省略（模型不用复述 id）。
会员相关工具（查套餐 / 下单 / 支付）在同目录 pay_tool.py。
"""
import logging
from typing import Any, Dict, List, Optional

from langchain_core.tools import tool
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from agent.graph.react_context import ReActContext

logger = logging.getLogger("agent")

# 一屏内的一次性操作最多涉及多少首歌（避免一条指令往收藏夹塞几百首）
MAX_SONGS = 50


# ==================== 收藏夹 / 歌曲解析 ====================

def _find_directory_id(db: Session, user_id: str, name: str) -> Optional[int]:
    """按「用户 + 收藏夹名称」查收藏夹 id（用户只说名称，id 由服务端解析）"""
    row = db.execute(
        text("SELECT id FROM music_favorite_directory WHERE user_id = :user_id AND name = :name LIMIT 1"),
        {"user_id": user_id, "name": name},
    ).first()
    return int(row[0]) if row else None


def _find_music(db: Session, song_name: Optional[str] = None, author_name: Optional[str] = None,
                album_name: Optional[str] = None, music_ids: Optional[List[int]] = None,
                limit: int = MAX_SONGS) -> List[Dict[str, Any]]:
    """按 id 或名称条件找歌曲：优先 musicIds，其次 songName/authorName/albumName 模糊匹配"""
    if music_ids:
        ids = list(music_ids)[:limit]
        placeholders = ", ".join(f":id{i}" for i in range(len(ids)))
        rows = db.execute(
            text(f"SELECT id, song_name AS songName, author_name AS authorName FROM music "
                 f"WHERE id IN ({placeholders}) LIMIT :limit"),
            {**{f"id{i}": v for i, v in enumerate(ids)}, "limit": limit},
        ).mappings().all()
        return [dict(row) for row in rows]

    if not any([song_name, author_name, album_name]):
        return []
    conditions: List[str] = ["1=1"]
    values: Dict[str, Any] = {"limit": limit}
    if song_name:
        conditions.append("song_name LIKE :song_name")
        values["song_name"] = f"%{song_name}%"
    if author_name:
        conditions.append("author_name LIKE :author_name")
        values["author_name"] = f"%{author_name}%"
    if album_name:
        conditions.append("album_name LIKE :album_name")
        values["album_name"] = f"%{album_name}%"
    rows = db.execute(
        text(f"SELECT id, song_name AS songName, author_name AS authorName FROM music "
             f"WHERE {' AND '.join(conditions)} LIMIT :limit"),
        values,
    ).mappings().all()
    return [dict(row) for row in rows]


def _describe_songs(songs: List[Dict[str, Any]], max_show: int = 3) -> str:
    shown = "、".join(f"{s.get('authorName') or ''}《{s.get('songName') or ''}》" for s in songs[:max_show])
    return shown + (f" 等 {len(songs)} 首" if len(songs) > max_show else "")


# ==================== 收藏夹 / 音乐圈写库实现 ====================

def _create_favorite_directory(db: Session, user_id: str, name: str) -> str:
    """创建收藏夹（同名已存在时提示，不重复创建）"""
    name = (name or "").strip()
    if not name:
        return "请告诉我要创建的收藏夹名称。"
    if _find_directory_id(db, user_id, name):
        return f"你已经有一个叫「{name}」的收藏夹了，不需要重复创建。"
    db.execute(
        text("INSERT INTO music_favorite_directory(name, user_id, create_time, update_time) "
             "VALUES (:name, :user_id, NOW(), NOW())"),
        {"name": name, "user_id": user_id},
    )
    db.commit()
    logger.info(f"[agent-music-tool] 创建收藏夹成功: user_id={user_id}, name={name}")
    return f"已为你创建收藏夹「{name}」。"


def _delete_favorite_directory(db: Session, user_id: str, name: str) -> str:
    """删除收藏夹（music_favorite_list.favorite_id 外键 ON DELETE CASCADE 级联删歌）"""
    name = (name or "").strip()
    if not name:
        return "请告诉我要删除的收藏夹名称。"
    favorite_id = _find_directory_id(db, user_id, name)
    if not favorite_id:
        return f"没有找到名为「{name}」的收藏夹。"
    row = db.execute(
        text("SELECT COUNT(*) FROM music_favorite_list WHERE favorite_id = :favorite_id"),
        {"favorite_id": favorite_id},
    ).scalar()
    db.execute(
        text("DELETE FROM music_favorite_directory WHERE id = :favorite_id AND user_id = :user_id"),
        {"favorite_id": favorite_id, "user_id": user_id},
    )
    db.commit()
    logger.info(f"[agent-music-tool] 删除收藏夹成功: user_id={user_id}, name={name}, 关联歌曲={row}")
    return f"已删除收藏夹「{name}」，连同其中的 {row or 0} 首歌曲。"


def _rename_favorite_directory(db: Session, user_id: str, old_name: str, new_name: str) -> str:
    """重命名收藏夹"""
    old_name = (old_name or "").strip()
    new_name = (new_name or "").strip()
    if not old_name or not new_name:
        return "请告诉我原收藏夹名称和要改成的新名称。"
    favorite_id = _find_directory_id(db, user_id, old_name)
    if not favorite_id:
        return f"没有找到名为「{old_name}」的收藏夹。"
    if _find_directory_id(db, user_id, new_name):
        return f"你已经有一个叫「{new_name}」的收藏夹了，换一个名称吧。"
    db.execute(
        text("UPDATE music_favorite_directory SET name = :new_name, update_time = NOW() "
             "WHERE id = :favorite_id AND user_id = :user_id"),
        {"new_name": new_name, "favorite_id": favorite_id, "user_id": user_id},
    )
    db.commit()
    logger.info(f"[agent-music-tool] 重命名收藏夹成功: user_id={user_id}, {old_name} -> {new_name}")
    return f"已把收藏夹「{old_name}」重命名为「{new_name}」。"


def _add_music_to_favorite(db: Session, user_id: str, favorite_name: str,
                           song_name: Optional[str] = None, author_name: Optional[str] = None,
                           album_name: Optional[str] = None,
                           music_ids: Optional[List[int]] = None) -> str:
    """把歌曲加入收藏夹（已在该收藏夹里的跳过：music_favorite_list 无唯一约束，这里显式判重）"""
    favorite_name = (favorite_name or "").strip()
    if not favorite_name:
        return "请告诉我要添加到哪个收藏夹。"
    favorite_id = _find_directory_id(db, user_id, favorite_name)
    if not favorite_id:
        return f"没有找到名为「{favorite_name}」的收藏夹，你可以先让我创建它。"

    songs = _find_music(db, song_name, author_name, album_name, music_ids)
    if not songs:
        return f"没有找到符合条件「{favorite_name}」要收藏的歌曲，请告诉我歌曲名或歌手名。"

    added = 0
    for song in songs:
        exists = db.execute(
            text("SELECT COUNT(*) FROM music_favorite_list WHERE favorite_id = :favorite_id AND music_id = :music_id"),
            {"favorite_id": favorite_id, "music_id": song["id"]},
        ).scalar()
        if exists:
            continue
        db.execute(
            text("INSERT INTO music_favorite_list(music_id, favorite_id, create_time, update_time) "
                 "VALUES (:music_id, :favorite_id, NOW(), NOW())"),
            {"music_id": song["id"], "favorite_id": favorite_id},
        )
        added += 1
    db.commit()
    logger.info(f"[agent-music-tool] 添加收藏成功: user_id={user_id}, favorite={favorite_name}, 新增={added}/{len(songs)}")
    if added == 0:
        return f"这些歌曲都已经在收藏夹「{favorite_name}」里了。"
    return f"已把 {_describe_songs(songs)} 添加到收藏夹「{favorite_name}」（新增 {added} 首）。"


def _share_music_to_circle(db: Session, user_id: str, song_name: Optional[str] = None,
                           author_name: Optional[str] = None, music_ids: Optional[List[int]] = None,
                           content: Optional[str] = None, permission: int = 1) -> str:
    """发音乐圈：写入 circle 表（type='MUSIC'，relation_id = music.id），与 circle 模块 insertCircle 一致"""
    songs = _find_music(db, song_name, author_name, None, music_ids, limit=3)
    if not songs:
        return "请告诉我要分享到音乐圈的歌曲（可以说歌名、歌手，或直接说“这首歌”）。"

    song = songs[0]
    content = (content or "").strip()
    if not content:
        content = f"分享歌曲：{song.get('authorName') or ''} - 《{song.get('songName') or ''}》"
    try:
        permission = int(permission or 1)
    except (TypeError, ValueError):
        permission = 1

    db.execute(
        text("INSERT INTO circle(content, imgs, relation_id, type, user_id, permission, create_time, update_time) "
             "VALUES (:content, NULL, :relation_id, 'MUSIC', :user_id, :permission, NOW(), NOW())"),
        {"content": content, "relation_id": song["id"], "user_id": user_id, "permission": permission},
    )
    db.commit()
    logger.info(f"[agent-music-tool] 分享音乐圈成功: user_id={user_id}, music_id={song['id']}, content={content}")
    return f"已把《{song.get('songName') or ''}》分享到音乐圈啦：{content}"


# ==================== 给大模型用的 @tool ====================

def build_music_tools(ctx: ReActContext, repository, db, user_id: str) -> List[Any]:
    """构造本次请求的工具集（闭包绑定 ctx / 仓储 / 用户，模型不需要传 userId）。"""

    # ---------- 参数模型（pydantic → 自动生成给模型看的 JSON Schema） ----------
    class QueryMusicArgs(BaseModel):
        keyword: str = Field(..., description="关键词：歌曲名 / 歌手名 / 专辑名 / 标签 / 分类名，例如 周杰伦、DJ、摇滚")
        limit: int = Field(10, description="最多返回几首（默认 10，最大 20）")

    class SqlSearchArgs(BaseModel):
        sqlCondition: str = Field(..., description="SQL WHERE 条件（只写条件，不要 SELECT/FROM/LIMIT），可用 :keyword / :user_id 占位符")
        keyword: str = Field("", description="配合 :keyword 占位符的关键词（没有用到占位符时留空）")
        limit: int = Field(10, description="最多返回几首（默认 10，最大 20）")

    class CreateFavoriteArgs(BaseModel):
        name: str = Field(..., description="收藏夹名称")

    class AddToFavoriteArgs(BaseModel):
        favoriteName: Optional[str] = Field(None, description="收藏夹名称（省略时用上一步创建/操作的收藏夹）")
        songName: Optional[str] = Field(None, description="歌曲名（可选，模糊匹配）")
        authorName: Optional[str] = Field(None, description="歌手名（可选，模糊匹配）")
        albumName: Optional[str] = Field(None, description="专辑名（可选，模糊匹配）")
        musicIds: Optional[List[int]] = Field(None, description="歌曲 id 数组（省略时用上一步查询到的歌曲）")

    class DeleteFavoriteArgs(BaseModel):
        name: str = Field(..., description="要删除的收藏夹名称")

    class RenameFavoriteArgs(BaseModel):
        oldName: str = Field(..., description="原收藏夹名称")
        newName: str = Field(..., description="新收藏夹名称")

    class ShareToCircleArgs(BaseModel):
        songName: Optional[str] = Field(None, description="歌曲名（可选，模糊匹配）")
        authorName: Optional[str] = Field(None, description="歌手名（可选，模糊匹配）")
        musicIds: Optional[List[int]] = Field(None, description="歌曲 id 数组（省略时用上一步查询到的歌曲）")
        content: Optional[str] = Field(None, description="分享文案（可选，不给则自动生成）")
        permission: int = Field(1, description="可见权限：0 不公开 / 1 公开（默认 1）")

    # ---------- 工具实现 ----------
    def _summary(rows: List[Dict[str, Any]], max_show: int = 5) -> str:
        if not rows:
            return "没有找到符合条件的歌曲。"
        shown = "、".join(f"{r.get('authorName') or ''}《{r.get('songName') or ''}》" for r in rows[:max_show])
        more = f" 等 {len(rows)} 首" if len(rows) > max_show else ""
        return f"找到 {len(rows)} 首歌：{shown}{more}"

    @tool("queryMusic", args_schema=QueryMusicArgs)
    async def query_music(keyword: str, limit: int = 10) -> str:
        """按关键词模糊查询歌曲（歌曲名 / 歌手名 / 专辑名 / 标签 / 分类），返回歌曲摘要；查询结果会记入上下文，后续可直接加入收藏夹。"""
        try:
            limit = max(1, min(int(limit or 10), 20))
            rows = await repository.search_music_by_keyword(keyword, limit=limit, user_id=user_id)
            ctx.remember_music(rows)
            ctx.tool_calls += 1
            logger.info(f"[agent-react] queryMusic(keyword={keyword!r}, limit={limit}) -> {len(rows)} 首")
            return _summary(rows)
        except Exception as e:
            logger.error(f"[agent-react] queryMusic 失败: {e}", exc_info=True)
            return f"查询歌曲失败：{e}"

    @tool("searchMusicBySqlCondition", args_schema=SqlSearchArgs)
    async def search_music_by_sql(sqlCondition: str, keyword: str = "", limit: int = 10) -> str:
        """用 SQL WHERE 条件精确查询歌曲（复杂条件：播放量、发布时间、分类子查询、我收藏/点赞的歌等），返回歌曲摘要并记入上下文。"""
        try:
            from common.services.llm_service import normalize_condition, validate_sql_condition

            condition = normalize_condition(sqlCondition)
            ok, reason = validate_sql_condition(condition)
            if not ok:
                return f"SQL 条件不合法：{reason}"
            limit = max(1, min(int(limit or 10), 20))
            rows = await repository.execute_music_query(condition, keyword or "", limit=limit, user_id=user_id)
            ctx.remember_music(rows)
            ctx.tool_calls += 1
            logger.info(f"[agent-react] searchMusicBySqlCondition(condition={condition!r}, keyword={keyword!r}) -> {len(rows)} 首")
            return _summary(rows)
        except Exception as e:
            logger.error(f"[agent-react] searchMusicBySqlCondition 失败: {e}", exc_info=True)
            return f"查询歌曲失败：{e}"

    @tool("createFavoriteDirectory", args_schema=CreateFavoriteArgs)
    async def create_favorite_directory(name: str) -> str:
        """创建收藏夹；如果已存在同名收藏夹会提示（不会重复创建）。"""
        try:
            reply = _create_favorite_directory(db, user_id, name) or "创建收藏夹失败。"
            if "已为你创建" in reply or "已经有一个" in reply:
                ctx.last_favorite_name = (name or "").strip()
                ctx.tool_calls += 1
            logger.info(f"[agent-react] createFavoriteDirectory(name={name!r}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] createFavoriteDirectory 失败: {e}", exc_info=True)
            return f"创建收藏夹失败：{e}"

    @tool("addMusicToFavorite", args_schema=AddToFavoriteArgs)
    async def add_music_to_favorite(favoriteName: Optional[str] = None, songName: Optional[str] = None,
                                    authorName: Optional[str] = None, albumName: Optional[str] = None,
                                    musicIds: Optional[List[int]] = None) -> str:
        """把歌曲加入收藏夹。收藏夹不存在会提示；musicIds/favoriteName 可省略（服务端用上一步的查询结果/收藏夹）。"""
        try:
            target_favorite = (favoriteName or "").strip() or (ctx.last_favorite_name or "")
            # 用户说「把这些歌加进去」：用上一步查询到的歌曲 id（最多 MAX_SONGS 首）
            ids = list(musicIds)[:MAX_SONGS] if musicIds else None
            if not ids and not (songName or authorName or albumName) and ctx.last_music_ids:
                ids = ctx.last_music_ids[:MAX_SONGS]

            reply = _add_music_to_favorite(db, user_id, target_favorite, songName, authorName, albumName, ids) or "添加歌曲失败。"
            ctx.tool_calls += 1
            logger.info(f"[agent-react] addMusicToFavorite(favorite={target_favorite!r}, song={songName!r}, ids={ids}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] addMusicToFavorite 失败: {e}", exc_info=True)
            return f"添加歌曲失败：{e}"

    @tool("deleteFavoriteDirectory", args_schema=DeleteFavoriteArgs)
    async def delete_favorite_directory(name: str) -> str:
        """删除收藏夹（连同收藏夹里的歌曲一起删除）。"""
        try:
            reply = _delete_favorite_directory(db, user_id, name) or "删除收藏夹失败。"
            if ctx.last_favorite_name == (name or "").strip():
                ctx.last_favorite_name = None
            ctx.tool_calls += 1
            logger.info(f"[agent-react] deleteFavoriteDirectory(name={name!r}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] deleteFavoriteDirectory 失败: {e}", exc_info=True)
            return f"删除收藏夹失败：{e}"

    @tool("renameFavoriteDirectory", args_schema=RenameFavoriteArgs)
    async def rename_favorite_directory(oldName: str, newName: str) -> str:
        """修改收藏夹名称。"""
        try:
            reply = _rename_favorite_directory(db, user_id, oldName, newName) or "重命名收藏夹失败。"
            if ctx.last_favorite_name == (oldName or "").strip():
                ctx.last_favorite_name = (newName or "").strip()
            ctx.tool_calls += 1
            logger.info(f"[agent-react] renameFavoriteDirectory({oldName!r} -> {newName!r}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] renameFavoriteDirectory 失败: {e}", exc_info=True)
            return f"重命名收藏夹失败：{e}"

    @tool("shareMusicToCircle", args_schema=ShareToCircleArgs)
    async def share_music_to_circle(songName: Optional[str] = None, authorName: Optional[str] = None,
                                    musicIds: Optional[List[int]] = None, content: Optional[str] = None,
                                    permission: int = 1) -> str:
        """把歌曲分享到音乐圈（发一条音乐朋友圈）；musicIds 可省略（服务端用上一步查询结果）。"""
        try:
            # 用户说「把这首歌分享到音乐圈」：用上一步查询到的歌曲 id（最多 MAX_SONGS 首）
            ids = list(musicIds)[:MAX_SONGS] if musicIds else None
            if not ids and not (songName or authorName) and ctx.last_music_ids:
                ids = ctx.last_music_ids[:MAX_SONGS]

            reply = _share_music_to_circle(db, user_id, songName, authorName, ids, content, permission) or "分享失败。"
            ctx.tool_calls += 1
            logger.info(f"[agent-react] shareMusicToCircle(song={songName!r}, ids={ids}, content={content!r}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] shareMusicToCircle 失败: {e}", exc_info=True)
            return f"分享失败：{e}"

    return [
        query_music, search_music_by_sql, create_favorite_directory, add_music_to_favorite,
        delete_favorite_directory, rename_favorite_directory, share_music_to_circle,
    ]
