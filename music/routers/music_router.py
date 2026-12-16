from datetime import datetime

from fastapi import APIRouter, Depends, Query, Header, HTTPException, Path, Body
from typing import Literal, Optional, List

from common.utils.result_util import ResultEntity
from music.schemas.music_favorite_schema import FavoriteDirectoryCreateSchema, FavoriteDirectoryUpdateSchema
from music.schemas.music_query_schema import MusicQuerySchema
from music.schemas.music_record_schema import InsertMusicRecordSchema
from music.services.music_service import MusicService

router = APIRouter(
    prefix="/service/music",
    tags=["music"],
    responses={404: {"description": "Not found"}}
)


def get_user_id_from_header(x_user_id: str = Header(None, alias="X-User-Id")):
    """从网关传递的header中获取用户ID"""
    if not x_user_id:
        raise HTTPException(status_code=401, detail="未提供用户标识")
    return x_user_id


@router.get("/getKeywordMusic", response_model=ResultEntity)
async def get_keyword_music(
        current_user_id: str = Depends(get_user_id_from_header),
        music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取搜索框中推荐的一首音乐（热门优先）

    按 is_hot 降序取第一条音乐数据，用于搜索框推荐展示
    关联查询当前用户的点赞状态（is_like字段）

    Args:
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 单首音乐数据（包含 is_like 字段），如果无数据则返回失败
    """
    return await music_service.get_keyword_music(
        user_id=current_user_id
    )

# music/routers/music_router.py (追加部分)


@router.get("/getRecommendMusic", response_model=ResultEntity)
async def get_recommend_music(
    musicId: Optional[int] = Query(None, description="音乐ID（与 authorId 互斥）"),
    authorId: Optional[str] = Query(None, description="歌手ID（与 musicId 互斥）"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    猜你喜欢：根据 musicId 或 authorId 推荐音乐（前5条）

    传 musicId 时：按该歌曲 label 匹配（逗号分隔多标签任一命中）推荐；label 为空则按作者推荐
    传 authorId 时：按作者推荐
    两者互斥，必须且只能传一个

    Args:
        musicId: 音乐ID（与 authorId 互斥）
        authorId: 歌手ID（与 musicId 互斥）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 推荐音乐列表（前5条，含 isLike 点赞状态）
    """
    if musicId is not None and authorId is not None:
        raise HTTPException(status_code=400, detail="musicId 和 authorId 互斥，只能传一个")
    if musicId is None and authorId is None:
        raise HTTPException(status_code=400, detail="必须传入 musicId 或 authorId 其中一个")

    return await music_service.get_recommend_music(
        music_id=musicId,
        author_id=authorId,
        user_id=current_user_id
    )

@router.get("/getMusicCategory", response_model=ResultEntity)
async def get_music_category(
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取音乐分类列表

    查询 music_category 表，按 id 升序返回全部分类（大分类 classify + 小分类 category + 图片 img）

    Args:
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 分类列表
    """
    return await music_service.get_music_category()

@router.get("/getMusicListByCategoryId", response_model=ResultEntity)
async def get_music_list_by_category_id(
        categoryId: int = Query(..., description="分类ID"),
        pageNum: int = Query(1, ge=1, description="页码，从1开始"),
        pageSize: int = Query(10, ge=1, le=500, description="每页数量，最大500"),
        current_user_id: str = Depends(get_user_id_from_header),
        music_service: MusicService = Depends()
) -> ResultEntity:
    """
    根据分类ID分页获取音乐列表

    从 music_category_relation 表按 category_id 取出 music_id，
    再关联 music 表获取音乐详情（local_play_url 不为空的歌曲），
    并查询当前用户对每首音乐的点赞状态（is_like）

    Args:
        categoryId: 分类ID
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 分页音乐列表（包含 isLike 字段）
    """
    return await music_service.get_music_list_by_category_id(
        category_id=categoryId,
        user_id=current_user_id,
        page_num=pageNum,
        page_size=pageSize
    )

@router.get("/getMusicAuthorListByCategoryId", response_model=ResultEntity)
async def get_music_author_list_by_category_id(
        categoryId: int = Query(..., description="分类ID"),
        pageNum: int = Query(1, ge=1, description="页码，从1开始"),
        pageSize: int = Query(10, ge=1, le=500, description="每页数量，最大500"),
        current_user_id: str = Depends(get_user_id_from_header),
        music_service: MusicService = Depends()
) -> ResultEntity:
    """
    根据分类ID分页获取歌手列表

    从 music_authors 表中查询该分类下的所有歌手，
    统计每个歌手在 music 表中的歌曲数量，
    并查询当前用户对每个歌手的点赞状态（is_like）

    Args:
        categoryId: 分类ID
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 分页歌手列表
    """
    return await music_service.get_author_list_by_category_id(
        category_id=categoryId,
        user_id=current_user_id,
        page_num=pageNum,
        page_size=pageSize
    )

# music/routers/music_router.py (追加部分)

@router.get("/getMusicListByAuthorId", response_model=ResultEntity)
async def get_music_list_by_author_id(
        authorId: str = Query(..., description="歌手ID（对应 music 表的 author_id）"),
        pageNum: int = Query(1, ge=1, description="页码，从1开始"),
        pageSize: int = Query(10, ge=1, le=500, description="每页数量，最大500"),
        current_user_id: str = Depends(get_user_id_from_header),
        music_service: MusicService = Depends()
) -> ResultEntity:
    """
    根据歌手ID分页获取音乐列表

    查询该歌手下的所有歌曲，
    并查询当前用户对每首歌曲的点赞状态（is_like）

    Args:
        authorId: 歌手ID
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 分页音乐列表（包含 isLike 字段）
    """
    return await music_service.get_music_list_by_author_id(
        author_id=authorId,
        user_id=current_user_id,
        page_num=pageNum,
        page_size=pageSize
    )

@router.get("/getFavoriteAuthor", response_model=ResultEntity)
async def get_favorite_author(
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取当前用户喜欢的歌手列表

    根据当前登录用户ID查询歌手收藏表（music_author_like），
    再根据 author_id 关联查询歌手表（music_authors）获取歌手详情

    返回数据包含：
    - 歌手基本信息（id, author_id, author_name, category_id, avatar, type, country, birthday, identity, rank）
    - 不进行分页，返回所有收藏的歌手

    Args:
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 歌手列表（data为数组，total为总数）
    """
    return await music_service.get_favorite_authors(
        user_id=current_user_id
    )

@router.post("/insertFavoriteAuthor/{authorId}", response_model=ResultEntity)
async def insert_favorite_author(
    authorId: int = Path(..., description="歌手ID（关联 music_authors 表的 author_id 字段）"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    添加喜欢的歌手

    将当前用户与指定歌手建立喜欢关联，记录到 music_author_like 表中

    Args:
        authorId: 歌手ID
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 操作结果
            - 成功: data=1, msg="添加喜欢歌手成功"
            - 失败: data=None, msg="错误信息"
    """
    return await music_service.insert_favorite_author(
        user_id=current_user_id,
        author_id=authorId
    )


@router.delete("/deleteFavoriteAuthor/{authorId}", response_model=ResultEntity)
async def delete_favorite_author(
    authorId: int = Path(..., description="歌手ID（关联 music_authors 表的 author_id 字段）"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    取消喜欢的歌手

    删除当前用户与指定歌手的喜欢关联

    Args:
        authorId: 歌手ID
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 操作结果
            - 成功: data=1, msg="取消喜欢歌手成功"
            - 失败: data=None, msg="错误信息"
    """
    return await music_service.delete_favorite_author(
        user_id=current_user_id,
        author_id=authorId
    )

@router.get("/getMusicRecord", response_model=ResultEntity)
async def get_music_record(
    startDate: Optional[datetime] = Query(None, description="开始时间，格式yyyy-MM-dd HH:mm:ss"),
    endDate: Optional[datetime] = Query(None, description="结束时间，格式yyyy-MM-dd HH:mm:ss"),
    pageNum: int = Query(1, ge=1, description="页码，从1开始"),
    pageSize: int = Query(20, ge=1, le=500, description="每页数量，最大500"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取当前用户的音乐播放历史

    按音乐去重，返回每首音乐的最新播放记录和播放总次数

    核心逻辑：
    1. 获取用户指定时间范围内的所有播放记录
    2. 按 music_id 分组，每组取最新的一条记录（MAX(create_time)）
    3. 关联 music 表，获取音乐的完整信息
    4. 统计每首音乐在指定时间范围内的播放总次数（times字段）

    Args:
        startDate: 开始时间（可选）
        endDate: 结束时间（可选）
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 播放记录列表（包含 times 播放总次数字段）
    """
    return await music_service.get_music_record(
        user_id=current_user_id,
        start_date=startDate,
        end_date=endDate,
        page_num=pageNum,
        page_size=pageSize
    )

@router.post("/insertMusicRecord", response_model=ResultEntity)
async def insert_music_record(
    record_data: InsertMusicRecordSchema,
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    添加音乐播放记录

    用户播放音乐时，记录一条播放历史到 music_record 表

    Args:
        record_data: 播放记录请求参数（musicId, platform, version, device）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 新增记录的ID
    """
    return await music_service.insert_music_record(
        user_id=current_user_id,
        record_data=record_data
    )

@router.post("/insertMusicLike/{id}", response_model=ResultEntity)
async def insert_music_like(
    id: int = Path(..., description="音乐ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    添加音乐红心收藏

    用户收藏一首音乐，数据写入 music_like 表
    如果已收藏，返回提示信息

    Args:
        id: 音乐ID（路径参数）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 新增记录ID
    """
    return await music_service.insert_music_like(
        user_id=current_user_id,
        music_id=id
    )

@router.delete("/deleteMusicLike/{id}", response_model=ResultEntity)
async def delete_music_like(
    id: int = Path(..., description="音乐ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    取消音乐红心收藏

    取消用户对某首音乐的收藏

    Args:
        id: 音乐ID（路径参数）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 操作结果
    """
    return await music_service.delete_music_like(
        user_id=current_user_id,
        music_id=id
    )

@router.get("/getMusicLike", response_model=ResultEntity)
async def get_music_like_list(
    pageNum: int = Query(1, ge=1, description="页码，从1开始"),
    pageSize: int = Query(20, ge=1, le=500, description="每页数量，最大500"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取用户收藏的音乐列表（红心收藏）

    从 music_like 表查询用户所有收藏记录，关联 music 表获取音乐详情
    按收藏时间倒序排列

    Args:
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 收藏音乐列表
    """
    return await music_service.get_music_like_list(
        user_id=current_user_id,
        page_num=pageNum,
        page_size=pageSize
    )

@router.get("/searchMusic", response_model=ResultEntity)
async def search_music(
    keyword: str = Query(..., description="搜索关键词（支持歌曲名、歌手名、专辑名模糊匹配）"),
    pageNum: int = Query(1, ge=1, description="页码，从1开始"),
    pageSize: int = Query(20, ge=1, le=500, description="每页数量，最大500"),
    searchMode: Literal["normal", "smart"] = Query("normal", description="搜索模式：normal 普通模糊搜索（默认）/ smart 大模型智能搜索"),
    modelId: Optional[str] = Query(None, description="智能模式必填：chat_model 表里的模型ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    根据关键词搜索音乐

    在 music 表的 song_name、author_name、album_name 三个字段上执行模糊匹配
    返回结果包含当前用户是否已收藏该音乐（isFavorite 字段）

    Args:
        keyword: 搜索关键词
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        searchMode: normal（默认，原逻辑）/ smart（大模型智能搜索，失败自动降级 normal）
        modelId: 智能模式必填，查 chat_model 表决定用哪个模型
        说明：智能模式按 keyword 复用已生成的 SQL（同一关键词翻页只调一次大模型，不需要额外的会话ID）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 搜索结果列表（包含 isFavorite 字段）+ total；智能模式会在 msg 里说明是否复用了查询条件
    """
    return await music_service.search_music(
        user_id=current_user_id,
        keyword=keyword,
        page_num=pageNum,
        page_size=pageSize,
        search_mode=searchMode,
        model_id=modelId
    )

@router.get("/queryMusic", response_model=ResultEntity)
async def query_music(
    songName: Optional[str] = Query(None, description="歌曲名称（模糊匹配）"),
    authorName: Optional[str] = Query(None, description="歌手名称（模糊匹配）"),
    albumName: Optional[str] = Query(None, description="专辑名称（模糊匹配）"),
    language: Optional[str] = Query(None, description="语言（精确匹配）"),
    publishStart: Optional[datetime] = Query(None, description="发布日期起始（>=），格式yyyy-MM-dd"),
    label: Optional[str] = Query(None, description="标签（模糊匹配）"),
    pageNum: int = Query(1, ge=1, description="页码，从1开始"),
    pageSize: int = Query(20, ge=1, le=500, description="每页数量，最大500"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    多条件查询音乐列表

    支持按歌曲名、歌手名、专辑名、语言、发布日期起始、标签进行组合查询
    所有条件均为可选，返回结果包含当前用户是否已收藏该音乐（isFavorite 字段）

    Args:
        songName: 歌曲名称（模糊匹配）
        authorName: 歌手名称（模糊匹配）
        albumName: 专辑名称（模糊匹配）
        language: 语言（精确匹配）
        publishStart: 发布日期起始（>=）
        label: 标签（模糊匹配）
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 符合条件的音乐列表（包含 isFavorite 字段）
    """
    # 构建查询参数对象
    query_params = MusicQuerySchema(
        songName=songName,
        authorName=authorName,
        albumName=albumName,
        language=language,
        publishStart=publishStart,
        label=label,
        pageNum=pageNum,
        pageSize=pageSize
    )

    return await music_service.query_music(
        user_id=current_user_id,
        query_params=query_params
    )

@router.get("/getMusicAuthorCategory", response_model=ResultEntity)
async def get_music_author_category(
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取歌手分类列表

    获取所有可用的歌手分类，用于前端展示歌手分类导航
    只返回 disabled = 0 的分类，按 rank 降序排列

    Args:
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 歌手分类列表
    """
    return await music_service.get_author_category_list()

@router.get("/getFavoriteDirectory", response_model=ResultEntity)
async def get_favorite_directory(
    musicId: Optional[int] = Query(None, description="要检查的音乐ID（可不传，不传时 checked 全为 0）"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    获取用户的音乐收藏夹列表

    查询当前用户的所有收藏夹，统计每个收藏夹中的音乐总数，
    检查指定音乐是否在各收藏夹中，获取每个收藏夹的封面图

    Args:
        musicId: 要检查的音乐ID（可不传；不传时 checked 全为 0）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 收藏夹列表（包含 total, checked, cover 字段）
    """
    return await music_service.get_favorite_directory_list(
        user_id=current_user_id,
        music_id=musicId
    )


@router.post("/insertFavoriteDirectory", response_model=ResultEntity)
async def create_favorite_directory(
    request: FavoriteDirectoryCreateSchema,
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    创建音乐收藏夹

    Args:
        request: 创建收藏夹请求参数
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 创建的收藏夹
    """
    return await music_service.create_favorite_directory(
        user_id=current_user_id,
        name=request.name
    )


@router.delete("/deleteFavoriteDirectory/{directoryId}", response_model=ResultEntity)
async def delete_favorite_directory(
    directoryId: int = Path(..., description="收藏夹ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    删除音乐收藏夹

    删除收藏夹的同时会删除收藏夹中的所有音乐关联

    Args:
        directoryId: 收藏夹ID
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 操作结果
    """
    return await music_service.delete_favorite_directory(
        user_id=current_user_id,
        directory_id=directoryId
    )

@router.get("/getMusicListByFavoriteId", response_model=ResultEntity)
async def get_music_list_by_favorite_id(
    favoriteId: int = Query(..., description="收藏夹ID"),
    pageNum: int = Query(1, ge=1, description="页码，从1开始"),
    pageSize: int = Query(20, ge=1, le=500, description="每页数量，最大500"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    根据收藏夹ID获取音乐列表

    获取指定收藏夹内的音乐列表，验证收藏夹属于当前用户，
    返回结果包含用户是否已红心收藏该音乐（isLike字段）

    Args:
        favoriteId: 收藏夹ID
        pageNum: 页码，从1开始
        pageSize: 每页数量，最大500
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 音乐列表（包含 isLike 字段）
    """
    return await music_service.get_music_list_by_favorite_id(
        user_id=current_user_id,
        favorite_id=favoriteId,
        page_num=pageNum,
        page_size=pageSize
    )


@router.put("/updateFavoriteDirectory", response_model=ResultEntity)
async def update_favorite_directory(
    update_data: FavoriteDirectoryUpdateSchema,
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    更新收藏夹名称

    仅允许用户修改自己的收藏夹名称

    Args:
        update_data: 更新请求参数（id, name）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 受影响行数（1成功，0失败）
    """
    return await music_service.update_favorite_directory(
        user_id=current_user_id,
        update_data=update_data
    )


@router.get("/isMusicFavorite/{musicId}", response_model=ResultEntity)
async def is_music_favorite(
    musicId: int = Path(..., description="音乐ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    查询音乐是否已被当前用户收藏

    检查该音乐是否在用户的任意收藏夹中

    Args:
        musicId: 音乐ID（路径参数）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 收藏数量（>0表示已收藏）
    """
    return await music_service.is_music_favorite(
        user_id=current_user_id,
        music_id=musicId
    )


@router.post("/insertMusicFavorite/{musicId}", response_model=ResultEntity)
async def insert_music_favorite(
    musicId: int = Path(..., description="音乐ID"),
    favoriteIds: List[int] = Body(..., description="收藏夹ID列表"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    将音乐添加到收藏夹

    先删除该音乐在所有收藏夹中的记录，再批量插入新的收藏记录
    如果传入空列表，则清空该音乐的所有收藏

    Args:
        musicId: 音乐ID（路径参数）
        favoriteIds: 收藏夹ID列表（Body数组）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 新增的收藏记录数
    """
    return await music_service.insert_music_favorite(
        user_id=current_user_id,
        music_id=musicId,
        favorite_ids=favoriteIds
    )


@router.get("/getMusicDetail", response_model=ResultEntity)
async def get_music_detail(
    musicId: int = Query(..., description="音乐ID"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    按歌曲 id 查询歌曲详情（播放页用）

    分类列表 / 搜索接口不再返回播放地址，播放地址统一由本接口下发；接口不返回 playUrl（第三方远程地址）：

    - 歌曲 need_vip=0（免费）：返 localPlayUrl（本地服务器上的完整播放地址）
    - 歌曲 need_vip=1 且当前用户是有效会员（music_user_vip：is_forever=1 或 expire_time > now()）：
      返 localPlayUrl（完整播放地址）
    - 歌曲 need_vip=1 且当前用户不是会员：**localPlayUrl 为 null**，isPreview=true，
      localPreviewUrl 里给试听地址 —— 前端发现 localPlayUrl 为空就播 localPreviewUrl 并提示购买会员

    Args:
        musicId: 音乐ID（Query 参数）
        current_user_id: 当前登录用户ID（由网关透传）
        music_service: 音乐服务实例

    Returns:
        ResultEntity: 歌曲详情（含 duration / needVip / isPreview / isLike）
    """
    return await music_service.get_music_detail(
        music_id=musicId,
        user_id=current_user_id
    )


@router.get("/getUserVipInfo", response_model=ResultEntity)
async def get_user_vip_info(
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    查询当前用户最近一次会员情况（套餐 / 到期时间 / 是否会员 / 是否过期）

    前端展示「是否会员、是否已过期、会员过期时间、过期多少天」都用这个接口：

    - isVip：是否为有效会员（isForever=1 或 expireTime > 当前时间）
    - isExpired：会员是否已过期（有过会员记录但 expireTime 已过）
    - expireTime：会员到期时间（yyyy-MM-dd HH:mm:ss；永久会员为 9999-12-31 23:59:59）
    - packageId / packageName：最近一次购买的套餐
    - 过期多少天由前端按 expireTime 与当前时间计算（服务端不返回天数）

    没有会员记录时：isVip=false, isExpired=false，其余字段为 null。

    Returns:
        ResultEntity: {isVip, isExpired, isForever, vipLevel, startTime, expireTime,
                       packageId, packageName, lastOrderNo}
    """
    return await music_service.get_user_vip_info(user_id=current_user_id)


@router.get("/getVipPackageList", response_model=ResultEntity)
async def get_vip_package_list(
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    查询会员套餐列表（月度套餐 / 季度套餐 / 年度套餐…）

    只返回上架（status=1）的套餐，按 sort 升序、id 升序。
    不依赖用户身份（无需 X-User-Id）。

    返回字段：id、name、packageType（duration/forever）、price、originalPrice（划线价）、
    durationDays、description、benefit（权益说明，数组）、isRecommend、sort、status

    Returns:
        ResultEntity: 套餐列表（total=条数）
    """
    return await music_service.get_vip_package_list()


@router.post("/createVipOrder", response_model=ResultEntity)
async def create_vip_order(
    packageId: int = Query(..., description="套餐ID（getVipPackageList 返回的 id）"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    创建会员订单（待支付）

    只允许购买上架（status=1）的套餐；订单里存套餐名/价格/天数的快照。
    本接口不改会员状态，拿到 orderNo 后调用 payVipOrder 完成支付。

    Returns:
        ResultEntity: {orderNo, payStatus=0, price, packageId, packageName, durationDays, ...}
    """
    return await music_service.create_vip_order(
        user_id=current_user_id,
        package_id=packageId
    )


@router.post("/payVipOrder", response_model=ResultEntity)
async def pay_vip_order(
    orderNo: str = Query(..., description="订单号（createVipOrder 返回的 orderNo）"),
    current_user_id: str = Depends(get_user_id_from_header),
    music_service: MusicService = Depends()
) -> ResultEntity:
    """
    支付会员订单（mock 支付，直接成功）并开通/续费会员

    到期时间（续费叠加）：
      base = max(now(), 当前 expireTime)；newExpire = base + 套餐 durationDays
      - 还没过期：在原到期时间上继续加（剩 10 天 + 月度 30 天 = 剩 40 天）
      - 已过期 / 首次购买：从现在开始算
      - 永久会员 / 永久套餐：保持永久，不叠加

    订单已支付时接口幂等（返回当前状态，不会重复叠加）；本项目不支持退款。

    Returns:
        ResultEntity: {orderNo, payStatus=1, payType=mock, payTime, price, durationDays,
                       isVip, isExpired, isForever, vipLevel, startTime, expireTime, lastOrderNo, ...}
    """
    return await music_service.pay_vip_order(
        user_id=current_user_id,
        order_no=orderNo
    )
