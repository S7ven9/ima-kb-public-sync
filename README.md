# ima 知识库新上传 → 自动同步 Notion（公开仓库·脱敏版）

## 这个版本解决什么问题

GitHub 公开仓库**完全免费**、每 5 分钟跑一次（低延迟），但公开仓库的文件和日志所有人可见。
本版本已做脱敏处理：

- 仓库里**不放任何状态文件**（`watch_state.json`、`state.json` 里含真实资料标题）
- 状态改存 GitHub Actions Cache（公众无法读取缓存内容）
- 运行日志只输出条目数量，**不输出任何标题**（完整日志随临时 runner 销毁）
- `meta.json` 替换为空模板，不含你的私人备注和链接

> 代价：历史条目在 `meta.json` 里的定制属性（如标题改写、主题覆盖）不会重新写入 Notion，
> 但这些条目在 Notion 里已存在、同步时会自动跳过，不会被破坏。新上传的条目不受影响。

## 手机浏览器配置步骤

### 1. 新建公开仓库

GitHub → New repository → 名字随意（如 `ima-kb-public-sync`）→ 选 **Public** → 勾选 Add a README → Create。

### 2. 上传文件

把本压缩包里的**全部文件上传到仓库根目录**：

- `kb_watch.py`
- `ima_to_notion.py`
- `meta.json`（空模板，保持原样）
- `.github/workflows/kb-watch.yml`（注意保留 `.github/workflows/` 层级）

手机端若无法创建点开头的 `.github` 目录，用一次电脑上传，或浏览器切"桌面版网站"重试。

### 3. 添加 3 个 Secrets

仓库 **Settings → Secrets and variables → Actions → New repository secret**，添加：

| Name | Value |
|---|---|
| `IMA_OPENAPI_CLIENTID` | `ima.qq.com/agent-interface` 里的 Client ID |
| `IMA_OPENAPI_APIKEY` | 同上，API Key |
| `NOTION_TOKEN` | 你的 Notion Integration Secret（`ntn_...`） |

公开仓库的 Secrets 同样加密保存，不会出现在日志或页面里。

### 4. 开启缓存写入权限

仓库 **Settings → Actions → General → Workflow permissions** → 选 **Read and write permissions** → Save。
（缓存保存需要 `actions: write`，否则状态无法跨运行保存，每次都会把现有条目当新增。）

### 5. 手动试跑

**Actions** → 选 `ima 知识库新上传自动同步 Notion（公开仓库脱敏版）` → **Run workflow**。

第一次运行会自动把知识库现有条目标记为"已处理"（不会重复写入 Notion），屏幕只显示 `state initialized` 和条目计数。之后每 5 分钟自动检测一次。

## 验证

1. 在 ima 知识库页面上传一个小文件
2. 最多等 5 分钟 → Actions 里看运行记录，`KB items=..., new=1`、`exit=0` 即成功
3. 去 Notion「知识与灵感总库」看是否多了对应条目

日志里永远只有计数，看不到标题——这是脱敏设计，不是出错。

## 排错

- 若 `exit` 非 0：点开该次运行，日志会显示错误码但不含标题。常见原因是 Secret 填错或权限未开。
- 若一直 `new=0` 但没同步：检查第 4 步缓存权限是否开启。
- 想看完整日志：需临时把仓库改为 Private 并在 workflow 里去掉 `> /tmp/kb-run.log 2>&1`，排查后改回。
