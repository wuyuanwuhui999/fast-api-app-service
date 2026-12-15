"""VIP 歌曲的播放地址下发规则（music 模块与 agent 模块共用）—— B 方案。

规则（local_play_url 只在"当前用户有权播完整版"时才有值）：
- 会员（is_vip=True）           -> local_play_url = 完整播放地址（本地服务器地址）
- 非会员 且 need_vip=0（免费歌） -> local_play_url = 完整播放地址
- 非会员 且 need_vip=1（会员歌） -> local_play_url = None（前端用 local_preview_url 播放试听并弹购买提示），
                                   is_preview=True；试听地址在 local_preview_url 里原样返回

另外：play_url（第三方远程地址，可能失效）任何情况都不下发（见 music_repository 的字典构造里已去掉该字段）。

对外字段（ResultUtil 会转成驼峰）：
  need_vip            -> needVip         是否需要会员
  local_play_url      -> localPlayUrl    当前用户可播的完整地址；无权限时 null
  local_preview_url   -> localPreviewUrl 试听地址（非会员播这个）
  duration            -> duration        歌曲总时长（秒）
  is_preview          -> isPreview       是否未下发完整地址（非会员遇到会员歌时为 true）
"""
from typing import Any, Dict, Iterable, Optional


def mask_music_dict(music: Optional[Dict[str, Any]], is_vip: bool) -> Optional[Dict[str, Any]]:
    """按会员状态屏蔽单首歌的完整播放地址（就地修改并返回）。"""
    if not isinstance(music, dict):
        return music
    # 第三方远程地址一律不下发
    music.pop("play_url", None)
    if is_vip:
        return music

    need_vip = music.get("need_vip")
    try:
        need_vip = int(need_vip or 0)
    except (TypeError, ValueError):
        need_vip = 0
    if need_vip != 1:
        return music

    # B 方案：没有权限 -> localPlayUrl 置 None，前端拿 localPreviewUrl 试听
    music["local_play_url"] = None
    music["is_preview"] = True
    return music


def mask_music_list(music_list: Any, is_vip: bool) -> Any:
    """按会员状态屏蔽一组歌曲（列表或单个 dict，其它类型原样返回）。"""
    if isinstance(music_list, dict):
        return mask_music_dict(music_list, is_vip)
    if isinstance(music_list, (list, tuple)):
        for item in music_list:
            mask_music_dict(item, is_vip)
    return music_list


def has_any_vip_song(music_list: Iterable[Any]) -> bool:
    """列表里是否有会员专享歌曲（没有就不用查会员表）。"""
    for item in music_list or []:
        if isinstance(item, dict):
            try:
                if int(item.get("need_vip") or 0) == 1:
                    return True
            except (TypeError, ValueError):
                continue
    return False
