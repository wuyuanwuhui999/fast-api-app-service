"""VIP 歌曲的播放地址屏蔽（music 模块与 agent 模块共用）。

规则：
- 会员（is_vip=True）          -> 原样返回，local_play_url 就是完整地址
- 非会员 且 need_vip=0（免费歌）-> 原样返回
- 非会员 且 need_vip=1（会员歌）-> local_play_url 换成 local_preview_url（试听地址），
                                  并标记 is_preview=True；**完整地址绝不下发**
  （试听地址为空时把 local_play_url 置 None，同样不下发完整地址）

对外字段（ResultUtil 会转成驼峰）：
  need_vip            -> needVip       是否需要会员
  local_play_url      -> localPlayUrl  当前用户可用的播放地址（可能是试听地址）
  local_preview_url   -> localPreviewUrl 试听地址（原值，前端可自行判断）
  duration            -> duration      歌曲总时长（秒）
  is_preview          -> isPreview     本次返回的是否试听地址
"""
from typing import Any, Dict, Iterable, List, Optional


def mask_music_dict(music: Optional[Dict[str, Any]], is_vip: bool) -> Optional[Dict[str, Any]]:
    """按会员状态屏蔽单首歌的完整播放地址（就地修改并返回）。"""
    if not isinstance(music, dict) or is_vip:
        return music

    need_vip = music.get("need_vip")
    try:
        need_vip = int(need_vip or 0)
    except (TypeError, ValueError):
        need_vip = 0
    if need_vip != 1:
        return music

    preview = music.get("local_preview_url")
    music["local_play_url"] = preview if preview else None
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
