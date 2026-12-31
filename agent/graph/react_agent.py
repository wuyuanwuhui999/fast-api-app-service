"""agent 多工具调用（ReAct）：langgraph + 原生 tool calling（bind_tools + ToolNode）的**编排层**。

设计（与 Spring 侧「纯 Spring AI 原生 tools」对应，两端工具语义一致）：

    START → agent ──(有 tool_calls)──→ tools ──→ agent … 直到模型不再调用工具
                  └──(没有 tool_calls)──→ END

文件分工（工具实现不再放这里）：
    agent/graph/react_context.py  ReActContext：一次请求的工具上下文 + 跨轮次持久化字段
    agent/tools/music_tool.py     build_music_tools：7 个音乐工具（查歌 / 收藏夹 / 音乐圈）
    agent/tools/pay_tool.py       build_pay_tools：6 个会员/单曲购买工具（查套餐 / 查会员 / 会员下单 / 会员支付 / 单曲下单 / 单曲支付，均两步确认）
    agent/graph/react_agent.py    本文件：提示词 build_react_system_prompt + 组合工具 build_react_tools + 组图 build_react_graph

护栏：
    MAX_TOOL_STEPS 步后不再给模型绑定工具，让它直接收尾（防止死循环）；
    模型不支持 tool calling（如 gemma4 系）会抛异常，调用方直接返回「当前模型不支持工具调用」提示（不再回落旧路径）。
"""
import logging
import time
from typing import Any, Dict, List, Optional

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from agent.graph.react_context import ReActContext
from agent.tools.music_tool import build_music_tools
from agent.tools.pay_tool import build_pay_tools

logger = logging.getLogger("agent")

# 一次请求里最多连续调用几次工具（超过后强制收尾，防止死循环）
MAX_TOOL_STEPS = 5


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
6. **必须真的调用工具**：涉及创建/删除/重命名收藏夹、把歌加入收藏夹、分享到音乐圈、会员下单/支付、单曲下单/支付这类操作时，
   一定要实际调用对应工具；没调用工具就不要在回答里声称「已完成 / 已创建 / 已添加 / 已下单 / 已支付」。
7. **会员套餐 / 购买（pay 模块）**：
   - 「有哪些套餐 / 多少钱」→ queryVipPackages；「我什么时候到期 / 我是不是会员」→ getUserVipInfo。
   - **下单必须两次调用**：先 createVipOrder(..., confirmed=false)（服务端只返回确认话术、不会下单），
     把套餐、价格、有效期（以及购买后的到期时间）告诉用户，等用户明确回复「确认 / 买 / 下单」；
     用户确认后再 createVipOrder(..., confirmed=true)。用户说「取消 / 不买了 / 算了」→ 不下单，直接回复已取消。
   - **支付也要确认**：下单成功后要问用户是否现在支付；用户同意（或用户主动要求支付）→ 先 payVipOrder(confirmed=false)
     生成支付确认话术，用户确认后再 payVipOrder(confirmed=true)。只下单未支付时要提醒用户「订单待支付，可在会员中心支付」。
   - 价格 / 天数 / 订单号 / 到期时间一律以工具返回为准，不要自己编；用户已是永久会员就不要下单；
     已有待支付订单时按工具提示让用户先支付。
8. **单曲购买（pay 模块，购买后永久有效）**：
   - 「买这首歌 / 单独购买 / 单曲购买」→ 先确定是哪首歌（可用上一步查到的那一首，或用户说了歌名）：
     先 createMusicOrder(musicId 或 songName, confirmed=false) 让服务端返回确认话术（歌曲 / 歌手 / 价格，永久有效），
     用户明确回复「确认 / 买」后再 createMusicOrder(..., confirmed=true) 真正下单；用户说「取消 / 不买了」→ 不下单。
   - 下单成功后问是否现在支付；用户同意 → 先 payMusicOrder(confirmed=false) 生成支付确认话术，
     用户确认后再 payMusicOrder(confirmed=true)。支付成功后这首歌永久可播完整版。
   - 用户已是有效会员时不能买单曲（工具会提示「您已是会员，可直接播放完整版，无需购买」），照实转告即可；
     同一首歌已有待支付订单时工具会提示，按提示让用户先支付或取消（cancelMusicOrder 由前端订单页处理）。
9. 与音乐/会员无关的请求（问天气、写代码等）：不要调用工具，直接回答「只能回答与音乐相关的问题」。
10. **不要逐条罗列歌曲清单**：查询到歌曲后，服务端会把 `<music>` 标签里的歌曲渲染成**表格**（序号 / 歌曲名称 / 歌手），
    前端直接展示；你只需用一两句话总结（例如「共找到 10 首周杰伦的歌曲」），最多点出 1~2 首代表作，不要把整份歌单再列一遍。
11. 不要虚构歌曲、收藏夹、订单结果；工具返回什么就照实说。不要自己输出 `<music>` 标签（服务端会按查询结果自动追加）。
12. 最终回答用中文，简短列出你做了哪些步骤（例如：已创建收藏夹「dj」→ 查询到 10 首 → 已加入 10 首）。
"""


def build_react_tools(ctx: ReActContext, repository, db, user_id: str) -> List[Any]:
    """本次请求的全部工具 = 音乐工具（music_tool，7 个）+ 会员/单曲购买工具（pay_tool，6 个）。"""
    return build_music_tools(ctx, repository, db, user_id) + build_pay_tools(ctx, repository, db, user_id)


def build_react_graph(chat_model, tools: List[Any], system_prompt: str,
                      model_config: Any = None, show_think: Optional[bool] = None):
    """组图：agent(绑工具) → tools(ToolNode) → agent … 直到模型不再调用工具或达到步数上限。

    - chat_model.bind_tools(tools)：把工具 schema 交给模型（原生 tool calling）
    - ToolNode(tools)：执行模型发出的 tool_calls，结果以 ToolMessage 回填给模型
    - 步数护栏：统计「带 tool_calls 的 AIMessage」数量，达到 MAX_TOOL_STEPS 后不再绑工具，让模型直接收尾
    - 观测：每一步都通过 llm_logger 打印「入参 / 完整 messages / 模型原始返回（含 tool_calls）/ 耗时」，
      工具执行结果也打日志（含 SQL / 收藏夹操作结果，方便排查）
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
