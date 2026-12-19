# GitHub 雷达

每天自动抓取 GitHub 热榜（Trending），并按「实用分」挑出真正值得用的项目，附 AI 中文一句话介绍。
零服务器成本：GitHub Actions 定时跑脚本 + GitHub Pages 托管静态页面。

## 目录结构

```
├── scraper.py                   抓取：Trending 页面 + Search API，REST API 补全元数据，输出 data/raw.json
├── scorer.py                    打分 + 噪音过滤，输出 data/latest.json（trending / practical 两个列表）
├── summarizer.py                AI 中文摘要（带缓存 data/summary_cache.json），回写 latest.json
├── index.html                   看板页面（原生 HTML/CSS/JS，无需构建）
├── requirements.txt
├── .nojekyll                    让 GitHub Pages 原样发布，不走 Jekyll
├── .github/workflows/daily_fetch.yml   每日定时任务
└── data/                        latest.json、history.json、summary_cache.json（自动生成并提交）
```

## GitHub Secrets / Variables 清单

在仓库 **Settings（设置）→ Secrets and variables（密钥和变量）→ Actions** 里添加：

| 名称 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `GITHUB_TOKEN` | 自动提供 | — | Actions 自带，不用手动加 |
| `LLM_API_KEY` | Secret | 想要 AI 摘要就填 | 大模型接口的 Key；不填会用规则生成简介 |
| `LLM_BASE_URL` | Secret 或 Variable | 否 | 默认 `https://api.openai.com/v1`；DeepSeek 填 `https://api.deepseek.com/v1` |
| `LLM_MODEL` | Secret 或 Variable | 否 | 默认 `gpt-4o-mini`；DeepSeek 填 `deepseek-chat` |
| `TRENDING_LANGUAGES` | Variable | 否 | 额外抓取的语言热榜，默认 `python,typescript,go,rust` |
| `SEARCH_TOPICS` | Variable | 否 | 主题，默认 `cli,self-hosted,developer-tools,productivity` |

## 本地运行（Windows PowerShell）

```powershell
python -m venv D:\开发工具\github-radar-venv
D:\开发工具\github-radar-venv\Scripts\python.exe -m pip install -r requirements.txt
$env:GITHUB_TOKEN = "你的令牌（可不填）"; $env:LLM_API_KEY = "你的Key（可不填）"
D:\开发工具\github-radar-venv\Scripts\python.exe scraper.py
D:\开发工具\github-radar-venv\Scripts\python.exe scorer.py
D:\开发工具\github-radar-venv\Scripts\python.exe summarizer.py
D:\开发工具\github-radar-venv\Scripts\python.exe -m http.server 8000
```
然后浏览器打开 http://localhost:8000 。不要直接双击 index.html（浏览器会拦截读取 json）。

## 部署到 GitHub Pages

1. 在 GitHub 新建一个仓库（Public 公开仓库，Pages 免费），把本目录所有文件推上去。
2. **Settings → Actions → General → Workflow permissions**：选 **Read and write permissions（读写权限）**，保存。
3. **Settings → Secrets and variables → Actions**：按上表添加 `LLM_API_KEY` 等。
4. **Actions** 页面 → 左侧选「每日抓取 GitHub 热门与实用项目」→ **Run workflow（运行工作流）**，等 2～5 分钟变绿。
5. **Settings → Pages**：Source 选 **GitHub Actions**（这一步要在第 4 步之前做）。不要选“从分支部署”，否则每天自动提交的数据不会重新发布。
6. 1～2 分钟后访问 `https://你的用户名.github.io/仓库名/`。之后每天北京时间 9 点自动更新。

## 常见报错排查

| 现象 | 原因与解决 |
|---|---|
| Actions 推送时报 `Permission denied` / `403` | 第 2 步没改成「读写权限」 |
| 日志出现 `GitHub API 额度已用完` | 本地没配 `GITHUB_TOKEN`；在 Actions 里不会出现，本地可用 `gh auth token` 获取 |
| `Trending 抓取失败` | GitHub 改版或临时拦截；会保留上次热榜，页面顶部显示提示，精选列表照常更新 |
| `LLM 接口鉴权失败（HTTP 401）` | Key 错了，或 `LLM_BASE_URL` 与 Key 不是同一家 |
| 摘要显示的是英文原简介 | 没配 `LLM_API_KEY`，或超过单次上限 `MAX_NEW_SUMMARIES`（下次会接着补） |
| 页面显示「暂时读不到数据」 | 还没跑过工作流；或本地直接双击打开了网页 |
| Pages 打开 404 | 第 5 步没设置，或刚设置还在部署，等 1～2 分钟 |
| 定时任务不触发 | 仓库 60 天无活动时 GitHub 会暂停定时任务，到 Actions 页面重新启用 |
