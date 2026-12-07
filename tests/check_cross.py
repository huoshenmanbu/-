"""独立排盘交叉核验。需安装 README 中指定的 liuyao-engine 版本。"""
from itertools import product

from liuyao import cast_chart
from upstream import paipan
from upstream.ganzhi import JIAZI


def check():
    for values in product((6, 7, 8, 9), repeat=6):
        chart = paipan(values, "甲", "子")
        base = cast_chart("".join(str(v % 2) for v in values), 0)
        changed = cast_chart("".join(str(int(v in (6, 7))) for v in values), 0)
        assert chart["ben"]["name"] == base.name, values
        assert chart["bian"]["name"] == changed.name, values
        assert chart["moving_lines"] == [i for i, v in enumerate(values, 1) if v in (6, 9)], values
    print("4096 种组合的本卦、动爻、变卦校验通过")

    for gan, zhi in JIAZI:
        index = "甲乙丙丁戊己庚辛壬癸".index(gan)
        for bits in product("01", repeat=6):
            local = paipan([7 if bit == "1" else 8 for bit in bits], gan, zhi)
            other = cast_chart("".join(bits), index)
            assert (local["ben"]["shi"], local["ben"]["ying"]) == (other.shi_pos, other.ying_pos)
            for a, b in zip(local["yaos"], other.yaos):
                assert (a["na_jia"], a["relative"], a["god"]) == (b.najia, b.liuqin, b.liushen)
    print("3840 卦盘的世应、纳甲、六亲、六神校验通过")


if __name__ == "__main__":
    check()
