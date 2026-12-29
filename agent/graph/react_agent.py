"""agent 多工具调用（ReAct）：langgraph + 原生 tool calling（bind_tools + ToolNode）。

设计（与 Spring 侧「纯 Spring AI 原生 tools」对应，两端工具语义一致）：

    START → agent ──(有 tool_calls)──→ tools ──→ agent … 直到模型不再调用工具
                  └──(没有 tool_calls)──→ END

- 工具清单（7 个）：
    1. queryMusic(keyword, limit)                      按关键词模糊查歌（歌名/歌手/专辑/标签/分类）
    2. searchMusicBySqlCondition(sqlCondition, keyword) 用 SQL WHERE 条件精确查歌（复杂条件，走只读白名单校验）
    3. createFavoriteDirectory(name)                   创建收藏夹
    4. addMusicToFavorite(favoriteName?, songName?, authorName?, albumName?, musicIds?)  把歌加进收藏夹
    5. deleteFavoriteDirectory(name)                   删除收藏夹（连歌一起删）
    6. renameFavoriteDirectory(oldName, newName)       重命名收藏夹
    7. shareMusicToCircle(songName?, authorName?, musicIds?, content?, permission?)       把歌分享到音乐圈

- 工具间数据传递（避免让模型复述 id）：服务端在 ReActContext 里记住
    last_music_ids       上一步查询到的歌曲 id（addMusicToFavorite / shareMusicToCircle 可省略 musicIds）
    last_favorite_name   上一步创建（或操作）的收藏夹名（addMusicToFavorite 可省略 favoriteName）
  模型只要按顺序调工具即可，例：
    「帮我创建一个 dj 收藏夹，并把查询 dj 歌曲，把这些 dj 歌曲添加到 dj 收藏夹」
    → createFavoriteDirectory("dj") → queryMusic("dj") → addMusicToFavorite()

- 护栏：
    MAX_TOOL_STEPS 步后不再给模型绑定工具，让它直接收尾（防止死循环）；
    模型不支持 tool calling（如 gemma 系）会抛异常，调用方捕获后回落到旧的「两阶段判定」路径。
"""
import json
import logging
import time
from typing import Any, Dict, List, Optional

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field

from agent.tools.agent_tool import MAX_SONGS, execute_tool

logger = logging.getLogger("agent")

# 一次请求里最多连续调用几次工具（超过后强制收尾，防止死循环）
MAX_TOOL_STEPS = 5


class ReActContext:
    """一次请求内的工具上下文（工具间数据传递 + <music> 标签收集）。"""

    def __init__(self) -> None:
        self.music_list: List[Dict[str, Any]] = []      # 供 <music> 标签输出
        self.last_music_ids: List[int] = []             # 上一步查询到的歌曲 id
        self.last_favorite_name: Optional[str] = None   # 上一步创建/操作的收藏夹名
        self.tool_calls: int = 0                        # 实际执行的工具次数（观测用）

    def snapshot(self) -> Dict[str, Any]:
        """跨轮次持久化的上下文（按 user_id + chat_id 存 MongoDB，下一轮请求时 restore）"""
        return {
            "last_music_ids": list(self.last_music_ids),
            "last_favorite_name": self.last_favorite_name,
        }

    def restore(self, data: Optional[Dict[str, Any]]) -> None:
        """恢复上一轮的工具上下文（上一轮查过的歌 / 操作过的收藏夹）"""
        if not data:
            return
        ids: List[int] = []
        for value in data.get("last_music_ids") or []:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
        self.last_music_ids = ids
        name = data.get("last_favorite_name")
        self.last_favorite_name = str(name) if name else None

    def remember_music(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        self.music_list = rows
        ids = []
        for r in rows:
            try:
                ids.append(int(r.get("id")))
            except (TypeError, ValueError):
                continue
        self.last_music_ids = ids


def build_react_system_prompt(user_id: str) -> str:
    """ReAct agent 的 system 提示词（工具 schema 由 bind_tools 自动下发，这里只写规则）。"""
    return f"""
# Role
你是音乐 App 的智能助手。你可以**按顺序调用多个工具**来完成用户的一句话请求，最后用中文给出简洁的结果说明。

# 当前用户
user_id = {user_id}（服务端已绑定，工具参数里不需要传 userId）

# 多步调用规则
1. 一句话里可能包含多个动作，请按正确顺序把它们拆成多步工具调用。典型例子：
   - 「帮我创建一个 dj 收藏夹，并且查询 dj 歌曲，把这些 dj 歌曲添加到 dj 收藏夹」
     → 1) createFavoriteDirectory("dj")  2) queryMusic("dj")  3) addMusicToFavorite()
     （第 3 步的 favoriteName / musicIds 可以省略：服务端会自动用第 1、2 步的结果）
   - 「把周杰伦的歌加到大陆男歌手收藏夹」→ 1) queryMusic("周杰伦") 或直接 2) addMusicToFavorite(authorName="周杰伦", favoriteName="大陆男歌手")
2. 上下文记忆（重要，少传参数、别复述 id）：
   - 刚查询过的歌曲会记在服务端上下文里：`addMusicToFavorite` / `shareMusicToCircle` 可以省略 `musicIds`（甚至省略全部歌曲条件）直接用上一批结果；
   - 刚创建/操作的收藏夹会记在上下文里：`addMusicToFavorite` 可以省略 `favoriteName`；
   - 但用户明确指名歌曲/歌手/收藏夹时，请照原话传参数，不要依赖上下文。
3. 一次最多调用 {MAX_TOOL_STEPS} 次工具，请在步数内完成；同一个工具不要重复用相同参数调用。
4. 查询类请求（找歌、推荐歌）优先用 queryMusic；只有需要复杂条件（播放量、发布时间、分类子查询等）时才用 searchMusicBySqlCondition。
5. searchMusicBySqlCondition 的 sqlCondition 只能是 **SQL WHERE 条件**（不要写 SELECT/FROM/LIMIT），只能用这些表/字段：
   - music(id, song_name, author_name, album_name, language, publish_date, is_hot, label, cover, duration, need_vip, create_time)
   - music_like(music_id, user_id)、music_favorite_list(music_id, favorite_id)、music_favorite_directory(id, user_id, name)
   - music_category(id, category, classify)、music_category_relation(music_id, category_id)、music_play_stat(music_id, play_count)
   - 占位符：`:keyword`（服务端会传 %keyword%）、`:user_id`（当前用户）
   - 「我收藏的」「我点赞的」这类条件用 EXISTS 子查询，例如：
     `EXISTS (SELECT 1 FROM music_favorite_list mfl JOIN music_favorite_directory mfd ON mfd.id = mfl.favorite_id WHERE mfl.music_id = music.id AND mfd.user_id = :user_id)`
   - 分类维度用分类表，不要直接在 music 上 LIKE 分类名：
     `EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mc.id = mcr.category_id WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword OR mc.classify LIKE :keyword))`
6. **必须真的调用工具**：涉及创建/删除/重命名收藏夹、把歌加入收藏夹、分享到音乐圈这类操作时，
   一定要实际调用对应工具；没调用工具就不要在回答里声称「已完成 / 已创建 / 已添加」。
7. 与音乐完全无关的请求（问天气、写代码等）：不要调用工具，直接回答「只能回答与音乐相关的问题」。
7. 不要虚构歌曲、收藏夹结果；工具返回什么就照实说。不要自己输出 `<music>` 标签（服务端会按查询结果自动追加）。
8. 最终回答用中文，简短列出你做了哪些步骤（例如：已创建收藏夹「dj」→ 查询到 10 首 → 已加入 10 首）。
"""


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


def build_react_graph(chat_model, tools: List[Any], system_prompt: str,
                      model_config: Any = None, show_think: Optional[bool] = None):
    """组图：agent(绑工具) → tools(ToolNode) → agent … 直到模型不再调用工具或达到步数上限。

    - chat_model.bind_tools(tools)：把工具 schema 交给模型（原生 tool calling）
    - ToolNode(tools)：执行模型发出的 tool_calls，结果以 ToolMessage 回填给模型
    - 步数护栏：统计「带 tool_calls 的 AIMessage」数量，达到 MAX_TOOL_STEPS 后不再绑工具，让模型直接收尾
    - 观测：每一步都通过 llm_logger 打印「入参 / 完整 messages / 模型原始返回（含 tool_calls）/ 耗时」，
      工具执行结果也打日志（与旧两阶段路径的日志格式一致，方便对照排查）
    """
    from agent.services.llm_logger import (
        LlmTraceCallback,
        log_llm_request,
        log_llm_response,
    )

    model_with_tools = chat_model.bind_tools(tools)
    tool_node = ToolNode(tools)
    tool_names = [getattr(t, "name", str(t)) for t in tools]

    def _steps(messages) -> int:
        return sum(1 for m in messages if isinstance(m, AIMessage) and getattr(m, "tool_calls", None))

    async def agent_node(state: MessagesState) -> Dict[str, Any]:
        messages = [SystemMessage(content=system_prompt)] + list(state["messages"])
        step = _steps(state["messages"])
        bound = step < MAX_TOOL_STEPS
        if not bound:
            messages.append(HumanMessage(content="（工具调用已达上限，请直接根据已有结果给出最终答复，不要再调用工具）"))
        log_llm_request(
            stage="react_agent.agent_node",
            request_params={"step": step + 1, "tools_bound": bound, "tools": tool_names},
            model_config=model_config,
            show_think=show_think,
            messages=messages,
        )
        started = time.perf_counter()
        model = model_with_tools if bound else chat_model
        response = await model.ainvoke(messages, config={"callbacks": [LlmTraceCallback(stage="react_agent.agent_node")]})
        log_llm_response(
            stage="react_agent.agent_node",
            response=response,
            elapsed_ms=(time.perf_counter() - started) * 1000,
        )
        logger.info(
            f"[agent-react] agent 节点 step={step + 1}/{MAX_TOOL_STEPS} "
            f"tool_calls={[tc.get('name') for tc in (getattr(response, 'tool_calls', None) or [])]}"
        )
        return {"messages": [response]}

    async def tools_node(state: MessagesState) -> Dict[str, Any]:
        """执行 tool_calls（ToolNode）+ 打印每个工具的结果（观测用）"""
        result = await tool_node.ainvoke(state)
        for message in result.get("messages") or []:
            name = getattr(message, "name", None) or "tool"
            content = str(getattr(message, "content", "") or "")
            logger.info(f"[agent-react] 工具结果 {name}: {content[:300]}")
        return result

    def route(state: MessagesState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and getattr(last, "tool_calls", None):
            return "tools"
        return END

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    return graph.compile()


def build_history_messages(history: Optional[List[tuple]]) -> List[Any]:
    """把 MongoDB 里的历史上下文 [(role, content), ...] 转成 langchain Message 列表。"""
    messages: List[Any] = []
    for item in history or []:
        try:
            role, content = item[0], item[1]
        except (TypeError, IndexError):
            continue
        if not content:
            continue
        if str(role).lower() in ("human", "user"):
            messages.append(HumanMessage(content=str(content)))
        else:
            messages.append(AIMessage(content=str(content)))
    return messages


def extract_final_text(messages: List[Any]) -> str:
    """取最后一条没有 tool_calls 的 AI 回复文本（ReAct 的最终答案）。"""
    for m in reversed(messages):
        if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None):
            content = m.content
            if isinstance(content, list):  # 多模态/分段内容
                parts = [p.get("text", "") if isinstance(p, dict) else str(p) for p in content]
                content = "".join(parts)
            if isinstance(content, str) and content.strip():
                return content.strip()
    return ""
