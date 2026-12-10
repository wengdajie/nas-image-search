# Product Radar 调研与 NAS 首页集成

调研版本为 [Baodan168/product-radar 的 4b389a3](https://github.com/Baodan168/product-radar/tree/4b389a3e907e644a023adf756b7dbfffc520e73c)。项目服务于 Amazon UK 选品与运营，门户聚合选品平台、跨境资讯和补货跟进。

## 上游架构与模块

| 模块 | 现有实现与依赖 |
| --- | --- |
| 多源采集 | `cron_scan.sh` 和上游 Hermes 定时任务调度扫描。`run_scan_v2.py` 汇集 Amazon UK、TikTok Shop、Google Trends、Reddit 与 AnySearch 等信号，发现流程还使用 1688 供应侧信息。采集依赖 Python、requests、urllib3、BeautifulSoup、lxml、curl_cffi 与 Playwright，部分采集方式依赖浏览器和服务凭据。 |
| 评估与报告 | `scanner.py` 应用类目和筛选规则，`scoring_engine.py` 结合需求、竞争和其他信号评分。`calc_profit.py`、`festival_engine.py` 和竞品模块分别处理利润、节日和产品分析。定时扫描输出 JSON，发现快照包含上游整理的需求线索和建议。 |
| 页面与发布 | Python 3.12 运行 `generate_platform.py` 和 `generate_portal.py`，根据数据生成 HTML 和 JS。页面使用原生 JavaScript 与共享 CSS。GitHub Actions 构建、校验并发布到 GitHub Pages。看板同步另有 Cloudflare Worker 代理。 |
| 跨境资讯和补货 | 跨境资讯由独立的 `kj-news-radar` 提供。领星 ERP 补货分析来自上游本地的 `product-analysis`，仓库包含发布用静态产物。两者可通过上游门户访问。 |

参考 [整体架构](https://github.com/Baodan168/product-radar/blob/main/ARCHITECTURE.md)、[采集入口](https://github.com/Baodan168/product-radar/blob/main/run_scan_v2.py)、[依赖清单](https://github.com/Baodan168/product-radar/blob/main/requirements.txt) 和 [发布流程](https://github.com/Baodan168/product-radar/blob/main/.github/workflows/update.yml)。

## NAS 首页数据流

| 首页区块 | 公开数据 |
| --- | --- |
| 每日选品 | `data/discovery/YYYY-MM-DD.json`，按北京时间查找最近一周内的最新快照 |
| 榜单新进 | `data/bestseller_snapshots/trend_digest.json`，展示上游记录的新上榜商品和 Amazon UK 链接 |
| 类目关键词 | `data/category_trends/UK/_index.json`，支持类目切换。手机配件类有公开关键词时优先展示，否则默认打开首个有词的类目 |

后台约每小时同步这三类公开快照，GitHub Raw 请求异常时使用 GitHub Contents API 读取同一文件。SQLite 按来源记录数据日期、最近成功时间和刷新错误。首页从本地 API 读取缓存，来源故障时展示上次成功结果和状态。完整选品页面、资讯与补货跟进通过上游门户访问。参见 [GitHub Contents API](https://docs.github.com/en/rest/repos/contents#get-repository-content)。

## 管理设置

- **Pinterest 趋势** 支持逐行维护关注词，并调整公开趋势的更新间隔。关注词会显示为 Pinterest 搜索入口，并可出现在每日推送中。
- **用户管理** 支持创建与移除成员。移除后旧会话在下次访问时失效，用户名保留用于隔离该成员原有的 AI 任务与存档。
- **消息推送** 支持钉钉已有群机器人 Webhook、企业微信及飞书自定义机器人。可从今日入库、Pinterest 趋势和选品雷达选择内容。每日按北京时间发送，服务恢复后可补发当天简报，测试消息可单独触发。历史保留 30 天。
- **今日入库** 以当前目录图库首次入库的时间计算。正在扫描的文件会在成功索引后计入。

平台配置参考 [钉钉群机器人](https://dingtalk.apifox.cn/doc-3550006)、[企业微信群机器人](https://cloud.tencent.com.cn/document/product/1759/128391)、[飞书自定义机器人](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot?lang=zh-CN)。
