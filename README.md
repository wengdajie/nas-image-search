# NAS 图库

面向手机壳设计与 TikTok Shop 运营的内部工作台。Docker 部署，默认端口 `6680`。

[部署与更新](docs/guide.md) · [群晖 Compose](compose.nas.yaml) · [运营台数据来源](docs/product-radar.md) · [商品主图找设计稿 · 双索引与实测](docs/visual-search.md)

## 图库与搜图

默认按文件名任意位置模糊搜索，支持部分编号、用空格组合关键词，以及跨横线和下划线匹配字母数字编号。可切换「编号前缀」或「包含原文」，并按格式、尺寸或日期筛选。轮播展示近七天新增设计，点图可查看原稿、搜索相似图或进入 AI 二创。支持 PSD、PSB、TIF、AI、PNG、JPG 等格式。

![图库与每日新增轮播](docs/screens/gallery.jpg)

## 样机与商品主图

选择材质、颜色和挂绳，批量合成预览。为每款生成 1:1 的 Instagram 风格商品主图，或对比配色、构图、风格和目标人群。管理员可设置挂绳标签及两套提示词。

![多色样机与一键生成主图](docs/screens/studio.jpg)

## 详情模板

按文件夹查看组合预览，一键打包下载 PSD。镜头素材支持切换子目录并下载整组原文件。

![模板预览与镜头素材分类](docs/screens/templates.jpg)

## 运营与推送

首页汇总手机新品、节日日历、跨境资讯、品牌畅销系列、流行图案和壁纸。钉钉、企业微信和飞书可按频道定时推送每日新增、趋势和 8 个站点的活动。

**世界时间与汇率**　14 个站点城市时钟，按当地时区显示日期和时间。每 5 分钟检查[中国银行牌价](https://www.boc.cn/sourcedb/whpj/)，显示每单位外币折合人民币的买卖均价。现钞与[每日备用报价](https://www.exchangerate-api.com/)单独标注，仅供参考。

**手机新品**　每 30 分钟同步 IT之家、GSMArena、Gizmochina 和 FoneArena，按机型、品牌搜索，区分发布报道、新品预告和待核实爆料。最多保留近 90 天的 400 条报道。

**TikTok 全站热榜**　预载各站最新榜单，历史批次和达人作品按需加载。源站采集出错时，可核对原始文件或切换视频榜。　自动同步 [EinzzCookie / TikTok-Trends](https://huggingface.co/datasets/EinzzCookie/TikTok-Trends/tree/main) 的话题、视频和创作者榜单。保留北京时间近 7 天的所有历史批次，按原顺序展示，含达人作品和来源链接。每小时检查更新，主站不可用时尝试 HF Mirror，不消耗 Apify 额度。

**TikTok 七日选题**　通过 [Apify Creative Center](https://apify.com/cliqtomedia/tiktok-creative-center) 采集行业标签，按机型、风格和 IP 筛选，展示热度曲线、图案搭配、POD 搜索词和视频标签。搜索词用于选题，需在 TikTok Shop 验证。

管理设置 → 趋势 → 配置令牌和 1–4 个站点。默认美国、墨西哥、巴西、德国。北京时间每日 08:00 后采集，每站最多 20 条、单次上限 $0.036、每账期预留上限 $4.50。密钥仅在服务端保存，未配置时不发起采集。

![消息推送与站点多选](docs/screens/notifications.jpg)

## AI 工作区

文生图、批量图生标题、AI 裂变、风格化字母、POD 图案提取、黑白线条画。生成结果按日期存档。主图沿用文生图目录，每次生成调用视觉分析和绘图接口，可能产生费用。

> 截图使用演示素材。图库默认只读，局域网部署前请修改管理员密码。
