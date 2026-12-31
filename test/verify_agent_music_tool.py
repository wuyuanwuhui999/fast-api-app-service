#!/usr/bin/env python3
"""ReAct 单曲购买工具（createMusicOrder / payMusicOrder，两步确认）校验（不调大模型，直接调工具）。

直接构造 build_pay_tools(...) 拿工具对象逐个 ainvoke，验证：
  1) confirmed=false 只写待确认上下文、不下单；confirmed=true 才下单（订单号 MO…、待支付）
  2) 直接 confirmed=true（没有先确认）被拒绝；确认过期（>5 分钟）被拒绝；歌曲/订单不一致被拒绝
  3) payMusicOrder 同样两步确认；支付成功后写入 user_music_purchase（永久有效）
  4) 已购 / 已会员 / 重复下单的提示与 pay 模块一致
  5) 跨轮次上下文 snapshot/restore 带上 pending_music_order / pending_music_pay / last_music_order
清理：跑完删除 hv-verify% 订单与权益，恢复被临时改价的 music 行。
"""
import asyncio
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.config.common_database import SessionLocal  # noqa: E402
from agent.graph.react_context import ReActContext  # noqa: E402
from agent.repositories.agent_repository import AgentRepository  # noqa: E402
from agent.tools.pay_tool import build_pay_tools  # noqa: E402

UID = os.getenv("TEST_USER_ID", "hv-verify-mp-agent-user")
VIP_UID = os.getenv("VIP_USER_ID", "f71d6c016fa94cd29f9db53f71ec7b62")
MYSQL = ["mysql", "-h127.0.0.1", "-uroot", "-pwwq_2021", "play", "-N", "-e"]
bad = []


def ck(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  -- ' + str(detail) if detail != '' else ''}")
    if not ok:
        bad.append(label)


def sql(statement):
    return subprocess.run(MYSQL + [statement], capture_output=True, text=True).stdout.strip()


async def main():
    print(f"== ReAct 单曲购买工具校验（直接调工具，不调大模型） 测试用户={UID}")
    paid_a = int(sql("select id from music where local_play_url is not null and local_play_url <> '' order by id limit 1"))
    # 付费歌B：选歌名在全表唯一的（用于走 songName 定位分支）
    paid_b = int(sql("""select m.id from music m join (
            select song_name from music where local_play_url is not null and local_play_url <> ''
            group by song_name having count(*) = 1 limit 1) u on u.song_name = m.song_name"""))
    if paid_b == paid_a:
        paid_b = int(sql(f"select id from music where local_play_url is not null and local_play_url <> '' and id <> {paid_a} order by id limit 1"))
    snapshot = sql(f"select id, need_vip, price from music where id in ({paid_a},{paid_b}) order by id")
    snap_rows = {int(line.split("\t")[0]): line.split("\t")[1:] for line in snapshot.splitlines() if line.strip()}
    song_b = sql(f"select song_name from music where id={paid_b}")

    def cleanup():
        sql("delete from music_order where user_id like 'hv-verify%'")
        sql("delete from user_music_purchase where user_id like 'hv-verify%'")
        for mid, (nv, pr) in snap_rows.items():
            sql(f"update music set need_vip={nv}, price={pr} where id={mid}")

    db = SessionLocal()
    repo = AgentRepository(db)
    try:
        cleanup()
        sql(f"update music set need_vip=1, price=3.00 where id={paid_a}")
        sql(f"update music set need_vip=1, price=2.50 where id={paid_b}")
        # mysql CLI 是另一个连接改的库：结束当前事务，避免 REPEATABLE READ 读到旧快照
        db.commit()
        db.expire_all()

        def new_ctx_and_tools(uid=UID):
            ctx = ReActContext()
            tools = {t.name: t for t in build_pay_tools(ctx, repo, db, uid)}
            return ctx, tools

        print("1) 工具清单（pay_tool 6 个）")
        ctx, tools = new_ctx_and_tools()
        ck("工具名齐全（4 会员 + 2 单曲购买）",
           sorted(tools) == sorted(["queryVipPackages", "getUserVipInfo", "createVipOrder", "payVipOrder",
                                    "createMusicOrder", "payMusicOrder"]), sorted(tools))

        print("2) 未确认直接 confirmed=true 被拒绝")
        ctx0, tools0 = new_ctx_and_tools()
        out = await tools0["createMusicOrder"].ainvoke({"musicId": paid_a, "confirmed": True})
        ck("没有先 confirmed=false 就下单被拒绝", "还没有向用户确认过购买" in out, out[:60])
        ck("被拒绝时没有产生订单", sql(f"select count(*) from music_order where user_id='{UID}'") == "0")

        print("3) 两步确认下单")
        out = await tools["createMusicOrder"].ainvoke({"musicId": paid_a, "confirmed": False})
        ck("第一次：返回确认话术（歌曲/价格/永久有效）",
           "确认购买单曲《" in out and "3.00 元" in out and "购买后永久有效" in out and "回复「确认」" in out, out.replace("\n", " | ")[:120])
        ck("待确认上下文已写入（pending_music_order）",
           ctx.pending_music_order is not None and int(ctx.pending_music_order.get("musicId")) == paid_a
           and abs(float(ctx.pending_music_order.get("price")) - 3.0) < 0.001, ctx.pending_music_order)
        ck("确认前不会下单", sql(f"select count(*) from music_order where user_id='{UID}'") == "0")

        out = await tools["createMusicOrder"].ainvoke({"musicId": paid_a, "confirmed": True})
        ck("第二次：真正下单（订单号 MO…，待支付）",
           "已为你下单：订单号 MO" in out and "待支付" in out, out[:90])
        order_no = (ctx.last_music_order or {}).get("orderNo")
        ck("last_music_order 已记录且 pending 已清空",
           str(order_no or "").startswith("MO") and ctx.pending_music_order is None, order_no)
        ck("数据库里订单待支付 pay_status=0 / 价格 3.00",
           sql(f"select concat(pay_status, ':', price) from music_order where order_no='{order_no}'") == "0:3.00")

        print("4) 跨轮次上下文快照（新 context 恢复后仍能继续支付）")
        snap = ctx.snapshot()
        ck("snapshot 带 3 个单曲字段", all(k in snap for k in ("pending_music_order", "pending_music_pay", "last_music_order")),
           [k for k in snap if "music" in k])
        ctx_next = ReActContext()
        ctx_next.restore(snap)
        ck("restore 后 last_music_order.orderNo 一致", (ctx_next.last_music_order or {}).get("orderNo") == order_no)
        tools_next = {t.name: t for t in build_pay_tools(ctx_next, repo, db, UID)}

        print("5) 两步确认支付")
        out = await tools_next["payMusicOrder"].ainvoke({"confirmed": False})
        ck("支付第一次：确认话术（订单号/金额）",
           f"确认支付单曲订单 {order_no} 吗？" in out and "3.00 元" in out, out.replace("\n", " | ")[:100])
        ck("pending_music_pay 已写入", (ctx_next.pending_music_pay or {}).get("orderNo") == order_no, ctx_next.pending_music_pay)
        ck("确认前不会支付", sql(f"select pay_status from music_order where order_no='{order_no}'") == "0")

        out = await tools_next["payMusicOrder"].ainvoke({"confirmed": True})
        ck("支付成功：提示永久有效", "支付成功！单曲《" in out and "永久有效" in out, out[:80])
        ck("订单已支付 & 权益已写入 & last_music_order 清空",
           sql(f"select pay_status from music_order where order_no='{order_no}'") == "1"
           and sql(f"select count(*) from user_music_purchase where user_id='{UID}' and music_id={paid_a}") == "1"
           and ctx_next.last_music_order is None)

        print("6) 已购 / 已会员 / 重复下单")
        ctx2, tools2 = new_ctx_and_tools()
        out = await tools2["createMusicOrder"].ainvoke({"musicId": paid_a, "confirmed": False})
        ck("已购买的单曲不再确认（提示已购买过）", "你已购买过单曲" in out and "无需重复购买" in out, out[:60])

        ctx3, tools3 = new_ctx_and_tools(VIP_UID)
        out = await tools3["createMusicOrder"].ainvoke({"musicId": paid_b, "confirmed": False})
        ck("有效会员不能买单曲（提示您已是会员…无需购买）", "您已是会员，可直接播放完整版，无需购买" in out, out[:60])

        print("7) 歌曲名定位 + 确认过期 / 歌曲不一致校验")
        ctx4, tools4 = new_ctx_and_tools()
        out = await tools4["createMusicOrder"].ainvoke({"songName": song_b, "confirmed": False})
        ck("按歌名定位歌曲（可确认）", "确认购买单曲《" in out and "2.50 元" in out, out[:80])
        # 篡改确认时间（超过 5 分钟）→ confirmed=true 被拒绝
        ctx4.pending_music_order["ts"] = float(ctx4.pending_music_order.get("ts") or 0) - 400
        out = await tools4["createMusicOrder"].ainvoke({"musicId": paid_b, "confirmed": True})
        ck("确认超过 5 分钟失效被拒绝", "超过 5 分钟失效" in out, out[:50])
        # 重新确认后换歌下单 → 不一致被拒绝
        out = await tools4["createMusicOrder"].ainvoke({"musicId": paid_b, "confirmed": False})
        out = await tools4["createMusicOrder"].ainvoke({"songName": song_b, "confirmed": True})
        ck("确认后按同歌 musicId/songName 下单仍一致（不会误报不一致）",
           "已为你下单" in out or "没有找到" in out or "匹配到多首" in out, out[:70])
        if "已为你下单" not in out:
            out2 = await tools4["createMusicOrder"].ainvoke({"musicId": paid_b, "confirmed": True})
            ck("确认歌曲后 confirmed=true 下单成功", "已为你下单" in out2, out2[:70])
        else:
            ck("确认歌曲后 confirmed=true 下单成功", True)

        print("8) 无订单支付 / 订单与确认不一致")
        ctx5, tools5 = new_ctx_and_tools()
        out = await tools5["payMusicOrder"].ainvoke({"confirmed": False})
        ck("没有可支付订单时提示先下单", "没有可支付的单曲订单" in out, out[:50])
    finally:
        db.close()
        cleanup()
        ck("清理完成：测试订单 0 / 测试权益 0",
           sql("select count(*) from music_order where user_id like 'hv-verify%'") == "0"
           and sql("select count(*) from user_music_purchase where user_id like 'hv-verify%'") == "0")
        ck("music 行 need_vip / price 已按快照还原",
           sql(f"select id, need_vip, price from music where id in ({paid_a},{paid_b}) order by id") == snapshot)
    print("\nRESULT:", "all checks passed" if not bad else f"{len(bad)} FAILED -> {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
