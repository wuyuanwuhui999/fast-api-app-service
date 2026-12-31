"""VIP 歌曲的播放地址下发规则（music 模块与 agent 模块共用）—— B 方案 + 单曲购买。

规则（local_play_url 只在"当前用户有权播完整版"时才有值）：
- 会员（is_vip=True）                    -> local_play_url = 完整播放地址（本地服务器地址）
- 已购买该单曲（music_id ∈ purchased）   -> local_play_url = 完整播放地址（单曲购买永久有效）
- need_vip=0（免费歌）                    -> local_play_url = 完整播放地址
- 其余（非会员、未购买、need_vip=1）      -> local_play_url = None（前端用 local_preview_url 播放试听并弹购买提示），
                                            is_preview=True；试听地址在 local_preview_url 里原样返回

另外：play_url（第三方远程地址，可能失效）任何情况都不下发（见 music_repository 的字典构造里已去掉该字段）。

对外字段（ResultUtil 会转成驼峰）：
  need_vip            -> needVip         是否需要会员
  local_play_url      -> localPlayUrl    当前用户可播的完整地址；无权限时 null
  local_preview_url   -> localPreviewUrl 试听地址（非会员播这个）
  duration            -> duration        歌曲总时长（秒）
  is_preview          -> isPreview       是否未下发完整地址（无权限遇到会员歌时为 true）
"""
from typing import Any, Dict, Iterable, Optional, Set


def _music_id(music: Dict[str, Any]) -> Optional[int]:
    value = music.get("id")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _need_vip(music: Dict[str, Any]) -> int:
    try:
        return int(music.get("need_vip") or 0)
    except (TypeError, ValueError):
        return 0


def mask_music_dict(music: Optional[Dict[str, Any]], is_vip: bool,
                    purchased_ids: Optional[Iterable[int]] = None) -> Optional[Dict[str, Any]]:
    """按「会员 + 已购单曲」屏蔽单首歌的完整播放地址（就地修改并返回）。

    purchased_ids：当前用户已购买的单曲 id 集合（None 表示没有已购记录）。
    """
    if not isinstance(music, dict):
        return music
    # 第三方远程地址一律不下发
    music.pop("play_url", None)
    if is_vip:
        return music
    if _need_vip(music) != 1:
        return music
    if purchased_ids:
        mid = _music_id(music)
        ids = purchased_ids if isinstance(purchased_ids, (set, frozenset)) else set(purchased_ids)
        if mid is not None and mid in ids:
            return music  # 已购买该单曲：永久可播完整版

    # B 方案：没有权限 -> localPlayUrl 置 None，前端拿 localPreviewUrl 试听
    music["local_play_url"] = None
    music["is_preview"] = True
    return music


def mask_music_list(music_list: Any, is_vip: bool,
                    purchased_ids: Optional[Iterable[int]] = None) -> Any:
    """按会员状态 + 已购单曲屏蔽一组歌曲（列表或单个 dict，其它类型原样返回）。"""
    if isinstance(music_list, dict):
        return mask_music_dict(music_list, is_vip, purchased_ids)
    if isinstance(music_list, (list, tuple)):
        purchased: Optional[Set[int]] = set(purchased_ids) if purchased_ids else None
        for item in music_list:
            mask_music_dict(item, is_vip, purchased)
    return music_list


def has_any_vip_song(music_list: Iterable[Any]) -> bool:
    """列表里是否有会员专享歌曲（没有就不用查会员表 / 已购表）。"""
    for item in music_list or []:
        if isinstance(item, dict) and _need_vip(item) == 1:
            return True
    return False


def collect_vip_music_ids(music_list: Iterable[Any]) -> Set[int]:
    """列表里需要权限（need_vip=1）的歌曲 id 集合（批量查已购用）。"""
    ids: Set[int] = set()
    for item in music_list or []:
        if isinstance(item, dict) and _need_vip(item) == 1:
            mid = _music_id(item)
            if mid is not None:
                ids.add(mid)
    return ids
