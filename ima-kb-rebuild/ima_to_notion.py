#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sync an ima.copilot knowledge base into a Notion database.

Usage:
    python3 ima_to_notion.py            # sync (incremental)
    python3 ima_to_notion.py --dry-run  # show plan, no writes

Environment variables (required):
    NOTION_TOKEN, IMA_OPENAPI_CLIENTID, IMA_OPENAPI_APIKEY
Optional:
    NOTION_DATABASE_ID (default: 437c62de-894f-8148-9619-d5b0cc97f137)
    IMA_KB_ID (default: ima_kb_lzQIp0sb)
    IMA_KB_NAME (default: 崎酒的知识库)
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
STATE_FILE = BASE / "state.json"
META_FILE = BASE / "meta.json"
CACHE_DIR = BASE / "cache"
LOG_FILE = BASE / "sync.log"

NOTION_TOKEN = os.environ["NOTION_TOKEN"]
NOTION_DB = os.getenv("NOTION_DATABASE_ID", "437c62de-894f-8148-9619-d5b0cc97f137")
IMA_CID = os.environ["IMA_OPENAPI_CLIENTID"]
IMA_KEY = os.environ["IMA_OPENAPI_APIKEY"]
IMA_KB = os.getenv("IMA_KB_ID", "ima_kb_lzQIp0sb")
IMA_KB_NAME = os.getenv("IMA_KB_NAME", "崎酒的知识库")
NOTION_VERSION = "2022-06-28"

# 与「知识与灵感总库」数据库的 select / multi_select 选项保持一致
NOTION_THEME_OPTIONS = [
    "视觉", "交互", "配色", "数字动效", "设计系统", "对比度",
    "项目决策", "方法", "设计工程", "运动科学", "AI 协作",
]
NOTION_PROJECT_OPTIONS = ["跑量看板", "A2UI", "作品集"]

NOTION_BASE = "https://api.notion.com"
IMA_BASE = "https://ima.qq.com"

SESSION = requests.Session()
_last_notion_call = 0.0


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def notion_request(method, path, **kwargs):
    """Call Notion API with throttling and retry."""
    global _last_notion_call
    url = path if path.startswith("http") else NOTION_BASE + path
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("Authorization", f"Bearer {NOTION_TOKEN}")
    headers.setdefault("Notion-Version", NOTION_VERSION)
    for attempt in range(8):
        dt = time.time() - _last_notion_call
        if dt < 0.36:
            time.sleep(0.36 - dt)
        _last_notion_call = time.time()
        r = SESSION.request(method, url, headers=headers, timeout=90, **kwargs)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", "2")) + 1
            log(f"Notion 429, retry after {wait}s")
            time.sleep(wait)
            continue
        if r.status_code >= 500:
            wait = min(2 ** attempt, 20)
            log(f"Notion {r.status_code}, retry in {wait}s")
            time.sleep(wait)
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Notion {method} {path} -> {r.status_code}: {r.text[:1500]}")
        return r.json() if r.text else {}
    raise RuntimeError(f"Notion request failed after retries: {method} {path}")


def ima_post(endpoint, payload):
    r = SESSION.post(
        IMA_BASE + endpoint,
        json=payload,
        headers={
            "ima-openapi-clientid": IMA_CID,
            "ima-openapi-apikey": IMA_KEY,
            "Content-Type": "application/json",
        },
        timeout=90,
    )
    r.raise_for_status()
    return r.json()


# --------------------------------------------------------------------------
# ima helpers
# --------------------------------------------------------------------------

def ima_list_kb_items():
    """Recursively list all files in the KB (folder structure supported)."""
    items = []

    def walk(folder_id=None, depth=0):
        cursor, pages = "", 0
        while pages < 10:
            body = {
                "cursor": cursor,
                "limit": 50,
                "knowledge_base_id": IMA_KB,
                "knowledge_base_name": IMA_KB_NAME,
            }
            if folder_id:
                body["folder_id"] = folder_id
            res = ima_post("/openapi/wiki/v1/get_knowledge_list", body)
            data = res.get("data", {})
            for it in data.get("knowledge_list", []):
                if it.get("media_type") == 99:
                    if depth < 5:
                        walk(it["media_id"], depth + 1)
                else:
                    it["_folder_id"] = folder_id or IMA_KB
                    items.append(it)
            if data.get("is_end"):
                break
            cursor = data.get("next_cursor", "")
            if not cursor:
                break
            pages += 1

    walk()
    return items


WECHAT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "Mobile/15E148 MicroMessenger/8.0.50(0x1800322d) NetType/WIFI Language/zh_CN"
)


def wechat_html_to_md(html_text):
    """把微信公众号文章页 HTML 转成 Markdown；解析失败返回 None。"""
    try:
        from bs4 import BeautifulSoup
    except Exception:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    node = soup.select_one("#js_content")
    if not node:
        return None
    title = None
    h1 = soup.select_one("#activity-name")
    if h1:
        title = h1.get_text(strip=True)
    if not title:
        m = soup.find("meta", attrs={"property": "og:title"})
        if m:
            title = m.get("content")
    author_node = soup.select_one("#js_name")
    author = author_node.get_text(strip=True) if author_node else ""
    for t in node.select("script,style,noscript"):
        t.decompose()
    lines = []
    if title:
        lines.append(f"# {title}")
        lines.append("")
    if author:
        lines.append(f"> 作者：{author}｜来源：微信公众号文章")
        lines.append("")
    body_lines = []
    for el in node.find_all(["h1", "h2", "h3", "h4", "p", "li", "blockquote"]):
        if el.name in ("p", "li", "blockquote") and el.find_parent(["li", "blockquote"]):
            # 避免 li 内 p 重复
            if el.name != "li" and el.find_parent("li"):
                continue
        txt = el.get_text(" ", strip=True)
        if not txt:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            body_lines.append("## " + txt)
            body_lines.append("")
        elif el.name == "li":
            body_lines.append("- " + txt)
        elif el.name == "blockquote":
            body_lines.append("> " + txt)
        else:
            body_lines.append(txt)
            body_lines.append("")
    md = "\n".join(lines + body_lines).strip()
    return md if len(md) > 50 else None


def ima_download_item(item):
    """Return (bytes, kind, ext). kind: md | pdf | bin"""
    mid = item["media_id"]
    mtype = item.get("media_type")
    if mtype == 11:  # note -> note API
        note_id = mid.rsplit("_", 1)[-1]
        res = ima_post(
            "/openapi/note/v1/export_note",
            {"note_id": note_id, "target_content_format": 1},
        )
        url = res["data"]["content_url"]
        resp = SESSION.get(url, timeout=120)
        resp.raise_for_status()
        return resp.content, "md", ".md"
    if mtype == 99:  # folder
        return b"", "folder", ""
    res = ima_post("/openapi/wiki/v1/export_media_for_ima_sandbox", {"media_id": mid})
    info = (res.get("data") or {}).get("media_content_url_info") or {}
    url = info.get("url", "")
    if not url:
        raise RuntimeError(f"no download url for {mid}")
    headers = info.get("headers") or {}
    if mtype == 6:
        # 公众号文章：export 给的 http 下载内容常是「环境异常」验证页，
        # 带正常 UA 直接抓文章页可以拿到正文（#js_content）。
        try:
            resp = SESSION.get(url, headers={"User-Agent": WECHAT_UA, "Accept-Language": "zh-CN,zh;q=0.9"}, timeout=90)
            if resp.status_code == 200 and "环境异常" not in resp.text and "#js_content" in resp.text:
                md = wechat_html_to_md(resp.text)
                if md:
                    return md.encode("utf-8"), "md", ".md"
        except Exception:
            pass
    resp = SESSION.get(url, headers=headers, timeout=300)
    resp.raise_for_status()
    if mtype == 1:
        return resp.content, "pdf", ".pdf"
    if mtype in (7, 2, 6, 13):
        return resp.content, "md", ".md"
    return resp.content, "bin", ".bin"


def txt_preview(text, n=60):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:n]


# --------------------------------------------------------------------------
# md -> Notion blocks
# --------------------------------------------------------------------------

INLINE_RE = re.compile(r"(\*\*.+?\*\*|`[^`\n]+`|\[[^\]\n]+\]\([^)\n]+\))")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
UL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
TODO_RE = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+(.*)$")
OL_RE = re.compile(r"^\s*\d+\.\s+(.*)$")
HR_RE = re.compile(r"^\s*([-*_])\s*(\1\s*){2,}$")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$|^\s*\|?\s*:?-{3,}:?\s*\|?\s*$")


def split_rich(content):
    """Split plain text into <=2000 char chunks."""
    chunks = []
    while len(content) > 2000:
        chunks.append(content[:2000])
        content = content[2000:]
    if content or not chunks:
        chunks.append(content)
    return chunks


def rt(content, bold=False, code=False, link=None, italic=False):
    out = []
    if content is None:
        return out
    for ch in split_rich(content.replace("\u200b", "\n")):
        if not ch:
            continue
        item = {"type": "text", "text": {"content": ch}}
        if link:
            item["text"]["link"] = {"url": link}
        if bold or code or italic:
            item["annotations"] = {}
            if bold:
                item["annotations"]["bold"] = True
            if code:
                item["annotations"]["code"] = True
            if italic:
                item["annotations"]["italic"] = True
        out.append(item)
    return out


def inline_rt(text):
    """Parse a limited subset of inline markdown into rich_text array."""
    out = []
    pos = 0
    for m in INLINE_RE.finditer(text):
        if m.start() > pos:
            out.extend(rt(text[pos:m.start()]))
        tok = m.group(1)
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            out.extend(rt(tok[2:-2], bold=True))
        elif tok.startswith("`") and tok.endswith("`"):
            out.extend(rt(tok[1:-1], code=True))
        elif tok.startswith("["):
            mm = re.match(r"\[([^\]]+)\]\(([^)]+)\)", tok)
            if mm:
                out.extend(rt(mm.group(1), link=mm.group(2)))
            else:
                out.extend(rt(tok))
        pos = m.end()
    if pos < len(text):
        out.extend(rt(text[pos:]))
    return out or rt("")


ALLOWED_CODE_LANGUAGES = {
    "abap", "abc", "agda", "arduino", "ascii art", "assembly", "bash", "basic", "bnf", "c",
    "c#", "c++", "clojure", "coffeescript", "coq", "css", "dart", "dhall", "diff", "docker",
    "ebnf", "elixir", "elm", "erlang", "f#", "flow", "fortran", "gherkin", "glsl", "go",
    "graphql", "groovy", "haskell", "hcl", "html", "idris", "java", "javascript", "json",
    "julia", "kotlin", "latex", "less", "lisp", "livescript", "llvm ir", "lua", "makefile",
    "markdown", "markup", "matlab", "mathematica", "mermaid", "nix", "notion formula",
    "objective-c", "ocaml", "pascal", "perl", "php", "plain text", "powershell", "prolog",
    "protobuf", "purescript", "python", "r", "racket", "reason", "ruby", "rust", "sass",
    "scala", "scheme", "scss", "shell", "smalltalk", "solidity", "sql", "swift", "toml",
    "typescript", "vb.net", "verilog", "vhdl", "visual basic", "webassembly", "xml", "yaml",
    "java/c/c++/c#",
}


def code_block(content, lang):
    lang_map = {
        "js": "javascript",
        "ts": "typescript",
        "sh": "shell",
        "bash": "shell",
        "zsh": "shell",
        "md": "markdown",
        "markdown": "markdown",
        "html": "html",
        "css": "css",
        "json": "json",
        "python": "python",
        "py": "python",
        "text": "plain text",
        "txt": "plain text",
    }
    raw_lang = (lang or "").strip().lower()
    language = lang_map.get(raw_lang, raw_lang or "plain text")
    if language not in ALLOWED_CODE_LANGUAGES:
        language = "plain text"
    blocks = []
    # Notion code block text limit is 2000 chars per rich_text item
    for chunk in split_rich(content):
        blocks.append(
            {
                "object": "block",
                "type": "code",
                "code": {
                    "rich_text": [{"type": "text", "text": {"content": chunk}}],
                    "language": language,
                    "caption": [],
                },
            }
        )
    return blocks


def parse_table(lines):
    rows = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        cells = [c.strip() for c in s.split("|")]
        rows.append(cells)
    ncols = max(len(r) for r in rows) if rows else 0
    rows = [r + [""] * (ncols - len(r)) for r in rows]
    table_rows = []
    for r in rows:
        table_rows.append(
            {
                "object": "block",
                "type": "table_row",
                "table_row": {"cells": [inline_rt(c) for c in r]},
            }
        )
    return {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": ncols,
            "has_column_header": True,
            "has_row_header": False,
            "children": table_rows,
        },
    }


def is_block_start(line):
    if HEADING_RE.match(line):
        return True
    if HR_RE.match(line) and line.strip():
        return True
    if line.lstrip().startswith("```"):
        return True
    if line.lstrip().startswith(">"):
        return True
    if line.lstrip().startswith("|"):
        return True
    if TODO_RE.match(line) or UL_RE.match(line) or OL_RE.match(line):
        return True
    return False


def md_to_blocks(md_text):
    text = md_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    blocks = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        s = line.strip()

        # code fence
        if s.startswith("```"):
            lang = s[3:].strip()
            i += 1
            buf = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            if i < n:
                i += 1  # skip closing fence
            blocks.extend(code_block("\n".join(buf), lang))
            continue

        # heading
        hm = HEADING_RE.match(s)
        if hm:
            level = min(len(hm.group(1)), 3)
            blocks.append(
                {
                    "object": "block",
                    "type": f"heading_{level}",
                    f"heading_{level}": {"rich_text": inline_rt(hm.group(2).strip())},
                }
            )
            i += 1
            continue

        # divider
        if re.match(r"^([-*_])\s*(\1\s*){2,}$", s):
            blocks.append({"object": "block", "type": "divider", "divider": {}})
            i += 1
            continue

        # quote block (collect consecutive > lines)
        if s.startswith(">"):
            qlines = []
            while i < n and lines[i].strip().startswith(">"):
                q = re.sub(r"^\s*>\s?", "", lines[i])
                qlines.append(q)
                i += 1
            qtext = "\n".join(qlines).strip("\n")
            # 去掉引用块里相邻的零宽空格造成的粘帖
            qtext = qtext.replace("\u200b", "\n")
            blocks.append(
                {"object": "block", "type": "quote", "quote": {"rich_text": inline_rt(qtext)}}
            )
            continue

        # table
        if s.startswith("|"):
            tlines = []
            while i < n and lines[i].strip().startswith("|"):
                if not TABLE_SEP_RE.match(lines[i]):
                    tlines.append(lines[i])
                i += 1
            if tlines:
                blocks.append(parse_table(tlines))
            continue

        # todo / bullet / numbered
        tm = TODO_RE.match(line)
        if tm:
            blocks.append(
                {
                    "object": "block",
                    "type": "to_do",
                    "to_do": {
                        "rich_text": inline_rt(tm.group(2).strip()),
                        "checked": tm.group(1).lower() == "x",
                    },
                }
            )
            i += 1
            continue

        um = UL_RE.match(line)
        if um:
            blocks.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {"rich_text": inline_rt(um.group(1).strip())},
                }
            )
            i += 1
            continue

        om = OL_RE.match(line)
        if om:
            blocks.append(
                {
                    "object": "block",
                    "type": "numbered_list_item",
                    "numbered_list_item": {"rich_text": inline_rt(om.group(1).strip())},
                }
            )
            i += 1
            continue

        # paragraph: collect until blank or next block-start
        para = [s]
        i += 1
        while i < n and lines[i].strip() and not is_block_start(lines[i]):
            para.append(lines[i].strip())
            i += 1
        blocks.append(
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": inline_rt("\n".join(para))},
            }
        )
    return blocks


# --------------------------------------------------------------------------
# Notion helpers
# --------------------------------------------------------------------------

def get_title_from_page(page):
    for k, v in page.get("properties", {}).items():
        if v.get("type") == "title":
            return "".join(x.get("plain_text", "") for x in v.get("title", []))
    return ""


def get_url_from_page(page):
    for k, v in page.get("properties", {}).items():
        if v.get("type") == "url":
            return v.get("url")
    return None


def query_all_pages():
    out, cursor = [], None
    while True:
        payload = {"page_size": 100}
        if cursor:
            payload["start_cursor"] = cursor
        res = notion_request("POST", f"/v1/databases/{NOTION_DB}/query", json=payload)
        out.extend(res.get("results", []))
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return out


def append_blocks(page_id, blocks):
    total = 0
    for i in range(0, len(blocks), 100):
        chunk = blocks[i:i + 100]
        notion_request("PATCH", f"/v1/blocks/{page_id}/children", json={"children": chunk})
        total += len(chunk)
        if i + 100 < len(blocks):
            time.sleep(0.2)
    return total


def clear_page_blocks(page_id):
    removed = 0
    while True:
        res = notion_request("GET", f"/v1/blocks/{page_id}/children?page_size=100")
        results = res.get("results", [])
        if not results:
            break
        for b in results:
            notion_request("DELETE", f"/v1/blocks/{b['id']}")
            removed += 1
        if not res.get("has_more"):
            # 再查一次，确保全部删净
            res2 = notion_request("GET", f"/v1/blocks/{page_id}/children?page_size=100")
            if not res2.get("results"):
                break
    return removed


def upload_file_to_notion(filename, data, content_type="application/pdf"):
    res = notion_request(
        "POST",
        "/v1/file_uploads",
        json={"mode": "single_part", "filename": filename, "content_type": content_type},
    )
    upload_id = res["id"]
    upload_url = res.get("upload_url") or f"{NOTION_BASE}/v1/file_uploads/{upload_id}/send"
    for attempt in range(6):
        r = SESSION.post(
            upload_url,
            headers={
                "Authorization": f"Bearer {NOTION_TOKEN}",
                "Notion-Version": NOTION_VERSION,
            },
            files={"file": (filename, data, content_type)},
            timeout=300,
        )
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", "2")) + 1)
            continue
        if r.status_code >= 500:
            time.sleep(min(2 ** attempt, 15))
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Notion file upload -> {r.status_code}: {r.text[:1000]}")
        return upload_id
    raise RuntimeError("Notion file upload failed after retries")


def rich_prop(text):
    return {"rich_text": rt(text)}


def build_create_properties(title, meta):
    props = {"名称": {"title": rt(title)}}
    props["来源"] = {"select": {"name": "ima"}}
    props["状态"] = {"select": {"name": "待整理"}}
    if meta.get("类型"):
        props["类型"] = {"select": {"name": meta["类型"]}}
    if meta.get("URL"):
        props["URL"] = {"url": meta["URL"]}
    if meta.get("主题"):
        props["主题"] = {"multi_select": [{"name": x} for x in meta["主题"]]}
    for k in ("解决什么问题", "值得借鉴", "怎么验证"):
        if meta.get(k):
            props[k] = rich_prop(str(meta[k]))
    return props


# --------------------------------------------------------------------------
# sync logic
# --------------------------------------------------------------------------

def norm_title(s):
    s = (s or "").strip()
    s = re.sub(r"\.(pdf|md|markdown|txt|docx)$", "", s, flags=re.I)
    s = re.sub(r"[\s\u3000《》「」『』：:｜|（）()\[\]【】\-_—\.·,，、!！?？\"'“”‘’]", "", s)
    return s.lower()


def load_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_state(state):
    state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def ensure_cache_file(mid, data, ext):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", mid)[:80]
    p = CACHE_DIR / (safe + ext)
    p.write_bytes(data)
    return p


def resolve_meta(meta_cfg, item, md_title=None):
    mid = item["media_id"]
    kb_title = item.get("title", "")
    out = dict(meta_cfg.get("defaults", {}))
    overrides = meta_cfg.get("by_media_id", {}).get(mid)
    if not overrides:
        for candidate in (kb_title, md_title):
            if candidate and candidate in meta_cfg.get("by_title", {}):
                overrides = meta_cfg["by_title"][candidate]
                break
    if overrides:
        out.update(overrides)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    meta_cfg = load_json(META_FILE, {"defaults": {}, "by_title": {}, "by_media_id": {}})
    state = load_json(STATE_FILE, {"database_id": NOTION_DB, "kb_id": IMA_KB, "items": {}})
    state.setdefault("items", {})
    state["database_id"] = NOTION_DB
    state["kb_id"] = IMA_KB

    log("=== sync start ===")
    kb_items = ima_list_kb_items()
    log(f"ima KB items: {len(kb_items)}")

    db_pages = query_all_pages()
    by_title, by_url = {}, {}
    for p in db_pages:
        t = norm_title(get_title_from_page(p))
        if t:
            by_title[t] = p
        u = get_url_from_page(p)
        if u:
            by_url[u] = p
    log(f"notion existing rows: {len(db_pages)}")

    created = updated = skipped = unchanged = failed = 0

    for item in kb_items:
        mid = item["media_id"]
        mtype = item.get("media_type")
        kb_title = item.get("title", "")
        try:
            if mtype == 99:
                log(f"skip folder: {kb_title}")
                continue
            meta = resolve_meta(meta_cfg, item)
            data, kind, ext = ima_download_item(item)
            if kind == "md":
                md_text = data.decode("utf-8", errors="replace")
                first_h1 = next((ln.lstrip("# ").strip() for ln in md_text.splitlines() if ln.startswith("# ")), None)
                if first_h1:
                    meta2 = resolve_meta(meta_cfg, item, md_title=first_h1)
                    meta = meta2
                title = meta.get("title_override") or first_h1 or kb_title
                if title.lower().endswith((".pdf", ".md")):
                    title = title.rsplit(".", 1)[0]
            else:
                title = meta.get("title_override") or re.sub(r"\.(pdf)$", "", kb_title, flags=re.I)

            # 若 meta 里没有指定主题/项目，用 ima 知识库里的标签自动填充
            item_tags = item.get("tags") or []
            if item_tags:
                if not meta.get("主题"):
                    meta["主题"] = [t for t in item_tags if t in NOTION_THEME_OPTIONS]
                if not meta.get("项目"):
                    meta["项目"] = [t for t in item_tags if t in NOTION_PROJECT_OPTIONS]

            digest = hashlib.sha256(data).hexdigest()
            st = state["items"].get(mid)

            if st and st.get("hash") == digest and st.get("notion_page_id"):
                log(f"unchanged: {title}")
                unchanged += 1
                continue

            norm = norm_title(title)
            existing = by_title.get(norm)
            if not existing and meta.get("URL"):
                existing = by_url.get(meta["URL"])
            if existing and not (st and st.get("managed")):
                # 用户已有的整理条目：只建立映射，不改动内容
                state["items"][mid] = {
                    "title": title,
                    "media_type": mtype,
                    "hash": digest,
                    "notion_page_id": existing["id"],
                    "managed": False,
                    "reason": "matched existing notion row, left untouched",
                    "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                if not args.dry_run:
                    save_state(state)
                log(f"skip (existing notion row, untouched): {title} -> {existing['id']}")
                skipped += 1
                continue

            if args.dry_run:
                log(f"[dry-run] would {'update' if st and st.get('managed') else 'create'}: {title} ({kind}, {len(data)} bytes)")
                continue

            if kind == "pdf":
                up_id = upload_file_to_notion(kb_title if kb_title.lower().endswith(".pdf") else title + ".pdf", data)
                blocks = [
                    {
                        "object": "block",
                        "type": "file",
                        "file": {
                            "type": "file_upload",
                            "file_upload": {"id": up_id},
                            "caption": rt("PDF 原文件（同步自 ima 知识库「" + IMA_KB_NAME + "」）"),
                        },
                    },
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": rt("来源：ima 知识库「" + IMA_KB_NAME + "」· 自动同步")},
                    },
                ]
            else:
                blocks = md_to_blocks(md_text)

            if st and st.get("managed") and st.get("notion_page_id"):
                page_id = st["notion_page_id"]
                # update title if changed
                if norm_title(st.get("title", "")) != norm_title(title):
                    notion_request("PATCH", f"/v1/pages/{page_id}", json={"properties": {"名称": {"title": rt(title)}}})
                clear_page_blocks(page_id)
                appended = append_blocks(page_id, blocks)
                st.update(
                    {
                        "title": title,
                        "hash": digest,
                        "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "blocks": appended,
                    }
                )
                state["items"][mid] = st
                updated += 1
                log(f"updated: {title} ({appended} blocks) page={page_id}")
            else:
                props = build_create_properties(title, meta)
                page = notion_request(
                    "POST",
                    "/v1/pages",
                    json={
                        "parent": {"database_id": NOTION_DB},
                        "properties": props,
                    },
                )
                page_id = page["id"]
                appended = append_blocks(page_id, blocks)
                state["items"][mid] = {
                    "title": title,
                    "media_type": mtype,
                    "hash": digest,
                    "notion_page_id": page_id,
                    "managed": True,
                    "blocks": appended,
                    "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                created += 1
                log(f"created: {title} ({appended} blocks) page={page_id}")

            save_state(state)
            # refresh existing index so later duplicates in same run are detected
            by_title[norm_title(title)] = {"id": page_id, "properties": {}}

        except Exception as e:
            failed += 1
            log(f"ERROR processing {kb_title} ({mid}): {e!r}")
            continue

    if not args.dry_run:
        save_state(state)
    log(f"=== done: created={created} updated={updated} skipped={skipped} unchanged={unchanged} failed={failed} ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
