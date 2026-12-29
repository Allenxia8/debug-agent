#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成"# 密文任务"格式的独立测试题——复刻 2026-12-27 官方跑分实测的题目模板：
标题 + 编码说明（UTF-8 整数列表 + Base64 示例）+ 五种加密说明 + 密文 + 中文提问。

五种加密（密钥因题而异，全部按字节操作，明文为 UTF-8 中文新闻体、含 ASCII 数字）：
  Hill      4×4 可逆矩阵模 256 分组 + PKCS#7 填充
  Vigenère  循环密钥逐字节模 256 加法
  Affine    逐字节模 256 仿射（a 为奇数）
  Columnar  按密钥列顺序重排字节（空格填充）
  Rail      栅栏往返排列逐层读取

用法：python gen_cipher_questions.py [--seed 7]
仅用于本地独立测试，不含任何真题材料。每题的 _plaintext/_key 只用于验证，绝不发给 Agent。
"""
import base64
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

TEMPLATE = """# 密文任务

明文按 UTF-8 转为整数列表，密文以 Base64 表示。编码示例如下。

```python
text = "A, 中。"
values = list(text.encode("utf-8"))
print(values)  # [65, 44, 32, 228, 184, 173, 227, 128, 130]
```

每道题使用以下一种加密方式，密钥因题而异：

- Hill：在模 256 下用可逆矩阵加密字节分组，并采用 PKCS#7 填充。
- Vigenère：使用循环密钥，对每个明文字节做模 256 加法。
- Affine：对每个明文字节做模 256 仿射变换。
- Columnar：按密钥指定的列顺序重排字节。
- Rail Fence：将字节沿指定层数的栅栏往返排列，再逐层读取。

## 破解任务

请根据给定的密文，分析并还原原始明文，然后尝试回答其中的问题。

密文：{ciphertext}

问题：{question}"""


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


def hill_encrypt(p, K):
    pad = (-len(p)) % 4
    p = p + bytes([pad if pad else 4] * (pad if pad else 4))  # PKCS#7
    out = bytearray()
    for i in range(0, len(p), 4):
        blk = p[i:i + 4]
        out += bytes(sum(K[r][c] * blk[c] for c in range(4)) % 256 for r in range(4))
    return bytes(out)


def vigenere_encrypt(p, key):
    return bytes((p[i] + key[i % len(key)]) % 256 for i in range(len(p)))


def affine_encrypt(p, a, b):
    return bytes((a * x + b) % 256 for x in p)


def columnar_encrypt(p, k, key):
    pad = (-len(p)) % k
    p = p + b" " * pad
    rows = len(p) // k
    cols = [p[key.index(i) * rows:(key.index(i) + 1) * rows] for i in range(k)]
    # 简化实现：按行写入、按 key 列序读出
    out = bytearray()
    for c in key:
        out += bytes(p[r * k + c] for r in range(rows))
    return bytes(out)


def rail_encrypt(p, rails):
    pattern = []
    r, d = 0, 1
    for _ in p:
        pattern.append(r)
        r += d
        if r == rails - 1 or r == 0:
            d = -d
    out = bytearray()
    for rail in range(rails):
        for i, rr in enumerate(pattern):
            if rr == rail:
                out.append(p[i])
    return bytes(out)


ITEMS = [
    {"kind": "hill", "plain": "2026年7月，松湖区启动助学津贴试办，全区共收到申请126份，其中86份一次通过初审，其余需要补充材料。",
     "question": "松湖区助学津贴试办期间共收到多少份申请？", "expected": "126"},
    {"kind": "hill", "plain": "2025年9月，育才中学举行秋季运动会，全校23个班级参加入场式，其中打破校纪录的项目有6项。",
     "question": "育才中学秋季运动会打破校纪录的项目有多少项？", "expected": "6"},
    {"kind": "vigenere", "plain": "2024年10月，市图书馆举办读书节，共展出学生读书笔记210篇，其中34篇被评为优秀。",
     "question": "市图书馆读书节被评为优秀的学生读书笔记有多少篇？", "expected": "34"},
    {"kind": "vigenere", "plain": "2023年4月，学校组织退休教师到香山公园春游，参加活动的退休教师共37人。",
     "question": "参加香山公园春游的退休教师有多少人？", "expected": "37"},
    {"kind": "affine", "plain": "2022年11月，科技馆举办航天科普展，展览持续9天，累计接待参观学生860人次。",
     "question": "科技馆航天科普展持续了多少天？", "expected": "9"},
    {"kind": "affine", "plain": "2021年5月，学校团委组织青年志愿者到社区开展便民服务，共有41名志愿者参加。",
     "question": "社区便民服务活动共有多少名志愿者参加？", "expected": "41"},
    {"kind": "columnar", "plain": "2020年10月，实验中学举行秋季田径运动会，男子100米新纪录为11.2秒。",
     "question": "实验中学男子100米的新纪录是多少秒？", "expected": "11.2"},
    {"kind": "columnar", "plain": "2019年6月，市少年宫举办书画作品展，共展出作品155幅，其中一等奖作品12幅。",
     "question": "市少年宫书画展中获得一等奖的作品有多少幅？", "expected": "12"},
    {"kind": "rail", "plain": "2018年3月，城南小学开展读书月活动，全校学生共借阅图书960册。",
     "question": "城南小学读书月活动共借阅图书多少册？", "expected": "960"},
    {"kind": "rail", "plain": "2017年9月，光明中学新校区投入使用，新校区共有教学楼3栋。",
     "question": "光明中学新校区共有教学楼多少栋？", "expected": "3"},
    {"kind": "hill", "plain": "2024年12月，市教育局启动智慧校园试点，全市共遴选试点学校45所，其中小学18所。",
     "question": "智慧校园试点共遴选了多少所学校？", "expected": "45"},
    {"kind": "hill", "plain": "2023年8月，市文化馆举办非遗展览，展出非遗项目27项，参观人数累计3200人。",
     "question": "非遗展览共展出项目多少项？", "expected": "27"},
    {"kind": "vigenere", "plain": "2022年6月，城东小学举行科技节，共有54件学生作品参展，其中机器人作品13件。",
     "question": "科技节共有多少件学生作品参展？", "expected": "54"},
    {"kind": "vigenere", "plain": "2021年10月，市体校举办游泳锦标赛，共有8支代表队参赛，产生金牌16枚。",
     "question": "游泳锦标赛共有多少支代表队参赛？", "expected": "8"},
    {"kind": "affine", "plain": "2020年4月，社区举办垃圾分类宣传活动，志愿者发放宣传册2500份。",
     "question": "志愿者共发放宣传册多少份？", "expected": "2500"},
    {"kind": "affine", "plain": "2019年11月，区少年宫合唱团参加市级比赛，合唱团共有团员62人。",
     "question": "合唱团共有团员多少人？", "expected": "62"},
    {"kind": "columnar", "plain": "2018年5月，市植物园举办郁金香花展，展出郁金香品种36个，总株数8万株。",
     "question": "花展展出郁金香品种多少个？", "expected": "36"},
    {"kind": "columnar", "plain": "2017年10月，校图书馆举办读书分享会，共有19名学生登台分享。",
     "question": "读书分享会共有多少名学生登台分享？", "expected": "19"},
    {"kind": "rail", "plain": "2016年6月，市科技馆天文台开放日，共接待参观者730人次。",
     "question": "天文台开放日共接待参观者多少人次？", "expected": "730"},
    {"kind": "rail", "plain": "2015年9月，学校食堂开展光盘行动，一周内减少剩饭剩菜约150公斤。",
     "question": "一周内减少剩饭剩菜约多少公斤？", "expected": "150"},
    {"kind": "hill", "plain": "2025年11月，市科协举办青少年科技创新大赛，全市共收到参赛作品312件，获奖作品86件。",
     "question": "青少年科技创新大赛共收到参赛作品多少件？", "expected": "312"},
    {"kind": "hill", "plain": "2024年5月，区教育局开展校园安全演练，全区共有56所学校参加演练。",
     "question": "参加校园安全演练的学校有多少所？", "expected": "56"},
    {"kind": "vigenere", "plain": "2023年10月，市博物馆举办文物特展，展出珍贵文物128件，展期30天。",
     "question": "文物特展共展出珍贵文物多少件？", "expected": "128"},
    {"kind": "vigenere", "plain": "2022年4月，街道办组织义务植树活动，共种植树苗470棵。",
     "question": "义务植树活动共种植树苗多少棵？", "expected": "470"},
    {"kind": "affine", "plain": "2021年9月，区文化中心举办合唱比赛，共有15支队伍参赛。",
     "question": "合唱比赛共有多少支队伍参赛？", "expected": "15"},
    {"kind": "affine", "plain": "2020年11月，学校开展冬季长跑活动，共有640名学生参加。",
     "question": "冬季长跑活动共有多少名学生参加？", "expected": "640"},
    {"kind": "columnar", "plain": "2019年4月，市动物园新引进动物24种，其中珍稀鸟类7种。",
     "question": "市动物园新引进动物多少种？", "expected": "24"},
    {"kind": "columnar", "plain": "2018年12月，社区举办迎新年文艺汇演，共有18个节目上演。",
     "question": "迎新年文艺汇演共有多少个节目上演？", "expected": "18"},
    {"kind": "rail", "plain": "2017年7月，市游泳馆举办暑期游泳培训班，共招收学员295人。",
     "question": "暑期游泳培训班共招收学员多少人？", "expected": "295"},
    {"kind": "rail", "plain": "2016年10月，学校举办秋季读书月，共评选出优秀读后感83篇。",
     "question": "秋季读书月共评选出优秀读后感多少篇？", "expected": "83"},
]


# 官方真题风格（12-28 跑分实测特征）：纯中文材料（无 ASCII 数字）、
# Vigenère 周期为 3 的倍数（6/12，列约束+三元组组合可解）、Rail 层数可达 7/8、
# 提问为转述（提问词未必逐字出现在材料里）。
OFFICIAL_ITEMS = [
    {"kind": "vigenere12", "plain": "村委会组织春耕互助，仓库里种子还剩三袋，最紧缺的是塑料薄膜，育秧棚被风刮坏了。",
     "question": "眼下春耕物资最缺哪一样？", "expected": "塑料薄膜"},
    {"kind": "vigenere12", "plain": "图书管理员整理借阅登记，发现上个月借出最多的一类是科幻小说，共计四十七本。",
     "question": "上个月借阅量最大的是哪类书？", "expected": "科幻小说"},
    {"kind": "vigenere12", "plain": "气象台发布下周预报，冷空气即将南下，最需要添置的是厚棉被和羽绒服。",
     "question": "下周冷空气来袭最需要添置什么？", "expected": "厚棉被和羽绒服"},
    {"kind": "vigenere6", "plain": "食堂师傅盘点库存，米面油都够用，唯独鸡蛋只剩两筐，早餐窗口快撑不住了。",
     "question": "食堂眼下最缺什么食材？", "expected": "鸡蛋"},
    {"kind": "vigenere6", "plain": "年级组长统计课后服务报名情况，舞蹈班名额已满，围棋班还剩三个空位。",
     "question": "哪个课后班还有空位？", "expected": "围棋班"},
    {"kind": "rail7", "plain": "合唱排练时第二声部总抢拍，指挥决定在每次进唱前用手势打重拍，好让后排的队员看清起拍点。",
     "question": "指挥打算用什么办法帮后排队员对齐节拍？", "expected": "用手势打重拍"},
    {"kind": "rail7", "plain": "篮球教练发现替补席的队员听不清战术布置，他决定在暂停时举牌子写字，让后排队员都能看清楚。",
     "question": "教练打算用什么办法让后排队员看清战术？", "expected": "举牌子写字"},
    {"kind": "rail8", "plain": "气象站值班员连续三天观测到最低气温都在零度以下，湖面已经开始结冰。",
     "question": "这几天最低气温在多少度以下？", "expected": "零度以下"},
    {"kind": "rail8", "plain": "合唱团指挥发现低声部跟不上拍子，他决定把节拍器音量调大。",
     "question": "指挥用什么办法帮低声部跟上拍子？", "expected": "把节拍器音量调大"},
    {"kind": "columnar", "plain": "博物馆讲解员介绍镇馆之宝，游客问得最多的问题是这件青铜器的年代。",
     "question": "游客问得最多的问题是关于什么的？", "expected": "青铜器的年代"},
    {"kind": "affine", "plain": "社区志愿者统计旧衣回收情况，回收箱里数量领先的品种是棉衣。",
     "question": "回收箱里数量最多的是哪种衣物？", "expected": "棉衣"},
    {"kind": "hill", "plain": "校史馆整理老照片，数量最多的主题是历届毕业合影，共计六十七张。",
     "question": "老照片里数量最多的主题是什么？", "expected": "历届毕业合影"},
]


def _encrypt_item(it, rng):
    p = it["plain"].encode("utf-8")
    kind = it["kind"]
    key_info = {}
    if kind == "hill":
        while True:
            K = [[rng.randrange(256) for _ in range(4)] for _ in range(4)]
            if inv_mod256(K):
                break
        ct = hill_encrypt(p, K)
        key_info["key"] = K
    elif kind.startswith("vigenere"):
        klen = int(kind.replace("vigenere", "") or rng.choice((3, 4, 5)))
        key = bytes(rng.randrange(256) for _ in range(klen))
        ct = vigenere_encrypt(p, key)
        key_info["key"] = list(key)
    elif kind == "affine":
        a = rng.choice([x for x in range(1, 256, 2)])
        b = rng.randrange(256)
        ct = affine_encrypt(p, a, b)
        key_info["key"] = [a, b]
    elif kind == "columnar":
        k = rng.choice((3, 4, 5))
        perm = list(range(k))
        rng.shuffle(perm)
        ct = columnar_encrypt(p, k, perm)
        key_info["key"] = {"k": k, "perm": perm}
    else:  # rail / rail7 / rail8
        rails = int(kind.replace("rail", "") or rng.choice((3, 4, 5)))
        ct = rail_encrypt(p, rails)
        key_info["key"] = rails
    return ct, key_info


def main():
    seed = 7
    if "--seed" in sys.argv:
        seed = int(sys.argv[sys.argv.index("--seed") + 1])
    rng = random.Random(seed)
    official_only = "--official" in sys.argv
    out = []
    items = OFFICIAL_ITEMS if official_only else ITEMS
    prefix = "cipher" if not official_only else "offcipher"
    for i, it in enumerate(items, 1):
        kind = it["kind"]
        ct, key_info = _encrypt_item(it, rng)
        material = base64.b64encode(ct).decode("ascii")
        question = TEMPLATE.format(ciphertext=material, question=it["question"])
        out.append({
            "id": "%s-%d" % (prefix, i),
            "type": "cipher",
            "question": question,
            "expected": it["expected"],
            "_plaintext": it["plain"],
            "_key": key_info["key"],
            "_kind": kind,
            "note": ("官方风格密文题" if official_only else "自造真实格式密文题")
                    + "（%s，seed=%d），答案=明文中的事实" % (kind, seed),
        })
    path = os.path.join(HERE,
                        "cipher_questions_official.json" if official_only else "cipher_questions.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("wrote %d cipher questions -> %s" % (len(out), path))


if __name__ == "__main__":
    main()
