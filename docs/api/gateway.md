# gateway 网关模块

> 服务名：gateway-service | 端口：4009 | 统一入口

## 概述

自研 FastAPI 网关，是系统唯一对外入口。职责：路由转发、JWT 校验、异步请求日志。**网关不暴露业务接口，也不调用业务模块内部逻辑**，只做反向代理转发。

## 路由规则

URL 格式 `/service/{模块名}/**`，按 `SERVICE_MAPPING` 映射到 `{模块名}-service`（优先本地端口，Nacos 兜底）：

| 路径前缀 | 目标服务 | 端口 |
|----------|----------|------|
| /service/movie/** | movie-service | 4001 |
| /service/music/** | music-service | 4002 |
| /service/social/** | social-service | 4003 |
| /service/circle/** | circle-service | 4004 |
| /service/user/** | user-service | 4005 |
| /service/chat/** | chat-service | 4006 |
| /service/tenant/** | tenant-service | 4007 |
| /service/prompt/** | prompt-service | 4008 |
| /service/agent/** | agent-service | 4010 |
| /service/company/** | company-service | 4011 |

## WebSocket 代理

网关为以下 WebSocket 路径做反向代理（认证通过 `?token=` 参数）：

| WebSocket 路径 | 目标服务 |
|----------------|----------|
| /service/chat/ws/chat | chat-service |
| /service/agent/ws/chat | agent-service |
| /service/circle/ws | circle-service |

## 鉴权（AuthMiddleware）

### HTTP 鉴权流程

1. 白名单路径直接放行（见下表）。
2. 从请求头读取 `Authorization: Bearer <token>`。
3. 用 JWT（`SECRET_KEY` + `ALGORITHM`）解析 token → 从 `sub` 解析出 `id`。
4. **Redis 校验（登录态）**：`GET login_token:{md5(token)}` 必须存在且值等于该 `id`；并且 `black_list_user:{id}` 不存在（黑名单）。任一不满足 → 401。
   - 为什么要 md5：JWT 200~400 字符，直接当 key 太占内存；md5 固定 32 位十六进制，Redis 里只存 userId、不存原始 token（两个项目共用一个 Redis，key 约定完全一致，token 可跨项目互认）
4. 将 `id` 写入请求头 `X-User-Id`（`request.state.user_id`），转发给下游。
5. 无 token / token 无效 → 返回 401。

### 鉴权白名单

| 方法 | 路径 |
|------|------|
| POST | /service/user/register |
| POST | /service/user/login |
| POST | /service/user/loginByEmail |
| POST | /service/user/vertifyUser |
| POST | /service/user/sendEmailVertifyCode |
| POST | /service/user/resetPassword |

### WebSocket 鉴权

1. token 从查询参数 `?token=...` 获取（需 `Bearer ` 前缀）。
2. 解析出 userId 后，把 `X-User-Id` 加入目标 WebSocket URL 的查询参数，转发给下游服务。

## 请求日志（LogMiddleware）

- 记录每个请求/响应（路径、方法、userId、耗时、响应体）。
- 异步写入数据库（`asyncio.create_task`），不阻塞响应。
- 排除 `/health`、`/metrics`、`/favicon.ico`。

## JWT 配置（环境变量）

- `SECRET_KEY`、`ALGORITHM`（默认 HS256）
- `ACCESS_TOKEN_EXPIRE_MINUTES`

## 涉及的表结构

> 数据库：MySQL `127.0.0.1:3306/play`（root）。以下为本模块接口读写涉及的表结构。

### 1. log（网关请求日志表）

| 字段 | 类型 | 空 | 键 | 说明 |
|------|------|-----|------|------|
| id | varbinary(32) | 否 | 主键 | 主键ID |
| request_id | varchar(64) | 否 | 索引 | 请求唯一ID |
| user_id | varchar(50) | 是 |  | 用户ID |
| path | varchar(500) | 否 |  | 请求路径 |
| method | varchar(10) | 否 |  | HTTP方法 |
| query_params | text | 是 |  | 查询参数 |
| request_body | longtext | 是 |  | 请求体 |
| request_headers | text | 是 |  | 请求头 |
| client_ip | varchar(50) | 是 |  | 客户端IP |
| response_status | int | 是 |  | 响应状态码 |
| response_body | longtext | 是 |  | 响应体 |
| response_headers | text | 是 |  | 响应头 |
| execute_time | bigint | 是 |  | 执行时间(毫秒) |
| create_time | datetime | 否 |  | 创建时间 |
| update_time | datetime | 是 |  | 更新时间 |
| error_message | text | 是 |  | 错误信息 |

