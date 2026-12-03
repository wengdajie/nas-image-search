# NAS 图库

一个在 NAS 或局域网主机上运行的 Docker 图库。支持以图搜图、中文自然语言搜索、原件下载和批量文件管理。

## NAS 在线部署和更新

GitHub Actions 在推送到 `main` 后构建并发布 `linux/amd64` 和 `linux/arm64` 镜像。测试用的 [compose.nas.yaml](compose.nas.yaml) 可以单独复制到 NAS，使用 `ghcr.io/wengdajie/nas-image-search:latest`。

1. 修改 YAML 开头的 `/volume1/design` 为 NAS 上的实际图库目录，或在 Docker 项目的环境变量中设置 `NAS_LIBRARY_PATH`。如果只扫描该目录内的某个子目录，可以设置 `NAS_LIBRARY_SUBDIR`，例如 `品牌素材/新品`。默认映射为 `6666`，可通过 `NAS_GALLERY_PORT` 更改。浏览器入口默认使用 `6680`，可通过 `NAS_BROWSER_PORT` 更改。
2. 镜像可从 GitHub Container Registry 匿名拉取。在 YAML 所在目录先拉取镜像，成功后再更新容器。只想启动已缓存的镜像时，可单独执行第二条命令。

   ```sh
   docker compose -f compose.nas.yaml pull gallery &&
   docker compose -f compose.nas.yaml up -d --pull never
   ```

访问 `http://NAS的IP:6680`。常见浏览器会拦截 HTTP 的 `6666` 端口，`6666` 可用于命令行或群晖反向代理。旧项目如果设置了 `NAS_GALLERY_PORT=5566`，需要同步更新该变量。旧版 `gallery_data` 命名卷以只读方式挂载，首次启动会迁移现有索引和模型。使用旧版 YAML 的项目需要换成新版 YAML，再拉取镜像。如果此前在网页里选择了子目录，将该值填入 Docker 项目的 `NAS_LIBRARY_SUBDIR`。将 `NAS_GALLERY_IMAGE` 设置为包含 `sha-` 标签的完整镜像名可固定测试版本。

遇到 `unexpected EOF` 时，保留正在运行的容器和数据卷，然后重试拉取。如果连续在同一个层中断，检查 NAS 到 GHCR 的网络和容器存储空间。如果端口已占用，修改对应的 `NAS_GALLERY_PORT` 或 `NAS_BROWSER_PORT` 再重建容器。

默认挂载为只读，支持启用自然语言搜索。要使用文件管理，可在 Docker 项目环境变量或 YAML 同目录的 `.env` 中设置：

```dotenv
NAS_FILE_MANAGER_PASSWORD='请换成你自己的至少12字符的随机密码'
NAS_LIBRARY_READ_ONLY=false
```

设置密码后可浏览、下载和转换文件。将 `NAS_LIBRARY_READ_ONLY` 保持为 `true` 时仍可使用这些操作。切换为 `false` 后，需给容器 UID/GID `10001` 授予图库目录写入和遍历权限，才能上传、移动、重命名或创建文件夹。

如果旧版在迁移时持续重启并报 `unable to open database file`，先拉取新版镜像，再重建原项目。新版会在 `data/` 内重放旧索引已提交的 SQLite 日志，迁移完成后才启用新索引。

### 群晖提示读取权限不足

容器以 UID/GID 10001 运行。如果扫描提示 `Permission denied: '/library'`，在 DSM 创建图库专用本地组，通过 File Station 的「属性 → 权限」授予该组对实际图库目录及其子项的读取和遍历权限。用 NAS 终端执行 `getent group 组名` 查询 GID，将输出中第三列的数字填入项目环境变量 `NAS_LIBRARY_GID`，重建容器。服务会把该 GID 加为补充组，图库可保持只读挂载。

## 从源码部署

1. 将项目目录放到有 Docker Compose 的主机上。例如在群晖上，可将共享目录设为 `/volume1/design`。
2. 复制 `.env.example` 为 `.env`，把 `NAS_LIBRARY_PATH` 设为 **Docker 主机** 上真实存在的共享目录绝对路径。Docker 运行在另一台 Linux 主机时，先将 SMB 或 NFS 共享挂到该主机，再填写挂载点。
3. 在项目目录运行以下命令。

   ```sh
   docker compose up -d --build
   docker compose ps
   ```

4. 在浏览器访问 `http://NAS的IP:6680`。容器使用 UID/GID `10001`，需要共享目录的读取和目录遍历权限。设置 `NAS_GALLERY_BIND=127.0.0.1` 可限制为本机访问。

扫描范围由 Docker 项目配置决定。网页显示当前目录、素材数量和扫描状态。修改 `NAS_LIBRARY_PATH` 或 `NAS_LIBRARY_SUBDIR` 后重新部署项目，容器会按新范围建立索引。若希望将文件系统读取范围限制在某个子目录，直接把该目录作为 `NAS_LIBRARY_PATH`。

## 格式与搜索

| 文件 | 预览来源 |
| --- | --- |
| PSD、PSB | 优先使用嵌入的 Photoshop JPEG 缩略图，其次使用合成画面。超过 256 MiB 或 6400 万像素的 Photoshop 文件需要嵌入缩略图。部分图层效果取决于文件中的合成预览。 |
| AI | 使用 Illustrator 保存时的「创建 PDF 兼容文件」选项，取第一个画板。容器提供中英文字体作为缺失字体的回退。 |
| TIF、TIFF | 取第一页。 |
| JPG、JPEG、PNG、WebP、GIF、BMP、ICO | 取首帧或默认图像。 |

扫描只处理上述扩展名，跳过 PDF 文档、Office 文档、压缩包和符号链接。缩略图为等比例、固定宽度 **100 像素**的 PNG，小图也会缩放到 100 像素。透明区域使用白底，普通栅格图读取上限为 6400 万像素。

### 以图搜图

图库仍保存 100 像素宽的 PNG 缩略图。检索使用整体、裁切区域的结构和颜色筛出候选，然后比较长边最多 640 像素的局部纹理特征，通过几何验证提升裁切、旋转和缩放后同一素材的排名。平色图案和纹理少的素材继续使用全局匹配。结果最多返回 60 张，页面耗时包含参考图解码和匹配。找原稿支持上传后框选截图区域。找相似素材使用本地图像语义向量，结合颜色和构图排序。两个模式均可按子目录与文件格式筛选。

已有数据卷会在后台为原图补建局部特征，过程中可继续浏览旧缩略图、使用全局检索。参考图由本机服务临时处理。

### 自然语言搜索

更新到新版 Compose 后，`NAS_SEMANTIC_SEARCH=1` 默认启用。首次下载约 191 MB 的量化 Chinese-CLIP 模型，校验后缓存到 `gallery_data`。图库和查询均由 NAS 在 CPU 上本地处理。可搜索「白色背景上的蓝色包装」「木纹桌面上的咖啡杯」等画面描述。自然语言同时参考文件名和目录名。项目名和画面描述之间可用空格分开，例如「春季上新 蓝白包装盒」。语义索引在后台合并更新，首次建立时长取决于图库大小和 NAS CPU。

如 NAS 下载模型受限，可用同一固定模型版本的下载镜像设置 `NAS_CLIP_BASE_URL`，其路径需包含 `vocab.txt` 和 `onnx/model_quantized.onnx`。也可将这两个文件预置到数据卷的 `models/f26904860903e70e050b8f48255e5f48401816e9/` 下。原始模型文件在 [Hugging Face 固定版本](https://huggingface.co/Xenova/chinese-clip-vit-base-patch16/tree/f26904860903e70e050b8f48255e5f48401816e9) 下载。设置 `NAS_SEMANTIC_SEARCH=0` 后仍可使用「找原稿」。

### 分类、排序和样机

图库默认按最新入库时间排序，也可按最早入库或文件名查看。已有索引首次补齐时，使用文件修改时间作为可追溯的入库时间；新素材记录首次被扫描到的时间。

「设置」可用文件管理密码登录。尺寸分类按原图的像素宽高精确匹配，PSD/PSB 使用画布像素，AI 矢量画板无固定像素尺寸。图库、以图搜图和中文搜索都可按分类和格式筛选。

设置中可一次添加最多 8 张 PNG、JPG 或 WebP 模板，之后可逐个调整图案位置、大小、圆角和叠放方式。素材卡片上的「样机预览」支持同时勾选多个模板。带透明印刷窗口的 PNG 可放在图案上层，用于保留镜头等遮挡细节。

### 文件管理

- 在已配置的图库内浏览文件夹，可直接下载单个原件，或在当前页选择最多 40 个文件打包下载。
- 支持多选分块上传，网页单文件上限 2 GiB。中断后可在服务运行期间的一小时内重新选择同一文件续传。同名时保留现有文件，完整上传后自动更新索引。
- 可将选中的素材转换为 PNG、JPG、WebP 或 TIFF 并下载 ZIP，使用 8 位 sRGB，输出长边上限可选。设计文件导出合成预览或第一画板，TIF 等多页素材导出第一页。PSD/PSB 会优先采用分辨率满足目标的嵌入预览，随后尝试合成画面。支持透明通道的输出格式保留可用透明度。
- 可新建文件夹、重命名单个文件或批量移动。移动前列出同名冲突。ZIP 导出在后台运行，显示进度和失败项，支持只重试失败文件。转换 PSD、PSB、AI 时，ZIP 内的 `_export-sources.txt` 记录使用的画面来源。文件操作需要管理登录，作用范围为项目设置的图库目录。

相关项目 [Immich](https://github.com/immich-app/immich) · [Chinese-CLIP](https://github.com/OFA-Sys/Chinese-CLIP) · [SSCD](https://github.com/facebookresearch/sscd-copy-detection) · [File Browser](https://github.com/filebrowser/filebrowser)。

## 增量更新

容器启动时自动扫描，之后默认每 300 秒扫描一次。每次只为新增或修改的文件生成缩略图，成功扫描后清理已删除的文件。可在网页手动点「扫描更新」，失败文件可在索引状态下查看并重试。索引状态区显示构建版本，`/api/status` 同时提供图库和模型状态。

项目目录下的 `data/` 保存索引和语义模型缓存，`thumbnails/` 保存 100 像素宽的 PNG 缩略图。部署新项目时 Compose 会创建这两个目录。已经存在且含文件的目录应允许 UID `10001` 读写及遍历。迁移项目时可备份这两个目录。
