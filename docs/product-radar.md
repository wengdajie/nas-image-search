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

参照上游概览页的卡片布局，首页直接显示图库统计与活动节日倒计时。站点包括英国、美国、墨西哥、巴西、德国、法国、加拿大和日本。每个站点有自己的策划活动，公共假日由 [Nager.Date v4](https://github.com/nager/Nager.Date/blob/main/doc/examples/rest-api.md) 同步到 SQLite，首页从缓存读取。活动按所选站点的代表城市日期计算，图库统计按北京时间计算。外部数据源故障时可使用 2026 年 12 月 10 日获取的 2026–2027 年离线公共假日快照。

## 管理设置

- **Pinterest 趋势** 支持逐行维护关注词，并调整公开趋势的更新间隔。关注词会显示为 Pinterest 搜索入口，并可出现在每日推送中。
- **用户管理** 支持创建与移除成员。移除后旧会话在下次访问时失效，用户名保留用于隔离该成员原有的 AI 任务与存档。
- **消息推送** 支持钉钉已有群机器人 Webhook、企业微信及飞书自定义机器人。可从今日入库、Pinterest 趋势与英国活动节日选择内容。每日按北京时间发送，服务恢复后可补发当天简报，测试消息可单独触发。历史保留 30 天。
- **今日入库** 以当前目录图库首次入库的时间计算。正在扫描的文件会在成功索引后计入。

平台配置参考 [钉钉群机器人](https://dingtalk.apifox.cn/doc-3550006)、[企业微信群机器人](https://cloud.tencent.com.cn/document/product/1759/128391)、[飞书自定义机器人](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot?lang=zh-CN)。
