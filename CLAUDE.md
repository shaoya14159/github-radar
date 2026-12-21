# GitHub 雷达（项目说明）

每天抓取 GitHub Trending + 按主题搜索，打「实用分」，AI 生成中文简介，静态页面展示。
零服务器：GitHub Actions 定时跑 → 提交 data/latest.json → GitHub Pages 托管 index.html。

## 常用命令（PowerShell）
- Python 虚拟环境：`D:\开发工具\github-radar-venv`（用户要求工具都放 D 盘）
- 依次运行：`scraper.py` → `scorer.py` → `summarizer.py`（用上面虚拟环境里的 python.exe）
- 本地看页面：`.claude/launch.json` 里的「看板」（http.server 8000），或 `python -m http.server 8000`

## 结构
- `scraper.py`：Trending 页面解析 + Search API + REST 补全 + Release 检查 → `data/raw.json`（不提交）；`rank_changes()` 排名对比函数也在这里，scorer 复用
- `scorer.py`：噪音过滤 + 实用分（活跃25/协议10/实用信号30/增速25/人气10；30天内且无 Release 扣15并标 `unverified`；连续9个里同类最多4个）→ `data/latest.json`；`data/history.json` 按天记热榜（留 14 天），用于连续上榜和 `weekly` 本周榜
- 2026-12-21 新增：抓取时补 Watch 数（`watchers`，每个项目多 1 次 API 调用，额度不够则为 null）；人气分改为 Star4+Fork3+Watch3；latest.json 多了 `rising`（新星榜，日均新增 Star）和 `acclaimed`（口碑榜，Star/Fork/Watch 综合）；页面多了这两个标签页、卡片 Fork/Watch 数字、3 个新排序项。GitHub 不公开浏览量，没做
- `summarizer.py`：OpenAI 兼容接口，缓存 `data/summary_cache.json`（按 description 指纹失效）；无 Key 时规则兜底且不写缓存；输出 one_liner/intro/uses（卡片的“是什么、能干嘛”）。2026-12-19 的 66 条由 Claude 手写进缓存；GitHub Models 已停用，新项目要中文须配 LLM_API_KEY
- `index.html`：单文件看板，CSS 类名统一 `gr-` 前缀，主题用 `data-theme` 属性；收藏/隐藏存 localStorage（`gr-fav`/`gr-hidden`）
- `.github/workflows/daily_fetch.yml`：每天 UTC 01:00，提交 data/

## 容易踩的坑
- 不配 GITHUB_TOKEN 时只有 60 次/小时：补全到额度用完为止，Release 检查全部跳过（has_releases=null）
- Trending 抓取失败时沿用上次热榜并标 stale，脚本仍返回 0，让后续步骤继续
- 双击打开 index.html（file://）时读的是线上数据；要看本地数据须用本地服务器
- Pages 的 Source 必须是「GitHub Actions」：机器人提交不会触发“从分支部署”
- 排名对比基准存在 latest.json 的 `baseline` 字段，同一天重复运行不覆盖

## 进行中 / 下一步
- 2026-12-19 已上线：https://shaoya14159.github.io/github-radar/ （仓库 shaoya14159/github-radar，公开）。AI 摘要用智谱免费模型 glm-4-flash-250414（密钥 LLM_API_KEY + 变量 LLM_BASE_URL/LLM_MODEL），2026-12-19 实测可用
- 在 bash 双引号字符串里写反引号会真的执行命令，改文档时用 Edit 工具
- 机器人每天提交 data/，本地改代码前先 `git pull --rebase`
