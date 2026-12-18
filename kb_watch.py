#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ima 知识库「崎酒的知识库」新上传条目自动检测工具。

原理：轮询 get_knowledge_list（递归所有文件夹），对比本地 state，
发现 media_id 不在 state 中即为新上传条目：
  - 已在非根目录 → 尊重位置，只补标签
  - 在根目录 → 按标题/类型规则自动分类到 00~05 文件夹
  - 拿不准 → 放 00-收件箱并写入待确认清单
  - 最后调用 ima_to_notion.py 立即同步到 Notion

用法：
    python3 kb_watch.py --once                 # 检测一次（供定时任务调用）
    python3 kb_watch.py --interval 300         # 每 5 分钟检测一次（常驻）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import ima_to_notion as core  # noqa: E402

STATE_FILE = BASE / "watch_state.json"
REPORT_FILE = BASE / "watch_report.md"
LOG_FILE = BASE / "watch.log"

KB = "ima_kb_lzQIp0sb"
KB_NAME = "崎酒的知识库"
FOLDERS = {
    "00": ("folder_7539544320666368", "00-收件箱"),
    "01": ("folder_7539544320657098", "01-知识文章"),
    "02": ("folder_7539544324860733", "02-研究笔记"),
    "03": ("folder_7539544324850428", "03-设计参考"),
    "04": ("folder_7539544341635428", "04-对话沉淀"),
    "05": ("folder_7539544341635334", "05-项目经验"),
}
THEMES = set(core.NOTION_THEME_OPTIONS)
PROJECTS = set(core.NOTION_PROJECT_OPTIONS)

CID = os.environ["IMA_OPENAPI_CLIENTID"]
KEY = os.environ["IMA_OPENAPI_APIKEY"]
H = {"ima-openapi-clientid": CID, "ima-openapi-apikey": KEY, "Content-Type": "application/json"}


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def api(endpoint, payload):
    r = requests.post("https://ima.qq.com" + endpoint, headers=H, json=payload, timeout=60)
    r.raise_for_status()
    return r.json()


def load_state():
    if not STATE_FILE.exists():
        return {"seen": {}, "last_run": "", "last_report": ""}
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_state(s):
    s["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def move_to_folder(mid, key):
    fid, fname = FOLDERS[key]
    body = {
        "src_knowledge_base_id": KB,
        "dst_knowledge_base_id": KB,
        "dst_folder_id": fid,
        "src_knowledge_base_name": KB_NAME,
        "dst_knowledge_base_name": KB_NAME,
        "dst_folder_name": fname,
        "infos": [{"media_id": mid}],
    }
    res = api("/openapi/wiki/v1/move_knowledge", body)
    results = (res.get("data") or {}).get("move_results", {})
    ret = results.get(mid, {}).get("ret_code", -1)
    if ret != 0:
        raise RuntimeError(f"move failed: {results.get(mid)}")
    return fname


def add_tag(mid, tag):
    api("/openapi/wiki/v1/tag_add", {
        "knowledge_base_id": KB, "kb_name": KB_NAME,
        "item_id": mid, "tag_name": tag,
    })


# 简单规则分类；只用标题/类型，不调用 LLM
NOTE_HINT = re.compile(r"精读|分析|观点|研究|笔记|Playbook|管理学|方法论|提示词|指南解读|总结")
DESIGN_HINT = re.compile(r"设计|UI|界面|配色|视觉|灵感|案例|作品|typography|字体|日历|色彩|交互")
TALK_HINT = re.compile(r"对话|Chat|聊天|记忆|GPT|Claude|Gemini|Agent|访谈")
PROJ_HINT = re.compile(r"复盘|项目|决策|经验|踩坑|实践|落地")

TAG_RULES = [
    (re.compile(r"配色|色彩|颜色|对比度"), "配色"),
    (re.compile(r"视觉|字体|排版|日历|设计感"), "视觉"),
    (re.compile(r"交互|动效|动画|数字"), "交互"),
    (re.compile(r"设计系统|组件|规范"), "设计系统"),
    (re.compile(r"运动|跑步|健身|马拉松|营养"), "运动科学"),
    (re.compile(r"AI|智能体|Agent|GPT|Claude|Gemini|模型"), "AI 协作"),
    (re.compile(r"方法|流程|提示词|Prompt|工作流"), "方法"),
]
PROJECT_RULES = [
    (re.compile(r"A2UI"), "A2UI"),
    (re.compile(r"跑量|看板|马拉松"), "跑量看板"),
    (re.compile(r"作品集|Portfolio"), "作品集"),
]


def classify(item):
    title = item.get("title", "")
    mtype = item.get("media_type")
    if mtype == 11 or NOTE_HINT.search(title):
        return "02", "笔记/分析类"
    if TALK_HINT.search(title):
        return "04", "对话沉淀类"
    if PROJ_HINT.search(title):
        return "05", "项目经验类"
    if DESIGN_HINT.search(title):
        return "03", "设计参考类"
    if mtype in (1, 6, 2, 7):  # PDF / 公众号 / 网页 / Markdown
        return "01", "原始资料（按来源形式）"
    return "00", "无法确定"


def suggest_tags(title):
    tags = []
    for pat, tag in TAG_RULES:
        if pat.search(title) and tag in THEMES and tag not in tags:
            tags.append(tag)
    for pat, tag in PROJECT_RULES:
        if pat.search(title) and tag in PROJECTS and tag not in tags:
            tags.append(tag)
    return tags


def sync_notion():
    p = subprocess.run(
        [sys.executable, str(BASE / "ima_to_notion.py")],
        cwd=str(BASE), capture_output=True, text=True, timeout=1800,
    )
    out = p.stdout + p.stderr
    for line in out.splitlines():
        if "=== done:" in line:
            return line.strip()
    return f"sync exit={p.returncode}: {out[-500:]}"


def once():
    state = load_state()
    items = core.ima_list_kb_items()
    # 注意：ima_list_kb_items 返回条目里带 _folder_id
    new_items = [it for it in items if it["media_id"] not in state["seen"]]
    log(f"KB items={len(items)}, new={len(new_items)}")
    pending, actions = [], []

    for it in new_items:
        mid, title = it["media_id"], it.get("title", "")
        key, reason = classify(it)
        try:
            cur_folder = it.get("_folder_id")
            if cur_folder == KB:  # 根目录 → 自动归档
                folder_name = move_to_folder(mid, key)
                actions.append(f"《{title}》→ {folder_name}（{reason}）")
                if key == "00":
                    pending.append(f"- 《{title}》→ 建议 01-知识文章；原因：{reason}。要改归属吗？")
            else:
                folder_name = next((n for f, n in FOLDERS.values() if f == cur_folder), cur_folder)
                actions.append(f"《{title}》已在 {folder_name}（保留用户位置）")
            for tag in suggest_tags(title):
                add_tag(mid, tag)
            state["seen"][mid] = {
                "title": title,
                "folder": key,
                "tags": suggest_tags(title),
                "seen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        except Exception as e:
            log(f"ERROR {title}: {e!r}")
            pending.append(f"- 《{title}》处理失败：{e}")

    sync_line = sync_notion() if new_items else "无新增，跳过同步"
    report = ["# 自动检测报告", "", f"- 检测时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
              f"- 新条目：{len(new_items)}", "", "## 处理明细"] + [f"- {a}" for a in actions]
    if pending:
        report += ["", "## 待你确认（已放 00-收件箱）"] + pending
    report += ["", f"- Notion 同步：{sync_line}"]
    REPORT_FILE.write_text("\n".join(report) + "\n", encoding="utf-8")
    state["last_report"] = str(REPORT_FILE)
    save_state(state)
    log(f"done. new={len(new_items)} pending={len(pending)}")
    return sync_line


def init_state():
    """把当前知识库里已有的条目全部标记为已处理，避免首次运行误判为新增。"""
    state = load_state()
    for it in core.ima_list_kb_items():
        state["seen"][it["media_id"]] = {
            "title": it.get("title", ""),
            "folder": it.get("_folder_id", ""),
            "tags": it.get("tags", []),
            "seen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    save_state(state)
    log(f"initialized: {len(state['seen'])} existing items marked as seen")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--init", action="store_true", help="把现有条目标记为已处理，不执行任何写入")
    ap.add_argument("--interval", type=int, default=300, help="常驻模式轮询间隔秒，默认300")
    args = ap.parse_args()
    if args.init:
        init_state()
        return 0
    if args.once:
        once()
        return 0
    log(f"watch start, interval={args.interval}s")
    while True:
        try:
            once()
        except Exception as e:
            log(f"watch error: {e!r}")
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
