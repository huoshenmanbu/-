"""六爻规则及可追溯的本地解读。"""
from datetime import timedelta

from upstream import analyze, paipan_at, toss_six
from upstream.ganzhi import month_branch_at

RULE_VERSION = "xuanjing-817a86e/wealth-v1"
MARKET_VERSION = "csi500-sma20-5sessions-v1"


def read_hexagram(moment, values=None):
    coins = toss_six() if values is None else None
    if coins is not None:
        values = [throw["value"] for throw in coins]
    chart = paipan_at(values, moment)
    chart.pop("moment")
    chart["si_zhu"].pop("effective_day")
    reading = analyze(chart, topic="wealth")
    buffer = timedelta(minutes=30)
    boundary = month_branch_at(moment - buffer) != month_branch_at(moment + buffer)
    yong = reading["yong_shen"]
    if yong is None:
        reason = "当前卦盘未定位到用神。"
    elif yong["source"] == "fu_shen":
        reason = "求财按妻财取用。本卦妻财未明现，取本宫妻财伏神。"
    elif yong["multiple"]:
        reason = "求财按妻财取用。妻财多现时，优先取动爻，再依临世、临应、爻位由低到高择一。"
    else:
        reason = "求财按妻财取用。本卦仅一处妻财明现。"
    return {
        "version": RULE_VERSION,
        "cast_at": moment.isoformat(timespec="seconds") + "+08:00",
        "values": values,
        "coins": coins,
        "chart": chart,
        "level": reading["level"],
        "yong": yong,
        "reason": reason,
        "factors": reading["factors"],
        "boundary": boundary,
    }


def experimental_signal(reading):
    if reading["boundary"] or not reading["yong"]:
        return "弃判"
    return {
        "大吉": "涨", "吉": "涨", "平吉": "涨",
        "平": "弃判", "凶": "跌", "大凶": "跌",
    }[reading["level"]]
