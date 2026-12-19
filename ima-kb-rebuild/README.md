# ima 知识库自动同步 Notion（最终版）

## 目录结构（务必保留层级）
    kb_watch.py
    ima_to_notion.py
    meta.json
    .github/workflows/kb-sync.yml

## 说明
- `.github` 是隐藏文件夹，Windows 需勾选「显示 → 隐藏的项目」才能看到。
- Git 不跟踪空文件夹：只要 `.github/workflows/kb-sync.yml` 传上去，目录就自动存在。
- `cron: '1-56/5 * * * *'` 避开整点高峰，约每 5 分钟检测一次。
- 每次运行都会额外执行 `ima_to_notion.py` 兜底同步（按 Notion 已有标题去重，幂等）。
- 状态文件走 Actions Cache，仓库内不放任何含真实标题的文件；日志只输出计数。

## Secrets（Settings → Secrets and variables → Actions）
IMA_OPENAPI_CLIENTID / IMA_OPENAPI_APIKEY / NOTION_TOKEN

## 权限
Settings → Actions → General → Workflow permissions → Read and write permissions

## 验证
Actions → Run workflow 手动跑一次 → 日志出现 `=== done: ... failed=0 ===` 与 `exit=0` 即正常。
之后上传新文件，等待下一个 cron 窗口，Notion 应出现新条目。
