"""ReAct 音乐工具（langchain 原生 @tool，一次请求构造一次，userId 由服务端绑定）。

工具清单（7 个，与 Spring 侧 AgentMusicTool 的 @Tool 方法一一对应）：
    1. queryMusic(keyword, limit)                      按关键词模糊查歌（歌名/歌手/专辑/标签/分类）
    2. searchMusicBySqlCondition(sqlCondition, keyword) 用 SQL WHERE 条件精确查歌（走只读白名单校验）
    3. createFavoriteDirectory(name)                   创建收藏夹
    4. addMusicToFavorite(favoriteName?, songName?, authorName?, albumName?, musicIds?)  把歌加进收藏夹
    5. deleteFavoriteDirectory(name)                   删除收藏夹（连歌一起删）
    6. renameFavoriteDirectory(oldName, newName)       重命名收藏夹
    7. shareMusicToCircle(songName?, authorName?, musicIds?, content?, permission?)       把歌分享到音乐圈

工具间数据传递：上一批歌曲 id / 上一步收藏夹名记在 ReActContext，工具参数可省略（模型不用复述 id）。
真正的写库操作复用旧的「两阶段判定」实现（agent/tools/agent_tool.py 的 execute_tool），保证话术与幂等判重一致。
"""
import logging
from typing import Any, Dict, List, Optional

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from agent.graph.react_context import ReActContext
from agent.tools.agent_tool import MAX_SONGS, execute_tool

logger = logging.getLogger("agent")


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
            reply = execute_tool(db, user_id, "createFavoriteDirectory", {"name": name}) or "创建收藏夹失败。"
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
            params: Dict[str, Any] = {}
            target_favorite = (favoriteName or "").strip() or (ctx.last_favorite_name or "")
            if target_favorite:
                params["favoriteName"] = target_favorite
            if songName:
                params["songName"] = songName
            if authorName:
                params["authorName"] = authorName
            if albumName:
                params["albumName"] = albumName
            if musicIds:
                params["musicIds"] = list(musicIds)[:MAX_SONGS]
            elif not (songName or authorName or albumName) and ctx.last_music_ids:
                # 用户说「把这些歌加进去」：直接用上一步查询到的歌曲 id
                params["musicIds"] = ctx.last_music_ids[:MAX_SONGS]

            reply = execute_tool(db, user_id, "addMusicToFavorite", params) or "添加歌曲失败。"
            ctx.tool_calls += 1
            logger.info(f"[agent-react] addMusicToFavorite(params={params}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] addMusicToFavorite 失败: {e}", exc_info=True)
            return f"添加歌曲失败：{e}"

    @tool("deleteFavoriteDirectory", args_schema=DeleteFavoriteArgs)
    async def delete_favorite_directory(name: str) -> str:
        """删除收藏夹（连同收藏夹里的歌曲一起删除）。"""
        try:
            reply = execute_tool(db, user_id, "deleteFavoriteDirectory", {"name": name}) or "删除收藏夹失败。"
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
            reply = execute_tool(db, user_id, "renameFavoriteDirectory",
                                 {"oldName": oldName, "newName": newName}) or "重命名收藏夹失败。"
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
            params: Dict[str, Any] = {"permission": permission}
            if songName:
                params["songName"] = songName
            if authorName:
                params["authorName"] = authorName
            if musicIds:
                params["musicIds"] = list(musicIds)[:MAX_SONGS]
            elif not (songName or authorName) and ctx.last_music_ids:
                params["musicIds"] = ctx.last_music_ids[:MAX_SONGS]
            if content:
                params["content"] = content

            reply = execute_tool(db, user_id, "shareMusicToCircle", params) or "分享失败。"
            ctx.tool_calls += 1
            logger.info(f"[agent-react] shareMusicToCircle(params={params}) -> {reply}")
            return reply
        except Exception as e:
            logger.error(f"[agent-react] shareMusicToCircle 失败: {e}", exc_info=True)
            return f"分享失败：{e}"

    return [
        query_music, search_music_by_sql, create_favorite_directory, add_music_to_favorite,
        delete_favorite_directory, rename_favorite_directory, share_music_to_circle,
    ]
