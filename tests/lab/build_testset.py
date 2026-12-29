#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
组装独立测试集 tests/lab/testset_deepseek.json：
- 搜索题 15 道：改写自 WebWalkerQA（callanwu/WebWalkerQA，RUC-NLPIR/WebThinker 的 GitHub 镜像，
  cc-by-nc-4.0）中文题，答案取自数据集 answer 字段（短答案精确匹配口径）
- 密文题 5 道：自造 4×4 字节希尔（模 256）材料，见 gen_cipher_questions.py
- 视频题 2 道：真实 B 站视频，答案以生成时刻 B 站官方 API 返回的标题为准

用法：python build_testset.py   # 覆盖写入 testset_deepseek.json
"""
import json
import os

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))

SEARCH = [
    {"id": "search-01", "q": "蒋斌书记在2024年3月4日四川大学计算机学院党支部书记工作例会上提出的党建重点，最早是在哪一天举行的会议上被提到并详细讨论的？", "expected": "2023-09-22", "note": "WebWalkerQA（cs.scu.edu.cn），日期精确匹配"},
    {"id": "search-02", "q": "常晓龙受邀参与的“计算机学院举办优秀校友职业经历分享讲座”，有多少本科生和研究生参加，该讲座在2024年11月7日之后的哪个具体日期进行？", "expected": "90,2024-11-09", "note": "WebWalkerQA（cs.swust.edu.cn）"},
    {"id": "search-03", "q": "四川大学计算机学院2024年5月13日召开的学院党委理论学习中心组扩大会议中，谁是会议的主持人，谁负责了专题辅导报告？", "expected": "蒋斌,董柯平", "note": "WebWalkerQA（cs.scu.edu.cn）"},
    {"id": "search-04", "q": "在2024年8月至9月的两个月内，华南理工大学计算机科学与工程学院有多少条本科生通知记录发布？", "expected": "16", "note": "WebWalkerQA（www2.scut.edu.cn/cs）"},
    {"id": "search-05", "q": "在2024年6月2日开启的《万仙逐鹿》测试中，其中一项战斗特性是什么？", "expected": "自动征兵,尽情作战", "note": "WebWalkerQA（duoyi.com 游戏页），数据集原答案"},
    {"id": "search-06", "q": "台安副教授在什么时候入职海南大学的计算机科学与技术学院，且他在哪一年获得了博士学位？", "expected": "1998,2013", "note": "WebWalkerQA（cs.hainanu.edu.cn）"},
    {"id": "search-07", "q": "在浙江大学计算机学院2023年硕士研究生招生中，整体计算机类和港澳台地区的复试面试时间分别是哪一天？", "expected": "2023-03-25,2023-04-22", "note": "WebWalkerQA（cs.zju.edu.cn）"},
    {"id": "search-08", "q": "摩尔庄园与淄博文旅的异业联动活动与赛尔号珍藏卡牌的首次开售分别是哪一天同步上线的？", "expected": "2023-07-06,2023-12-05", "note": "WebWalkerQA（game.61.com）"},
    {"id": "search-09", "q": "广州光达创新科技有限公司和深圳美众联科技有限公司的官网分别在哪天上线？", "expected": "2024-11-09,2024-08-10", "note": "WebWalkerQA（niegoweb.com）"},
    {"id": "search-10", "q": "在2024年7月18日大连理工大学计算机科学与技术学院与甘井子区数据局的共建活动中，学位委员会的哪个成员参与了该活动？", "expected": "葛宏伟", "note": "WebWalkerQA（cs.dlut.edu.cn）"},
    {"id": "search-12", "q": "《抖个腿子》和《勇者之路-精灵物语快速升级版》分别在哪方面特别强调给玩家不同的游戏体验？", "expected": "休闲趣味和快速升级", "note": "WebWalkerQA（4399.com）"},
    {"id": "search-13", "q": "在安徽大学2023年硕士研究生调剂的流程中，调剂申请的开放时间和面试报到的时间相隔多少小时？", "expected": "32小时", "note": "WebWalkerQA（cs.ahu.edu.cn），数值答案"},
    {"id": "search-14", "q": "北京大学计算机学院2024年10月18日的学院新闻中，有哪个学者受邀在10月23日讲座中担任主讲人？", "expected": "易珂", "note": "WebWalkerQA（cs.pku.edu.cn）"},
    {"id": "search-15", "q": "在四川大学计算机学院于2024年4月18日召开的全面从严治党工作部署会中，谁担任党委副书记兼纪委书记并主持了会议？", "expected": "董柯平", "note": "WebWalkerQA（cs.scu.edu.cn）"},
    {"id": "search-16", "q": "广东工业大学计算机学院第二届全国大学生职业规划大赛院级选拔赛中，在最终成绩中获得一次二等奖的有多少位选手？", "expected": "3", "note": "WebWalkerQA（cs.gdut.edu.cn），根页面含答案"},
    {"id": "search-17", "q": "2023年12月21日，统一企业在甘肃临夏州积石山县地震后的救援中共捐赠了多少份方便面？", "expected": "3.2万余份", "note": "WebWalkerQA（uni-president.com.cn）"},
    {"id": "search-18", "q": "玻利维亚乌尤尼碳酸锂工厂项目是在何年何月获得了临时移交证书？", "expected": "2023年7月", "note": "WebWalkerQA（sinomach.com.cn）"},
]

VIDEO_BVIDS = ["BV1GJ411x7h7", "BV1xx411c7mD", "BV1QW4y1D7yB", "BV1pN41197Hy",
                "BV1i64y1x7tE", "BV1UZ4y1w7uH", "BV1w64y1B7wx", "BV1vt411j7z5"]


def fetch_bili(bvid):
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"}
    r = httpx.get("https://api.bilibili.com/x/web-interface/view",
                  params={"bvid": bvid}, headers=ua, timeout=15)
    d = r.json()
    if d.get("code") != 0:
        raise RuntimeError("bili code %s: %s" % (d.get("code"), d.get("message")))
    return d["data"]


def main():
    items = []
    for s in SEARCH:
        items.append({"id": s["id"], "type": "search", "question": s["q"],
                      "expected": s["expected"], "note": s["note"]})
    with open(os.path.join(HERE, "cipher_questions.json"), encoding="utf-8") as f:
        ciphers = json.load(f)
    for c in ciphers:
        items.append({"id": c["id"], "type": c["type"], "question": c["question"],
                      "expected": c["expected"], "note": c["note"]})
    for i, bv in enumerate(VIDEO_BVIDS, 1):
        data = fetch_bili(bv)
        items.append({
            "id": "video-%d" % i,
            "type": "video",
            "question": "B站视频 %s 的标题是什么？" % bv,
            "expected": data["title"],
            "note": "真实B站视频，答案=生成时刻官方API标题：up=%s" % data["owner"]["name"],
        })
    path = os.path.join(HERE, "testset_deepseek.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    print("wrote %d questions -> %s" % (len(items), path))
    for it in items:
        print("  %s [%s] expected=%r" % (it["id"], it["type"], it["expected"][:40]))


if __name__ == "__main__":
    main()
