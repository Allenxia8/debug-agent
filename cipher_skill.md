# 密文任务破解指南（字节级五种加密）

题目密文 = 明文（UTF-8，含 ASCII 数字/标点）经下列之一加密后 Base64 编码。
本指南只给判型思路与打分零件，求解脚本必须自己写。

**TL;DR 执行纪律（最重要的 7 条）：**
1. 观测后按优先级跑攻击：直方图像中文但解码失败 → Rail/Columnar；IC 有峰 → Affine 穷举排除后立刻 Vigenère（列约束+组合）；mod4=0 → Hill crib。
2. **写完脚本必须 run_command 执行它**。只写不跑 = 白写。脚本报错就修，反复迭代。
3. 120 秒预算足够跑完所有攻击（各类只需几秒），跑一两个就答"无法确定"必然丢分。
4. 题目给的公式是加密方向（c = a·p + b、p + k）；**破解要用逆方向**（p = a⁻¹·(c−b) mod 256、c − k）。
5. Vigenère 列约束：**领字节范围用 E0-EF 全范围**（标点，。！？的领字节是 E3/EF，
   写成 E4-E9 会让含标点的列约束全挂）；候选周期从 IC 峰里**从小到大**试。
6. Vigenère 列约束得到每列候选后：**k 是 3 的倍数就拆 K/3 组三元组分别穷举**
   （见组合法），组合数再大也不许 skip 组合（拆完每组只有几十个组合）。
7. 解出明文后把题目问的答案值原文摘出，只输出答案值本身；并列项要答全（"X和Y"不能只答Y）。

**工作目录有现成零件模块 cipherkit.py，直接 import 使用，不要重写：**

```python
from cipherkit import ic, period_ics, utf8_score, inv_mod256, pkcs7_strip
# ic(字节串) = 重合指数；period_ics(字节串) = [(k, 平均IC)...] 周期检测
# utf8_score(字节串) = (得分, 文本)，无法解码/含替换符时得分 -1
# inv_mod256(4×4矩阵) = 模 256 逆矩阵（det 偶返回 None）
# pkcs7_strip(字节串) = 去 PKCS#7 填充
```

## 第一步：解码与观测（任何题先做）

```python
import base64, collections
b = base64.b64decode(密文字符串)
print(len(b), len(b) % 3, len(b) % 4)
print(collections.Counter(b).most_common(12))
# 周期重合指数（k=2..15 全部打印，峰值即周期）
def ic(data):
    n = len(data)
    if n < 2: return 0
    c = collections.Counter(data)
    return (sum(v*(v-1) for v in c.values())) / (n*(n-1))
for k in range(2, 16):
    cols = [b[i::k] for i in range(k)]
    print(k, round(sum(ic(c) for c in cols)/k, 4))
```

## 判型表（重要：只看信号会误判，见下方"铁律"）

| 信号 | 类型 | 攻击 |
|------|------|------|
| 密文本身就是合法 UTF-8 中文（乱序） | 字符级置换 | 试 Rail 2~30 层 + Columnar 2~12 列，UTF-8 打分 |
| 直方图字节几乎全落 UTF-8 区间（E0-EF 领字节+80-BF 续字节占绝大多数，常用汉字领字节集中在 E4-E9）但整体解码失败 | 字节级 Rail/Columnar 置换 | Rail 2~30 层 + Columnar 列序穷举，UTF-8 打分（官方真题出现过 Rail 7 层） |
| len % 4 == 0 | Hill（PKCS#7） | crib 滑窗求 K=C·P⁻¹（见下） |
| IC 在 k 有峰 | Vigenère 周期 k **或 Affine** | 见下方铁律 |
| IC 全平、直方图非均匀（且字节值散落在 UTF-8 区间之外） | Affine | 128×256 穷举 a,b + UTF-8 打分 |
| len 被 k 整除 + IC 有 k 倍数峰 | Columnar k 列 | 列序穷举（k≤6 全排列） |

**置换（Rail/Columnar）保字节值、改顺序：直方图必然长成 UTF-8 的样子。**
仿射/维吉尼亚是替换：字节值会被打散到 UTF-8 区间之外。看到"直方图像中文但解码失败"
就是置换，直接上 Rail/Columnar，不要在这类题上跑 Affine。

**铁律：IC 在 3 的倍数处有峰时，Affine 与 Vigenère 表现相同！**
原因：仿射是字节双射，保留 UTF-8 的字节角色结构（位置 0 的字节全部来自
E0-EF 领字节值（常用汉字集中在 E4-E9、标点在 E3/EF）、位置 1/2 来自 80-BF），所以仿射密文同样出现 3/6/9/12 周期峰。
**拿不准就两类都试**：先跑 Affine 128×256 穷举（几秒、结果确定），
再跑 Vigenère（列范围约束/crib），两类候选都用 utf8_score 打分取最高分。
判型只是优先级排序，不是唯一路线。

## 打分零件（用 cipherkit 模块，勿重写）

```python
from cipherkit import utf8_score   # 返回 (得分, 文本)，得分 -1 = 非法/含替换符
```

打分语义：常用字（~500 字表）命中 +2、罕见 CJK 扩展区字 −3。**真实中文明文通常
20+ 分，随机密钥组合的垃圾文本 ≤0 分**——候选里分数最高的基本就是真解。

## Hill（模 256 4×4，PKCS#7）

- 明文补 PKCS#7：末尾 n 个字节的值都是 n（1≤n≤4）；解密后照此去填充。
- crib 滑窗（提问里与材料逐字重合的词：专名/日期/事件词，编码 UTF-8）：

```python
def attack_hill(ct, cribs):
    best = (-1, None)
    for crib in cribs:
        pb = crib.encode("utf-8")
        for s in range(len(ct) - len(pb) + 1):      # crib 在密文中的起点
            w = s - s % 4                            # 窗口对齐到块边界
            if w + 16 > s + len(pb):                 # crib 必须完全覆盖 [w, w+16)
                continue
            P = [pb[w-s+4*j : w-s+4*j+4] for j in range(4)]  # 4 块已知明文（每块 4 字节）
            C = [ct[w+4*j : w+4*j+4] for j in range(4)]      # 对应 4 块密文
            K = solve_key(C, P)                      # K = C·P⁻¹，矩阵每列一块
            if K is None:
                continue
            pt = decrypt_all(ct, K)                  # 用 K 的逆解全文
            sc, txt = score_bytes(pt)
            if sc > best[0]:
                best = (sc, txt)
    return best
```

- 矩阵装配：4×4 矩阵的**第 j 列 = 第 j 个 4 字节块**。解密钥时 C、P 都按此装配，
  K = C·P⁻¹ (mod 256)；验证 K 用的也是列块装配。写代码前先用自造小例子验证主序。
- 4×4 求逆 mod 256：det 为偶数 → 不可逆（换窗口）；奇数 → 伴随矩阵 × det 逆元。
- 解全文：每个 4 字节块左乘 K⁻¹（列块装配），拼接后去 PKCS#7，打分。

## Vigenère（循环密钥，周期 k）

- 周期定 k：取 IC 峰（3 的倍数处有峰时先跑 Affine 排除，见判型铁律）。
- 纯中文材料的列约束法：把密文按 k 列分组（col c = b[c::k]）。**k 是 3 的倍数时**，
  每列内明文字节角色均匀——角色 = c%3（0→领字节，1/2→80-BF 续字节）；
  每列穷举 256 个密钥字节，取使整列全部字节落入对应角色范围的候选（唯一或少量）。
  **领字节范围必须用 E0-EF 全范围！** 常用汉字领字节集中在 E4-E9，但标点
  ，（EF BC 8C）、。（E3 80 82）、！（EF BC 81）、？（EF BC 9F）的领字节是 E3/EF——
  把范围写成 E4-E9 或 E3-E9 都会让含标点的列约束全挂（这是最常见失败原因）。
  **k 不是 3 的倍数时列内角色混合，列约束失效，改用 crib**（注意：3 的倍数=与 3 不互素，
  这是列约束可用/不可用的判据，别记反）。
- 候选周期从 IC 峰里**从小到大**试（3、6、9、12、15……）：列约束全部非空的最小周期
  优先采用——大周期自由度多，能"拟合"出分数高但语义不通的假阳性文本。
- 列约束在某 k 处全部失败 → 试相邻 IC 峰（k 的 2 倍等），不要直接放弃。
- **关键下一步（不做必挂）：每列候选密钥必须组合成完整密钥、解出全文。**
  只打印候选集不算解出。**不要对全部列做 itertools.product 全组合**（K=12 时
  组合数可达数千万跑不完）；**也绝对不要因为组合数大就"too many, skip"跳过组合**——
  正确做法是拆三元组（见下），拆完每组组合数只有几十到几百。k 不是 3 的倍数时逐字符回溯。

**三元组分解组合法（k 是 3 的倍数，官方真题周期 12 即此法几秒出解）：**
每个 UTF-8 字符（3 字节）只依赖 3 个连续密钥：字符 j（第 j 个字符，字节 3j/3j+1/3j+2）
用的密钥是 key[3j%K], key[3j+1%K], key[3j+2%K]。因为 3 与 K 有公因子 3，
3j%K 只会取 0, 3, 6, ..., K-3 这 **K/3 个值**——即字符按 j%(K/3) 分成 K/3 组，
第 g 组字符只依赖 (key[3g], key[3g+1], key[3g+2]) 这一个三元组。
各组**相互独立**，可分别穷举、分别用 utf8_score 打分，最后拼成完整密钥：

```python
from cipherkit import utf8_score
# cands[c] = 第 c 列的候选密钥列表（列约束所得）；K = len(cands)；n = 密文字节数
K = len(cands)
G = K // 3                      # 组数：K=12 → 4 组，K=6 → 2 组，K=3 → 1 组
best_triples = []
for g in range(G):
    c0, c1, c2 = 3 * g, 3 * g + 1, 3 * g + 2
    best = (-99, None)
    for k0 in cands[c0]:
        for k1 in cands[c1]:
            for k2 in cands[c2]:
                chars = bytearray()
                for j in range(g, n // 3, G):        # 组 g 负责的所有字符
                    i = 3 * j
                    chars += bytes(((b[i] - k0) % 256, (b[i + 1] - k1) % 256,
                                    (b[i + 2] - k2) % 256))
                sc, _ = utf8_score(bytes(chars))
                if sc > best[0]:
                    best = (sc, (k0, k1, k2))
    best_triples.append(best[1])
key = []
for g in range(G):               # 拼成完整 K 位密钥
    key += list(best_triples[g])
pt = bytes((b[i] - key[i % K]) % 256 for i in range(n))
sc, txt = utf8_score(pt)         # 总打分：真实明文通常 20+，垃圾 ≤0
print("score", sc, "key", key)
print(txt)
```

- k 不是 3 的倍数或候选集太大：逐字符回溯——按字符顺序处理，维护已定密钥表；
  每字符涉及的 3 个密钥未定的从候选集取值，字符解密必须合法 UTF-8，不合法即剪枝。
- 含 ASCII 的混合材料用 crib 滑窗：

```python
def attack_vigenere(ct, cribs):
    best = (-1, None)
    for crib in cribs:
        pb = crib.encode("utf-8")
        for s in range(len(ct) - len(pb) + 1):
            # 由 crib 推导 key 前缀：key[i%k] = ct[s+i] - pb[i]
            # 对每个候选周期 k in 2..15：检查推导一致性
            for k in range(2, 16):
                key = {}
                ok = True
                for i, ch in enumerate(pb):
                    ki = (s + i) % k
                    v = (ct[s+i] - ch) % 256
                    if ki in key and key[ki] != v:
                        ok = False
                        break
                    key[ki] = v
                if not ok or len(key) != k:
                    continue
                pt = bytes((ct[i] - key[i % k]) % 256 for i in range(len(ct)))
                sc, txt = score_bytes(pt)
                if sc > best[0]:
                    best = (sc, txt)
    return best
```

- **crib 全失败 ≠ 方向错**：官方题提问常是转述，提问词未必逐字出现在明文里
  （真题"眼下最缺哪类衣服？"的明文里就没有"衣服"二字）。
  纯中文材料优先列约束法+组合；crib 只是辅助，不能作为放弃的理由。

## Affine（c = a·p + b mod 256）

**方向警告：题目描述 c = a·p + b 是加密公式。破解必须用逆变换
p = a⁻¹·(c−b) mod 256。用 a·c+b 正变换去"解密"必挂（常见错误）。**

```python
def attack_affine(ct):
    best = (-1, None)
    for a in range(1, 256, 2):          # a 必须奇数才可逆
        ainv = pow(a, -1, 256)
        for b in range(256):
            pt = bytes((ainv * (x - b)) % 256 for x in ct)   # 逆变换，不是 a*x+b
            sc, txt = score_bytes(pt)
            if sc > best[0]:
                best = (sc, txt)
    return best   # 128×256 组几秒跑完
```

## Columnar（k 列按密钥列序读出）

- k 取 len(b) 的因子（2..8）；矩阵按行写入，密文 = 各列按密钥顺序拼接（各列长 = rows，
  最后一列可能少 pad 字节，长度差 1）。
- 解密：把密文切成 k 段（每段长度按行数分配：前面 col_len=ceil 的列在前），
  按密钥列序把段填回矩阵各列，再按行读出。
- k≤6：穷举全部 k! 种列序，score_bytes 取最高分。k 更大：先按每段内 UTF-8 合法率
  给各段排序猜测列序，再微调。

## Rail Fence（r 层栅栏）

- 密文 = 按层读取（第 0 层、第 1 层……r-1 层）。
- 解密：之字形模式周期 = 2(r-1)；先按模式统计每层字节数，把密文按层数切成 r 段，
  再按之字形逐位从各段取字节拼接。
- 穷举 r = 2..30，score_bytes 取最高分。若材料是纯中文且密文是合法 UTF-8，
  说明置换发生在字符级，按字符（3 字节一组）做同样的 Rail/Columnar 攻击。

## 推荐流程（不确定类型时的标准打法）

写**一个** solve.py 依次执行以下攻击（每步 print 进度与最高分候选，每类带上限防超时）。
**按此顺序，不要自己调换**（Vigenère 是官方真题最常见类型，必须在前三步内试到）：

1. 解码 + 打印长度/直方图/period_ics 结果
2. Affine 穷举（128×256，utf8_score 打分，几秒）→ 若最高分明显 >0 即打印候选明文
3. **Vigenère**：IC 峰定 k，纯中文材料做列约束（k 是 3 的倍数时）+ **候选组合解全文**
   （见上文组合法）；列约束失败（k 不是 3 的倍数）则用提问词 crib 滑窗 → 打分，记最高分
4. Rail 层数 2..30 → 打分，记最高分
5. Columnar 列数取 len 的因子（2..8），k≤6 全排列 → 打分，记最高分
6. Hill（len%4==0 时）：提问词 crib 滑窗（见下节）→ 打分
7. 打印全局最高分候选的完整明文

判型捷径：直方图几乎全落 UTF-8 区间（E0-EF 领字节/80-BF 续字节）但解码失败 →
把第 4 步 Rail 提到最前（字节级置换，几秒出结果），其余顺序不变。

## 收尾铁律

1. 每步 print 进度与候选分数，空输出等于没跑。
2. 循环带上限，单次运行 ≤20 秒。
3. 解出明文必须完整打印，逐字核对题目问的数字/名称/日期再作答。
4. 最终答案只输出答案值本身，绝不输出代码或推理文本。
5. 写完脚本必须立即 run_command 执行；推荐流程 7 步必须全部跑完才允许下"解不出"的结论；
   120 秒预算足够跑完 Affine+Vigenère+Rail+Columnar 全套（各类只需几秒），
   跑 1-2 个攻击就放弃必然丢分。
6. Vigenère 列约束算出候选密钥后**必须组合**成完整密钥解全文——只打印候选集不算解出。
7. 答案短语要与提问句式对齐：问"在多少度以下"就答"零度以下"（别只答"零度"），
   问"用什么办法"就答完整办法短语（"用手势打重拍"），从明文逐字摘录，不多字不少字。
