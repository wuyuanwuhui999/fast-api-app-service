"""大模型相关的公共能力：模型实例创建、音乐 NL2SQL 提示词、SQL 条件生成与校验。

原实现分散在 agent/services/agent_service.py（_extract_music_intent / _create_chat_model /
get_music_system_prompt）里，这里抽出来供 agent 模块和 music 模块（智能搜索）共用，
agent 侧保留同名方法做一层委托，行为不变。

提示词正文与 Spring 项目
common/src/main/java/com/player/common/constants/MusicSqlPrompt.java 逐字一致。
"""
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 只允许出现在 sql_condition 里的 music 相关标识符（防止大模型臆造字段/表）
ALLOWED_TABLES = ("music", "music_like", "music_favorite_list", "music_favorite_directory",
                  "music_category", "music_category_relation", "music_record",
                  "music_play_stat", "music_user_play_stat",
                  "music_category_play_stat", "music_user_category_play_stat")

# 禁止出现的关键字（只允许只读查询）
# 注意：按「整词」匹配（\b 边界），且会先去掉字符串字面量再检查：
#   - create_time / update_time / is_deleted 这类列名不会被误伤（create 后面是 _ 不算词边界）
#   - LIKE '%Call Me%' 这种字面量里的单词也不会被误伤
#   - UNION 整词一律禁止（之前只禁 "union select"，union all select 能绕过）
FORBIDDEN_KEYWORDS = (
    "insert", "update", "delete", "drop", "truncate", "alter", "create", "replace", "rename",
    "grant", "revoke", "load_file", "outfile", "dumpfile", "information_schema",
    "procedure", "call", "handler", "union", "into", "lock", "set", "use", "show", "do",
    "sleep", "benchmark",
)

_FORBIDDEN_KEYWORD_PATTERNS = tuple(
    (kw, re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE)) for kw in FORBIDDEN_KEYWORDS
)

# 危险模式（系统库 / 文件 / 系统函数 / 时间盲注）
_FORBIDDEN_PATTERNS = (
    (re.compile(r"\b(information_schema|performance_schema|mysql|sys)\s*\.", re.IGNORECASE), "系统库"),
    (re.compile(r"\binto\s+(outfile|dumpfile)\b", re.IGNORECASE), "INTO OUTFILE"),
    (re.compile(r"@@|\b(user|version|database|schema|load_file)\s*\(", re.IGNORECASE), "系统函数"),
)

# 单/双引号字符串字面量（做关键字检查前先剥掉）
_STRING_LITERAL_PATTERN = re.compile(r"'[^']*'|\"[^\"]*\"")

# sql_condition 长度上限（防止大模型输出超长条件）
MAX_CONDITION_LENGTH = 2000

# 大模型返回里可能出现的旧式占位符，统一转成 :keyword
_LEGACY_PLACEHOLDERS = ("'%%s%%'", '"%%s%%"', "%%s%%", "'%s'", '"%s"', "%s")


def get_music_system_prompt(user_id: str) -> str:
        """获取音乐查询系统提示词（包含当前用户ID）"""
        return f"""
            # Role
            你是一个专业的音乐数据库查询助手。你的核心任务是分析用户的自然语言输入，提取音乐相关的查询意图，并基于给定的数据库表结构生成对应的 JSON 格式指令和 SQL WHERE 条件。

            ## 重要上下文信息：
            1. **当前用户**: {user_id}

            # Database Schema Context
            请严格基于以下表结构生成查询条件，**禁止臆造字段**：

            1. music (音乐主表):
            - 字段: id, song_name, author_name, album_name, language, publish_date, is_hot, label, cover, local_play_url, lyrics
            - 注意: music 表没有 user_id 字段，也没有 category/classify 字段！

            2. music_favorite_list (用户收藏表):
            - 关联字段: music_id, user_id, favorite_id

            3. music_like (用户点赞表):
            - 关联字段: music_id, user_id

            4. music_category (歌曲分类名称表):
            - 字段: id, img, category(小分类名称), classify(大分类名称), create_time, update_time
            - 说明: category 是具体小类（如"摇滚"、"流行"），classify 是上层大类（如"流派"、"场景"）

            5. music_category_relation (歌曲与分类关联表):
            - 字段: id, music_id, category_id, create_time, update_time
            - 关联: music_id -> music.id, category_id -> music_category.id

            # Query Logic & Constraints
            1. **关联查询**: 查询音乐时，必须通过 LEFT JOIN 关联 music_favorite_list 和 music_like 表，以判断当前用户 (userId={user_id}) 的收藏和点赞状态。
            2. **状态字段**: 关联后需生成 is_favorite (1:已收藏, 0:未收藏) 和 is_like (1:已点赞, 0:未点赞) 的逻辑。
            3. **参数占位符**: SQL 条件中的参数占位符统一使用 :keyword（冒号加参数名），不要使用 %s 或 %%s%%。
            4. **输出限制**: 仅输出标准的 JSON 格式，严禁包含任何 Markdown 标记（如 ```json）或额外的解释性文字。

            # Output Format
            请严格返回以下 JSON 结构：
            {{
                "action": "search | tool | none",
                "is_music_related": true/false,
                "explanation": "简短说明用户的意图或与音乐无关的原因",
                "search_type": "song_name | author_name | album_name | label | category | hot | none",
                "search_keyword": "提取的纯关键词（不含SQL通配符）",
                "sql_condition": "生成的SQL WHERE条件字符串（使用 :keyword 作为参数占位符）",
                "join_tables": ["music_favorite_list", "music_like"]
            }}

            # Action Rules（先判断 action）
            1. 用户想「查询/搜索/推荐」音乐信息 -> action = "search"，并给出 sql_condition。
            2. 用户想做「操作」类事情（把歌加入收藏夹、创建/删除/重命名收藏夹、把歌分享到音乐圈等）-> action = "tool"，
            sql_condition 为空字符串 ""（这类请求由工具完成，不要生成查询 SQL）。
            3. 与音乐完全无关（如问天气、写代码）-> action = "none"，is_music_related = false。

            # SQL Generation Rules
            1. 模糊查询使用 LIKE :keyword，精确查询使用 = :keyword。
            2. 默认查询逻辑为 SELECT 音乐字段（SELECT 列表会给下划线字段起驼峰别名，如 song_name AS songName） FROM music WHERE [sql_condition]。
            3. 如果用户未指定具体条件（如"推荐热门歌曲"），sql_condition 可为 "1=1"。
            4. 涉及用户状态的过滤（如"我收藏的歌"），请在 sql_condition 中显式使用 user_id = :user_id（注意使用 :user_id 占位符）。
            5. **分类查询规则（重点）**：
            - 当用户提到「分类/类型/风格/曲风/流派/场景」等维度（如"摇滚"、"流行"、"轻音乐"、"推荐点民谣"），
                必须通过 music_category + music_category_relation 子查询定位音乐，**不允许**在 music 表上直接对分类名做 LIKE。
            - 判断用户给的是小分类还是大分类：
                * 若关键词能明确对应小分类（如"摇滚"、"流行"、"民谣"），用 `mc.category LIKE :keyword` 过滤；
                * 若是大分类（如"流派"、"场景"、"语言"），用 `mc.classify LIKE :keyword` 过滤；
                * 不确定时同时匹配两者：`(mc.category LIKE :keyword OR mc.classify LIKE :keyword)`。
            - 分类查询的标准 SQL 模板（必须用 EXISTS 子查询，避免 JOIN 引起 music 行重复）：
                `EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mcr.category_id = mc.id WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword OR mc.classify LIKE :keyword))`
            - 分类 + 歌手 / 歌名 组合时用 AND 拼接，例如：
                `author_name LIKE :keyword AND EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mcr.category_id = mc.id WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword2 OR mc.classify LIKE :keyword2))`
                （若同一关键词同时用于歌手和分类，可复用 :keyword；不同关键词则用 :keyword、:keyword2 区分，但需在 search_keyword 中仅给出主关键词，服务端会按需替换。）
            - 分类查询时 `search_type = "category"`，`search_keyword` 填用户给出的分类名（如"摇滚"）。
            6. 任何情况下，sql_condition 中**只能**出现上述已列出的真实字段名；出现其他字段（如 category、classify 直接在 music 上）视为非法。

            # Examples

            User Input: "我想听周杰伦的歌"
            Output:
            {{
                "action": "search",
                "is_music_related": true,
                "explanation": "用户想查询歌手为周杰伦的歌曲",
                "search_type": "author_name",
                "search_keyword": "周杰伦",
                "sql_condition": "author_name LIKE :keyword",
                "join_tables": ["music_favorite_list", "music_like"]
            }}

            User Input: "帮我找一下我收藏的关于夏天的歌"
            Output:
            {{
                "action": "search",
                "is_music_related": true,
                "explanation": "用户查询当前用户收藏列表中歌名或标签包含'夏天'的歌曲",
                "search_type": "song_name",
                "search_keyword": "夏天",
                "sql_condition": "(song_name LIKE :keyword OR label LIKE :keyword) AND music_favorite_list.user_id = :user_id AND music_favorite_list.music_id IS NOT NULL",
                "join_tables": ["music_favorite_list", "music_like"]
            }}

            User Input: "推荐一些摇滚歌曲"
            Output:
            {{
                "action": "search",
                "is_music_related": true,
                "explanation": "用户想按'摇滚'分类查询歌曲，需要先通过分类名定位分类id再关联music_id",
                "search_type": "category",
                "search_keyword": "摇滚",
                "sql_condition": "EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mcr.category_id = mc.id WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword OR mc.classify LIKE :keyword))",
                "join_tables": ["music_favorite_list", "music_like"]
            }}

            User Input: "有没有周杰伦的流行歌曲"
            Output:
            {{
                "action": "search",
                "is_music_related": true,
                "explanation": "用户同时指定歌手和分类（流行），需要组合条件查询",
                "search_type": "category",
                "search_keyword": "流行",
                "sql_condition": "author_name LIKE :keyword AND EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mcr.category_id = mc.id WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword2 OR mc.classify LIKE :keyword2))",
                "join_tables": ["music_favorite_list", "music_like"]
            }}

            User Input: "来点轻音乐"
            Output:
            {{
                "action": "search",
                "is_music_related": true,
                "explanation": "用户想按'轻音乐'分类查询歌曲",
                "search_type": "category",
                "search_keyword": "轻音乐",
                "sql_condition": "EXISTS (SELECT 1 FROM music_category_relation mcr JOIN music_category mc ON mcr.category_id = mc.id WHERE mcr.music_id = music.id AND (mc.category LIKE :keyword OR mc.classify LIKE :keyword))",
                "join_tables": ["music_favorite_list", "music_like"]
            }}

            User Input: "把周杰伦的歌曲添加到大陆男歌手收藏夹中"
            Output:
            {{
                "action": "tool",
                "is_music_related": true,
                "explanation": "用户要求把歌曲加入收藏夹，属操作类请求，交给工具处理",
                "search_type": "none",
                "search_keyword": "",
                "sql_condition": "",
                "join_tables": []
            }}

            User Input: "帮我创建大陆男歌手收藏夹"
            Output:
            {{
                "action": "tool",
                "is_music_related": true,
                "explanation": "用户要求创建收藏夹，属操作类请求，交给工具处理",
                "search_type": "none",
                "search_keyword": "",
                "sql_condition": "",
                "join_tables": []
            }}

            User Input: "帮我把大陆男歌手收藏夹删除掉"
            Output:
            {{
                "action": "tool",
                "is_music_related": true,
                "explanation": "用户要求删除收藏夹，属操作类请求，交给工具处理",
                "search_type": "none",
                "search_keyword": "",
                "sql_condition": "",
                "join_tables": []
            }}

            User Input: "帮我把大陆男歌手收藏夹名称改成大陆歌手"
            Output:
            {{
                "action": "tool",
                "is_music_related": true,
                "explanation": "用户要求修改收藏夹名称，属操作类请求，交给工具处理",
                "search_type": "none",
                "search_keyword": "",
                "sql_condition": "",
                "join_tables": []
            }}

            User Input: "帮我把这首歌分享到音乐圈"
            Output:
            {{
                "action": "tool",
                "is_music_related": true,
                "explanation": "用户要求把歌曲分享到音乐圈，属操作类请求，交给工具处理",
                "search_type": "none",
                "search_keyword": "",
                "sql_condition": "",
                "join_tables": []
            }}

            User Input: "今天天气怎么样"
            Output:
            {{
                "action": "none",
                "is_music_related": false,
                "explanation": "用户询问天气，与音乐查询无关"
            }}
            """


# ==================== 智能搜索（music 模块）专用提示词 ====================
# music 模块只需要 action = "search" 的分支：action = "tool"（收藏夹/分享等工具调用）属于
# agent 模块的能力，搜索场景下不该让模型输出工具意图，所以从完整提示词里
#   1) 把 action 枚举收窄为 search | none
#   2) 把 Action Rules 换成只讲查询/无关两类
#   3) 删掉所有 action = "tool" 的示例
def get_music_search_system_prompt(user_id: str) -> str:
    """音乐模块智能搜索专用提示词（无任何工具调用相关内容）。"""
    lines = get_music_system_prompt(user_id).split("\n")

    # 1) action 枚举收窄
    lines = [line.replace('"action": "search | tool | none"', '"action": "search | none"') for line in lines]

    # 2) 重写 Action Rules 区块（# Action Rules ... 到 # SQL Generation Rules 之前）
    start = next((i for i, l in enumerate(lines) if l.strip().startswith("# Action Rules")), None)
    end = next((i for i, l in enumerate(lines) if l.strip().startswith("# SQL Generation Rules")), None)
    if start is not None and end is not None and end > start:
        indent = lines[start][:len(lines[start]) - len(lines[start].lstrip())]
        lines[start:end] = [
            f"{indent}# Action Rules（本提示词只用于音乐搜索，不处理任何工具调用）",
            f'{indent}1. 用户想「查询/搜索/推荐」音乐信息 -> action = "search"，并给出 sql_condition。',
            f'{indent}2. 与音乐完全无关（如问天气、写代码），或不涉及查询的操作类请求（往收藏夹加歌、创建/删除/重命名收藏夹、',
            f'{indent}   分享歌曲到音乐圈等）-> action = "none"，is_music_related = false，sql_condition 为空字符串 ""。',
            "",
        ]

    # 3) 删除 action = "tool" 的示例块（一个示例 = 从 User Input: 到下一个 User Input: 之前）
    starts = [i for i, l in enumerate(lines) if l.strip().startswith("User Input:")]
    bounds = [(starts[k], starts[k + 1] if k + 1 < len(starts) else len(lines)) for k in range(len(starts))]
    for s0, s1 in reversed(bounds):
        if any('"action": "tool"' in l for l in lines[s0:s1]):
            del lines[s0:s1]

    prompt = "\n".join(lines)
    if '"action": "tool"' in prompt:
        logger.warning("[llm] 智能搜索提示词里仍残留 action=tool 内容，请检查 get_music_search_system_prompt")
    return prompt



def create_chat_model(model_config: Any, show_think: bool = False) -> Any:
    """根据 chat_model 表的配置创建对应的聊天模型实例（ollama / online）。"""
    try:
        if model_config.type == "ollama":
            from langchain_ollama import ChatOllama
            logger.info(f"[llm] 创建Ollama模型: {model_config.model_name}")
            return ChatOllama(
                model=model_config.model_name,
                base_url=model_config.base_url,
                reasoning=show_think,
            )
        if model_config.type == "online":
            from langchain_openai import ChatOpenAI
            logger.info(f"[llm] 创建在线模型: {model_config.model_name}, base_url={model_config.base_url}")
            return ChatOpenAI(
                model=model_config.model_name,
                api_key=model_config.api_key,
                base_url=model_config.base_url,
                streaming=True,
                temperature=0.7,
            )
        logger.error(f"[llm] 不支持的模型类型: {model_config.type}")
        return None
    except Exception as e:
        logger.error(f"[llm] 创建聊天模型失败: {str(e)}")
        return None


def fallback_intent_extraction(prompt: str) -> Dict[str, Any]:
    """大模型不可用/解析失败时的降级意图提取（纯规则）。"""
    music_keywords = ["歌", "音乐", "歌曲", "歌手", "专辑", "唱", "听", "播放"]
    if not any(k in prompt for k in music_keywords):
        return {"action": "none", "is_music_related": False, "explanation": "未检测到音乐相关关键词",
                "search_type": "none", "search_keyword": "", "sql_condition": "", "join_tables": []}

    quoted = re.findall(r"[\"']([^\"']+)[\"']", prompt)
    if quoted:
        keyword = quoted[0]
    else:
        words = prompt
        for w in ("推荐", "搜索", "找", "听", "一些", "点"):
            words = words.replace(w, "")
        keyword = words.strip()[:50]

    return {
        "action": "search",
        "is_music_related": True,
        "explanation": f"搜索音乐关键词: {keyword}",
        "search_type": "song_name",
        "search_keyword": keyword,
        "sql_condition": "(song_name LIKE :keyword OR author_name LIKE :keyword OR label LIKE :keyword)",
        "join_tables": ["music_like"],
    }


def _strip_code_fence(text: str) -> str:
    """去掉大模型返回里的 ```json ... ``` 包裹。"""
    if "```json" in text:
        return text.split("```json")[1].split("```")[0]
    if "```" in text:
        return text.split("```")[1].split("```")[0]
    return text


async def generate_music_sql(
        prompt: str,
        model_config: Any,
        user_id: str,
        history: Optional[List[tuple]] = None,
        search_only: bool = False,
) -> Dict[str, Any]:
    """让大模型把自然语言转成音乐查询条件（NL2SQL）。

    返回 dict：{action, is_music_related, explanation, search_type, search_keyword,
               sql_condition, join_tables}
    Args:
        search_only: True 时使用「智能搜索专用提示词」（只有 action=search/none，没有工具调用规则），
                     music 模块传 True；agent 模块保持 False（需要 action=tool 的工具分支）。

    任何异常（模型创建失败、超时、返回不是 JSON）都会回落到 fallback_intent_extraction。
    """
    chat_model = create_chat_model(model_config, show_think=False)
    if chat_model is None:
        logger.warning("[llm] 模型不可用，使用规则降级提取")
        return fallback_intent_extraction(prompt)

    system_prompt = get_music_search_system_prompt(user_id) if search_only else get_music_system_prompt(user_id)
    messages = [("system", system_prompt)]
    if history:
        messages.extend(history)
    messages.append(("human", f"用户输入: {prompt}"))

    try:
        started = time.perf_counter()
        response = await chat_model.ainvoke(messages)
        elapsed_ms = (time.perf_counter() - started) * 1000
        text = response.content if hasattr(response, "content") else str(response)
        logger.info(f"[llm] NL2SQL 耗时 {elapsed_ms:.0f}ms，原始返回长度 {len(text)}")

        result = json.loads(_strip_code_fence(text).strip())
        if not isinstance(result, dict):
            raise ValueError("大模型返回的不是 JSON 对象")
        logger.info(f"[llm] NL2SQL 结果: {result}")
        return result
    except Exception as e:
        logger.error(f"[llm] NL2SQL 失败，使用规则降级提取: {str(e)}")
        return fallback_intent_extraction(prompt)


def validate_sql_condition(condition: Optional[str]) -> tuple:
    """校验大模型生成的 WHERE 条件（只读白名单）。

    Returns:
        (ok: bool, reason: str)
    """
    if not condition or not condition.strip():
        return False, "查询条件为空"

    cond = condition.strip()
    if len(cond) > MAX_CONDITION_LENGTH:
        return False, f"查询条件过长（>{MAX_CONDITION_LENGTH} 字符）"

    # 去掉 :keyword / :user_id 这类绑定占位符后再做词法检查
    probe = cond.replace(":keyword", " ").replace(":user_id", " ")
    if ";" in probe:
        return False, "查询条件里不允许出现分号"
    if "--" in probe or "/*" in probe or "#" in probe:
        return False, "查询条件里不允许出现注释"
    lowered = probe.lower()
    # 先剥掉字符串字面量（LIKE '%Call Me%' 这类内容不是 SQL 关键字），再做整词检查
    bare = _STRING_LITERAL_PATTERN.sub("''", lowered)
    for kw, pattern in _FORBIDDEN_KEYWORD_PATTERNS:
        if pattern.search(bare):
            return False, f"查询条件里不允许出现 {kw.upper()} 等写操作/危险函数"
    for pattern, name in _FORBIDDEN_PATTERNS:
        if pattern.search(bare):
            return False, f"查询条件里不允许出现{name}"

    # 表名白名单：出现 FROM/JOIN 时，后面的标识符必须是允许的表
    for m in re.finditer(r"\b(?:from|join)\s+([A-Za-z_][A-Za-z0-9_]*)", lowered):
        table = m.group(1)
        if table not in ALLOWED_TABLES:
            return False, f"查询条件里不允许访问表 {table}"

    return True, ""


def normalize_condition(condition: Optional[str]) -> str:
    """把大模型可能生成的旧式占位符统一成 :keyword。"""
    cond = condition or ""
    for placeholder in _LEGACY_PLACEHOLDERS:
        cond = cond.replace(placeholder, ":keyword")
    return cond.strip()
