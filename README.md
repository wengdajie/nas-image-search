# NAS 图库

一个在 NAS 或局域网主机上运行的 Docker 图库。上传、拖入或粘贴参考图，即可在当前文件夹及其子目录内查找相似画面。浏览结果时可以复制素材相对共享根目录的路径。

## NAS 在线部署和更新

GitHub Actions 在推送到 `main` 后构建并发布 `linux/amd64` 和 `linux/arm64` 镜像。测试用的 [compose.nas.yaml](compose.nas.yaml) 可以单独复制到 NAS，使用 `ghcr.io/wengdajie/nas-image-search:latest`。

1. 修改 YAML 开头的 `/volume1/design` 为 NAS 上的实际图库目录，或在 Docker 项目的环境变量中设置 `NAS_LIBRARY_PATH`。如果只扫描该目录内的某个子目录，可以设置 `NAS_LIBRARY_SUBDIR`，例如 `品牌素材/新品`。默认端口为 `5566`，可通过 `NAS_GALLERY_PORT` 更改。
2. 镜像使用私有的 GitHub Container Registry。首次拉取前，在 NAS 上运行 `docker login ghcr.io -u wengdajie`，在密码提示处输入有 `read:packages` 权限的 GitHub classic PAT。也可以在 NAS 容器管理界面中添加该注册表的凭据。
3. 在 YAML 所在目录执行以下命令。首次启动和手动更新使用同一条命令。

   ```sh
   docker compose -f compose.nas.yaml up -d --pull always
   ```

访问 `http://NAS的IP:5566`。更新会沿用 `gallery_data` 命名卷。使用旧版 YAML 的项目需要换成新版 YAML，再拉取镜像。如果此前在网页里选择了子目录，将该值填入 Docker 项目的 `NAS_LIBRARY_SUBDIR`。使用带 `sha-` 前缀的构建标签可以固定测试版本。

## 从源码部署

1. 将项目目录放到有 Docker Compose 的主机上。例如在群晖上，可将共享目录设为 `/volume1/design`。
2. 复制 `.env.example` 为 `.env`，把 `NAS_LIBRARY_PATH` 设为 **Docker 主机** 上真实存在的共享目录绝对路径。Docker 运行在另一台 Linux 主机时，先将 SMB 或 NFS 共享挂到该主机，再填写挂载点。
3. 在项目目录运行以下命令。

   ```sh
   docker compose up -d --build
   docker compose ps
   ```

4. 在浏览器访问 `http://NAS的IP:5566`。容器使用 UID/GID `10001`，需要共享目录的读取和目录遍历权限。设置 `NAS_GALLERY_BIND=127.0.0.1` 可限制为本机访问。

扫描范围由 Docker 项目配置决定。网页显示当前目录、素材数量和扫描状态。修改 `NAS_LIBRARY_PATH` 或 `NAS_LIBRARY_SUBDIR` 后重新部署项目，容器会按新范围建立索引。若希望将文件系统读取范围限制在某个子目录，直接把该目录作为 `NAS_LIBRARY_PATH`。

## 格式与搜索

| 文件 | 预览来源 |
| --- | --- |
| PSD、PSB | 优先使用嵌入的 Photoshop JPEG 缩略图，其次使用合成画面。超过 256 MiB 或 6400 万像素的 Photoshop 文件需要嵌入缩略图。部分图层效果取决于文件中的合成预览。 |
| AI | 使用 Illustrator 保存时的「创建 PDF 兼容文件」选项，取第一个画板。容器提供中英文字体作为缺失字体的回退。 |
| TIF、TIFF | 取第一页。 |
| JPG、JPEG、PNG、WebP、GIF、BMP、ICO | 取首帧或默认图像。 |

扫描只处理上述扩展名，跳过 PDF 文档、Office 文档、压缩包和符号链接。缩略图为等比例、固定宽度 **100 像素**的 PNG，小图也会缩放到 100 像素。透明区域使用白底，普通栅格图读取上限为 6400 万像素。

搜索会比较整体和多个裁切区域的画面结构、横纵边缘、颜色布局和长宽比，同时考虑边框和镜像。搜索索引载入内存后，先按图像结构和颜色筛选，再比较颜色布局与长宽比，最多返回 60 张相似素材。页面上的耗时表示索引查询和排名的耗时。大幅旋转或极小范围的裁切可能降低匹配度。

旧数据卷会使用现有的 100 像素缩略图生成新版搜索特征。升级期间，图库仍能显示已缓存的缩略图，搜索结果会随索引完成逐步补齐。参考图由本机服务临时处理，结果页面显示其缩略图。

## 增量更新

容器启动时自动扫描，之后默认每 300 秒扫描一次。每次只为新增或修改的文件生成缩略图，成功扫描后清理已删除的文件。可在网页手动点「扫描更新」，失败文件可在索引状态下查看并重试。

原图库以只读方式挂载，索引和缩略图持久化在 Docker 的 `gallery_data` 命名卷中。若需要移动项目到另一台机器，可备份并迁移该卷，或者让目标主机重新建立索引。
