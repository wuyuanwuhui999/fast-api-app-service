"""token 与 userId 在 Redis 中的映射（网关校验 / 登录态管理）。

为什么不用 token 原串当 key：
- JWT 普遍 200~400 字符，直接做 key 每个登录态就要几百字节，登录态一多 Redis 内存吃得很厉害；
- 这里统一用 **md5(token) 的 32 位十六进制** 作为 key（固定长度、与 token 等长无关），
  Redis 里只存 userId，不存原始 token（Redis 被读到也拿不到可用凭证）；
- md5 只做「键派生」，安全性不依赖它的抗碰撞性：网关是**先校验 JWT 签名**再查 Redis 的。

key 约定（Spring 项目 common/utils/TokenRedisKeys.java 完全一致，两个项目共用一个 Redis）：
- 登录态：  login_token:{md5(token)}  -> value = userId，TTL = token 有效期
- 黑名单：  black_list_user:{userId}  -> value = 任意（存在即视为禁用）
"""
import hashlib
import os
import threading

import redis

REDIS_URL = os.getenv("REDIS_URL") or "redis://localhost:6379/0"

TOKEN_KEY_PREFIX = "login_token:"
BLACKLIST_KEY_PREFIX = "black_list_user:"

# token 默认有效期 30 天（与 common/utils/jwt_util.create_access_token 的 default_expire_days 一致）
DEFAULT_TOKEN_TTL_SECONDS = 30 * 24 * 3600

_client = None
_lock = threading.Lock()


def get_redis() -> "redis.Redis":
    """懒加载的 Redis 客户端（decode_responses=True，取出来的就是 str）"""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    return _client


def token_md5(token: str) -> str:
    """token -> 32 位小写 md5 十六进制（与 Spring DigestUtils.md5DigestAsHex 结果一致）"""
    return hashlib.md5(token.encode("utf-8")).hexdigest()


def token_key(token: str) -> str:
    """登录态 key：login_token:{md5(token)}"""
    return TOKEN_KEY_PREFIX + token_md5(token)


def blacklist_key(user_id: str) -> str:
    """黑名单 key：black_list_user:{userId}"""
    return BLACKLIST_KEY_PREFIX + str(user_id)


def save_login_token(token: str, user_id: str, ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS) -> None:
    """登录/换 token 时写入：key = md5(token)，value = userId"""
    if not token or not user_id:
        return
    get_redis().setex(token_key(token), ttl_seconds, str(user_id))


def remove_login_token(token: str) -> None:
    """登出 / 换新 token 时把旧 token 从 Redis 移除"""
    if not token:
        return
    get_redis().delete(token_key(token))


def is_token_valid(token: str, user_id: str) -> bool:
    """网关校验：token 在 Redis 中存在且值等于 userId，并且 userId 不在黑名单中"""
    if not token or not user_id:
        return False
    try:
        client = get_redis()
        # 1) 黑名单（userId 维度）
        if client.exists(blacklist_key(user_id)):
            return False
        # 2) 登录态（md5(token) -> userId）
        stored = client.get(token_key(token))
        return stored is not None and str(stored) == str(user_id)
    except Exception:
        # Redis 异常时按校验失败处理（与 Spring 侧行为一致），并让上层记录日志
        raise
