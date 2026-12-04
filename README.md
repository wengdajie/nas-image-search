# NAS 图库

一个在 NAS 或局域网主机上运行的 Docker 图库。支持以图搜图、Pinterest 和 Google 在线搜图、原件下载和批量文件管理。

## 低配置 NAS 与多颜色样机

默认给图库容器分配最多一个 CPU 核、768 MiB 内存，禁用额外的容器交换空间。扫描默认使用一个转换线程。可在项目的 `.env` 设置 `NAS_GALLERY_CPUSET`（群晖部署默认绑定 CPU 0；普通 Compose 使用 `NAS_GALLERY_CPUS`）、`NAS_GALLERY_MEMORY`、`NAS_SCAN_WORKERS`（1 或 2），重新创建图库容器后生效。已有自定义 Compose 的项目需要同步服务中的资源配置。单次解码预算默认 256 MiB，可用 `NAS_GALLERY_DECODE_MB` 调整。超出预算的 Photoshop 素材优先使用嵌入预览，缺少可用预览的超大文件会记入扫描问题。

在管理设置的「样机模板」填写产品组，每个颜色各添加一套底图和蒙版。图库的「样机预览」选择产品组后会同时显示该组各色效果。已有样机可通过「编辑」加入产品组。详情模板的原尺寸转换结果自动保存在 `data/detail-previews`，根据源文件状态更新，缓存预算为 512 MiB。

## 群晖 Container Manager 全新部署

1. 在 File Station 中选择项目存放位置，例如 `/volume1/docker/nas-gallery-new`。新建一个空目录，并在其中创建 `data` 和 `thumbnails`。Docker Compose 也能自动创建这两个目录。原图库使用另一个现有目录，安装包和项目数据都放在原图库之外。
2. 下载[完整 NAS YAML](compose.nas.yaml) 到项目目录，可命名为 `compose.nas.yaml`。修改顶部的 `/volume1/design` 为真实的图库绝对路径。只扫描其中一个子目录时，可设置 `NAS_LIBRARY_SUBDIR`。群晖用上传 YAML 或粘贴内容的方式均可。
3. 配置读取权限。容器用 UID/GID `10001` 运行。已有图库读者组时使用该组，否则在「控制面板 → 用户与群组」创建本地组，例如 `gallery-readers`。在原图库「属性 → 权限」授予该组读取文件、列出目录和遍历目录权限，应用到文件夹、子文件夹和文件。在群晖终端执行 `getent group gallery-readers`，第三列是数字 GID；也可以查看 `/etc/group` 中该组的记录。在 YAML 的 `group_add` 中填写该数字，或设置 `NAS_LIBRARY_GID`。已有属于 UID/GID 10001 的读取权限时保留默认值。空的项目数据目录会在首次启动时初始化；复用有内容的目录时，UID 10001 需要有读写和遍历权限。
4. 默认管理员账号为 `admin`，密码为 `adminadmin`。可在项目环境变量或同目录的 `.env` 中通过 `NAS_ADMIN_USERNAME` 和 `NAS_ADMIN_PASSWORD` 覆盖，已有设置会继续生效。成员在登录页仅用用户名和密码注册，分类、标签、目录及数据源设置由管理员管理。默认图库只读，如需上传和移动请设置 `NAS_LIBRARY_READ_ONLY=false` 并授予目录写权限。
5. 在「Container Manager → 项目 → 新增」中选择刚建的项目路径，导入 YAML，创建并启动。若改用终端，则进入项目目录后执行下面两行。GUI 和终端任选一种，使用同一个项目名管理后续更新。

   ```sh
   docker compose -f compose.nas.yaml pull gallery &&
   docker compose -f compose.nas.yaml up -d --pull never
   ```

6. 在浏览器打开 `http://NAS的IP:6680`。沿用旧项目时，将旧 `.env` 的 `NAS_GALLERY_PORT` 改为 `6680`。默认仅映射宿主机端口 `6680`，使用管理员账号登录工作台。点击「扫描更新」，或等待首次自动扫描。在 `/api/status` 查看 `version`、`indexed`、`scan_failures`。成功索引一个文件后，项目应有 `data/gallery.sqlite3` 和 `thumbnails/*.png`。用一张已知图片测试「找原稿」和「找相似素材」。管理员在「管理设置」中可配置尺寸分类与样机。

### 更新、恢复和排错

- **更新**：使用 `latest` 时先拉取，再重建；仅重启旧容器会继续使用它原来的镜像。如要固定版本，将 YAML 的 `image` 改为包含 `sha-…` 标签的完整镜像名。固定版本更新时需要更换标签。沿用同一个项目目录即可复用索引、模板和缩略图。
- **全新建库**：默认 Compose 挂载原图库、独立详情模板目录、项目的 `data/` 和 `thumbnails/`。项目目录已有数据库时会继续使用；想从零测试可以另选空项目目录。备份已投入使用的项目时，先停止图库，再复制这两个数据目录及项目配置。
- **恢复历史命名卷**：需要导入旧版 `gallery_data` 时，可另外下载 [compose.legacy.yaml](compose.legacy.yaml) 到同一目录。先停止旧服务，在原项目名下运行 `docker compose -f compose.nas.yaml -f compose.legacy.yaml up -d`。旧卷以只读方式挂载到 `/previous-data`，在 `data/gallery.sqlite3` 尚不存在时迁移数据库。更换过项目名时，在附加 YAML 的 `volumes.gallery_data.name` 填写实际旧卷名。
- **下载出现 unexpected EOF**：重新拉取同一镜像，成功后再启动。连续失败时检查 NAS 的容器存储剩余空间和到 GHCR 的连接。
- **端口占用**：调整 `NAS_GALLERY_PORT` 后重新部署。打开网页时使用对应的浏览器端口。
- **启动后索引为零**：先看 `/api/status` 和「查看扫描问题」。遇到 `Permission denied: /library` 时核对实际挂载路径、目录 ACL 和 `NAS_LIBRARY_GID`。日志中若出现 `previous.backup(destination)`，请核对容器实际镜像版本并重新拉取、重建。

## 从源码部署

1. 将项目目录放到有 Docker Compose 的主机上。例如在群晖上，可将共享目录设为 `/volume1/design`。
2. 复制 `.env.example` 为 `.env`，核对管理员凭据，把 `NAS_LIBRARY_PATH` 设为 **Docker 主机** 上真实存在的共享目录绝对路径。Docker 运行在另一台 Linux 主机时，先将 SMB 或 NFS 共享挂到该主机，再填写挂载点。
3. 在项目目录运行以下命令。

   ```sh
   docker compose up -d --build
   docker compose ps
   ```

4. 在浏览器访问 `http://NAS的IP:6680`。容器使用 UID/GID `10001`，需要共享目录的读取和目录遍历权限。设置 `NAS_GALLERY_BIND=127.0.0.1` 可限制为本机访问。

扫描范围由 Docker 项目配置决定。网页显示当前目录、素材数量和扫描状态。修改 `NAS_LIBRARY_PATH` 或 `NAS_LIBRARY_SUBDIR` 后重新部署项目，容器会按新范围建立索引。若希望将文件系统读取范围限制在某个子目录，直接把该目录作为 `NAS_LIBRARY_PATH`。

## 壁纸灵感与在线搜索

首页展示 Pinterest Trends 公开页面中可读取的趋势词，优先显示壁纸、配色、图案和节日相关词。后台默认每日缓存一次，在「管理设置 → Pinterest 趋势」可调整。若公开页面暂时无法获取，首页显示最新缓存、Pinterest 官网入口及独立标注的壁纸灵感。节日示意图为生成视觉参考。

「以图搜图」选择参考图后，可把 PNG、JPG 或 WebP 提交到 Google Lens。Pinterest Lens 提供官网登录和上传入口，可保存同一张参考图后在 Pinterest 上传。实现参考 [RSSHub 的 Pinterest 路由](https://github.com/DIYgod/RSSHub/blob/master/lib/routes/pinterest/user.ts) 的公开内容订阅思路，并读取 [Pinterest Trends 的公开预览](https://trends.pinterest.com/?trendsForPins=1)。GitHub Actions 每 6 小时尝试刷新备用公开数据，NAS 的后台任务在直连失败时读取最近的备用缓存。冰川蓝灵感来自 [Pinterest Predicts 的 Cool Blue](https://business.pinterest.com/pdf/pinterest-predicts/2026-trend-report/#page=7)。

## AI 工作区

支持文生图专业版、批量图生标题、AI 裂变、AI 风格化字母、POD 图案提取和黑白线条画。绘图和识图沿用原工作台的 GRS AI 调用路径及内置提示词。每个结果完成后立即存档，批量标题逐行更新 XLSX。任务页可预选及移除参考图、查看逐项进度，将一批的已存档结果打包为 ZIP。常规图片任务可上传最多 24 张参考图，总上传大小限 32 MB。单项处理失败会记录问题，继续执行可安全处理的后续图片。队列可取消未启动任务，也可在当前请求完成后停止后续项。

管理员可在「AI 工作区」或「管理设置 → AI 接口与存档」手动同步模型。后台每日定时检查 [GRS AI 公开模型目录](https://grsai.ai/models)，按绘图和识图分类，并根据模型调整可用分辨率。同步失败时继续使用最近可用的目录。

管理员在「管理设置 → AI 接口与存档」填写 API Key、接口节点和六项存档路径。默认的存档根目录是项目的 `data/ai-archives`，每项在各自的目录内按北京时间创建日期子目录。如果使用另一处可写的 NAS 共享目录，设置 `NAS_AI_ARCHIVE_PATH`，并在启动时叠加 `-f compose.ai-archives.yaml`。挂载路径必须允许容器 UID 10001 写入，管理员可在此挂载内填写相对或 NAS 绝对路径。

## 详情模板

1. 管理员打开「详情模板 → 目录与分类设置」，选择目录来源，填写共享目录内的相对路径、已挂载的 NAS 绝对路径，或用 `.` 表示共享根目录，再点击「保存路径并抓取」。模板在现有图库中时直接选「现有图库共享目录」。若模板位于另一个 NAS 共享目录，在 `.env` 填写 `NAS_DETAIL_TEMPLATE_PATH` 并重建容器，再选择「独立模板共享目录」。该来源默认指向项目下的 `detail-templates/`。
2. 每个一级子文件夹作为一套组合模板，展示下方各层子目录里的受支持图片。根目录散放的受支持图片组合为一套。打开模板可查看全套，并点开单张原尺寸预览。常见网页图片直接读取原件，TIFF 和可渲染的 PSD/PSB 按原像素尺寸展示，PDF 兼容的 AI 按第一画板渲染。用于组合的网页显示尺寸由布局控制。
3. 管理员可自行定义分类及选项，在单套模板内分配分类、录入多个标签。成员可按分类筛选、搜索模板名称或标签。更改文件内容后再次抓取相同目录，保留同名模板的分类和标签。

## 格式与搜索

| 文件 | 预览来源 |
| --- | --- |
| PSD、PSB | 优先使用嵌入的 Photoshop JPEG 缩略图，其次使用合成画面。超过 256 MiB 或 6400 万像素的 Photoshop 文件需要嵌入缩略图。部分图层效果取决于文件中的合成预览。 |
| AI | 使用 Illustrator 保存时的「创建 PDF 兼容文件」选项，取第一个画板。容器提供中英文字体作为缺失字体的回退。 |
| TIF、TIFF | 取第一页。 |
| JPG、JPEG、PNG、WebP、GIF、BMP、ICO | 取首帧或默认图像。 |

扫描自动跳过群晖的 `@eaDir` 和 `#recycle` 子目录，只处理上述扩展名，跳过 PDF 文档、Office 文档、压缩包和符号链接。缩略图为等比例、固定宽度 **100 像素**的 PNG，小图也会缩放到 100 像素。透明区域使用白底，普通栅格图读取上限为 6400 万像素。

### 以图搜图

图库仍保存 100 像素宽的 PNG 缩略图。整图检索使用预先索引的构图与颜色特征。框选区域查找原稿时，系统进一步比较长边最多 640 像素的局部纹理特征，通过几何验证提升裁切、旋转和缩放后同一素材的排名。平色图案和纹理少的素材继续使用全局匹配。「找原稿」最多返回 60 张，「找相似素材」最多返回 30 张。页面耗时包含参考图解码和匹配。找原稿支持上传后框选截图区域。找相似素材使用索引中的视觉特征，按色彩和结构排序。两个模式均可按子目录与文件格式筛选。

已有数据卷会在后台为原图补建局部特征，过程中可继续浏览旧缩略图、使用全局检索。参考图由本机服务临时处理。

### 分类、排序和样机

图库默认按最新入库时间排序，也可按最早入库或文件名查看，按起始和截止日期过滤。支持网格、瀑布流和列表，缩略图大小可调，每页可选 24、48、100 或 200 张。点击缩略图打开大图、下载或查看样机。以图搜图工作区在开始查询后显示匹配结果。已有索引首次补齐时，使用文件修改时间作为可追溯的入库时间；新素材记录首次被扫描到的时间。

管理员登录后打开「管理设置」。每个尺寸分类可手动录入多组宽高，命中任一组即可，按原图的像素宽高精确匹配，PSD/PSB 使用画布像素，AI 矢量画板无固定像素尺寸。图库与以图搜图都可按分类和格式筛选。

设置中可一次添加最多 8 套样机。每套使用同尺寸的底图和透明蒙版，支持 PNG 或 WebP，底图也支持 JPG。图案夹在两者之间，按比例居中填满画布。将镜头、边框或反光放在蒙版上，透明部分露出图案。旧模板保留原有预览，也可上传新的一对图层进行替换。

### 文件管理

- 在已配置的图库内浏览文件夹，可直接下载单个原件，或在当前页选择最多 40 个文件打包下载。
- 支持多选分块上传，网页单文件上限 2 GiB。中断后可在服务运行期间的一小时内重新选择同一文件续传。同名时保留现有文件，完整上传后自动更新索引。
- 可将选中的素材转换为 PNG、JPG、WebP 或 TIFF 并下载 ZIP，使用 8 位 sRGB，输出长边上限可选。设计文件导出合成预览或第一画板，TIF 等多页素材导出第一页。PSD/PSB 会优先采用分辨率满足目标的嵌入预览，随后尝试合成画面。支持透明通道的输出格式保留可用透明度。
- 可新建文件夹、重命名单个文件或批量移动。移动前列出同名冲突。ZIP 导出在后台运行，显示进度和失败项，支持只重试失败文件。转换 PSD、PSB、AI 时，ZIP 内的 `_export-sources.txt` 记录使用的画面来源。文件操作需要管理登录，作用范围为项目设置的图库目录。

相关项目 [Immich](https://github.com/immich-app/immich) · [Chinese-CLIP](https://github.com/OFA-Sys/Chinese-CLIP) · [SSCD](https://github.com/facebookresearch/sscd-copy-detection) · [File Browser](https://github.com/filebrowser/filebrowser)。

## 增量更新

容器启动时自动扫描，之后默认每 300 秒扫描一次。每次只为新增或修改的文件生成缩略图，成功扫描后清理已删除的文件。可在网页手动点「扫描更新」，失败文件可在索引状态下查看并重试。索引状态区显示构建版本，`/api/status` 同时提供图库和模型状态。

项目目录下的 `data/` 保存索引和语义模型缓存，`thumbnails/` 保存 100 像素宽的 PNG 缩略图。部署新项目时 Compose 会创建这两个目录。已经存在且含文件的目录应允许 UID `10001` 读写及遍历。迁移项目时可备份这两个目录。
