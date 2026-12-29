#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cipherkit — 密文题求解的统计零件库（按教师规则：只提供统计/打分/矩阵数学零件，
不含任何能直接出答案的求解器；攻击逻辑必须由模型自己编写）。

密文题求解脚本中可直接 import：
    from cipherkit import ic, utf8_score, inv_mod256, pkcs7_strip
"""
import collections


def ic(data):
    """重合指数（Index of Coincidence）。周期检测：把密文按 k 列分组，
    每列分别算 IC 取平均，峰值处 k 即周期。"""
    n = len(data)
    if n < 2:
        return 0.0
    c = collections.Counter(data)
    return sum(v * (v - 1) for v in c.values()) / (n * (n - 1))


def period_ics(data, max_k=15):
    """返回 [(k, 各列平均 IC), ...]，用于 Vigenère 周期检测。"""
    out = []
    for k in range(2, max_k + 1):
        cols = [data[i::k] for i in range(k)]
        out.append((k, sum(ic(c) for c in cols) / k))
    return out


# 常用汉字表（按频率取前 ~500 字）。打分时命中 +2 分；
# 真实中文材料命中率 25%+，随机密钥组合产生的垃圾文本命中率 <5%。
COMMON_CN = set("的一是了我不人在他有这上们来到时大地为子中你说生国年着就那和要她出"
                "也得里后自以会可下而过家都成于多天小对心学习校师生活动年月日"
                "又三四五六七八九十百千万亿零两半几多少很太更最还也只都并但与或如果虽然"
                "因为所以然而因此于是那么这么什么怎么为什么哪个那里这里自己我们你们他们"
                "没有可以能够应该必须需要想要希望知道觉得认为以为看见听见说话告诉问回答"
                "叫做开始结束继续停止完成进行发生出现成为变得感到觉意思考决定选择准备"
                "使用通过经过根据按照关于对于由于作为为了除了包括其中全部部分每各类种"
                "个只条件次第名位处所方向地方国家城市区县镇乡村社区学校老师学生家长孩子"
                "男女老人青年少年儿童朋友同事同学亲戚父母爸妈兄弟姐妹夫妻儿女孙辈"
                "东西南北上下左右前后内外中间旁边周围附近远近大小高低长短宽窄厚薄重轻"
                "快慢新旧好坏多少强弱冷热暖凉干湿明暗早晚昼夜晨午昏春夏秋冬年月日时分秒"
                "时候现在过去未来从前以后今天明天昨天前天最近目前当年当时如今"
                "手眼耳口鼻心头脑身脚腿臂肩背腰肚子血骨皮肤头发脸声音色香味形"
                "水火山石土木金银铜铁纸笔墨书画歌跳舞音乐电影电视广播报纸杂志"
                "衣食住行吃喝玩乐穿戴洗梳打扫买菜做饭烧炒煮蒸烤炖炸煎"
                "衣裤鞋帽袜裙装衬衫外套棉羽绒皮毛丝绸布匹针线扣子拉链"
                "房屋楼门窗墙壁地板天花板桌椅床柜沙发灯电视冰箱洗衣机空调"
                "车船飞机火车公交地铁出租自行车摩托车货车客车卡车轮船帆船"
                "路街道桥港口车站机场码头广场公园花园草坪树林竹梅兰菊荷桃李杏梨枣"
                "猫狗牛羊马鸡鸭鹅鱼虾蟹虫鸟兽虫蛇鼠兔猴虎狼熊象鹿"
                "米面粮油盐酱醋茶糖酒水果蔬菜肉蛋奶豆腐豆浆粥饭馒头包子饺子面条"
                "苹果香蕉橘子葡萄西瓜桃梨草莓樱桃芒果柠檬菠萝柚子榴莲"
                "萝卜白菜土豆西红柿黄瓜茄子辣椒葱姜蒜豆角芹菜菠菜韭菜香菜"
                "春夏秋冬节气风雨雪霜露雾虹雷闪电云霞虹彩"
                "红黄蓝绿白黑灰紫粉橙棕金银彩色"
                "点线面角方圆长短高矮胖瘦深浅宽窄厚薄粗细软硬松紧"
                "爱恨喜怒哀乐悲伤痛苦快乐幸福平安健康疾病生死"
                "学习读书写字画画唱歌跳舞运动跑步游泳打球锻炼休息睡觉做梦"
                "工作上班下班开会出差培训考核奖惩升降职招聘应聘辞职退休"
                "买卖交易价格价钱贵贱便宜赔赚付收找零钱币元角分"
                "东西货物商品物资材料设备机器工具零件配件原料成品半成品库存仓库"
                "能够可能可以应该必须需要想要希望喜欢爱好讨厌害怕担心"
                "听说读写看走跑跳吃喝玩睡坐站立行走飞翔游爬滚打踢投掷"
                "年月日时分秒世纪年代朝代时期阶段")

# 罕见 CJK 区（扩展 A/B、兼容区等）：真实现代文本几乎不会出现，
# 随机密钥组合的垃圾文本却常落在这里——出现即扣 3 分。
_RARE_RANGES = [(0x3400, 0x4DBF), (0xF900, 0xFAFF), (0x20000, 0x2FFFF)]

_PUNCT = set("，。！？、：；\"\"''（）《》〈〉【】…—·,.-!?:;() ")


def utf8_score(data):
    """UTF-8 合法性与常用字打分。返回 (score, text)；
    无法完整解码或含替换符时 score=-1。
    真实中文明文通常 20+；垃圾候选通常 ≤0（罕见字扣分）。"""
    try:
        t = data.decode("utf-8")
    except Exception:
        return -1, ""
    if "�" in t:
        return -1, t
    score = 0
    for ch in t:
        o = ord(ch)
        if ch in COMMON_CN:
            score += 2
        elif ch in _PUNCT:
            score += 0
        elif o < 128:
            score += 0
        elif any(a <= o <= b for a, b in _RARE_RANGES):
            score -= 3
        elif 0x4E00 <= o <= 0x9FFF:
            score += 0
        else:
            score -= 1
    return score, t


def det(m):
    n = len(m)
    if n == 1:
        return m[0][0]
    if n == 2:
        return m[0][0] * m[1][1] - m[0][1] * m[1][0]
    s = 0
    for j in range(n):
        sub = [[m[r][c] for c in range(n) if c != j] for r in range(1, n)]
        s += ((-1) ** j) * m[0][j] * det(sub)
    return s


def inv_mod256(m):
    """4×4 矩阵模 256 求逆（伴随矩阵法）。det 为偶数时不可逆，返回 None。"""
    d = det(m) % 256
    if d % 2 == 0:
        return None
    dinv = pow(d, -1, 256)
    n = len(m)
    adj = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            sub = [[m[r][c] for c in range(n) if c != j] for r in range(n) if r != i]
            adj[j][i] = (((-1) ** (i + j)) * det(sub)) % 256
    return [[(dinv * adj[i][j]) % 256 for j in range(n)] for i in range(n)]


def pkcs7_strip(data):
    """去掉 PKCS#7 填充：末尾 n 个值为 n 的字节（1<=n<=4）时去掉并返回。"""
    if not data:
        return data
    n = data[-1]
    if 1 <= n <= 4 and len(data) >= n and data[-n:] == bytes([n]) * n:
        return data[:-n]
    return data
