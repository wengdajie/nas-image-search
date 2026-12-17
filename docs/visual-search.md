# 本地模型搜图 · 试点

图库继续运行在 NAS。工作站用 DINOv2 Small 提取图像特征，Faiss 查找候选。仅开启「找相似素材」且没有过滤条件时，图库向配置的工作站发送最长边 640 像素的参考图。找原稿、带筛选的搜索仍用原流程。结果保留已验证的整体与局部吻合，其余按双方排名合并，最多 30 条。服务忙、超时或断线时保留本地结果。

## 第四阶段 · 固定背景商品图

同一批 10 万张候选，同一台工作站。用之前开发集的 8 张商品图标注机壳四角，按画面外圈识别拍摄背景，校正透视后比对印花。未匹配的图片继续自动识别边框。保留整图、镜像和离线回退。服务就绪前预热推理和检索。

| 工作站本机 HTTP | 第三阶段 | 第四阶段 |
| --- | ---: | ---: |
| 98 张商品图 · 首位 | 37 | 57 |
| 前五 | 64（65.3%） | 85（86.7%） |
| 前三十 | 64 | 86 |
| 额外 37 张 · 前五 | 28 | 32 |
| 原图自查 · 首位 | 24/24 | 24/24 |

98 张回归集两次实测 P95 为 245 和 277 毫秒，第三阶段同轮为 281 毫秒。计时不含 NAS 和局域网。额外 37 张按设计稿去掉与前面样本重复的画面。上述成绩覆盖重复拍摄背景，用于验证已标定场景。陌生背景、完整 NAS 图库和跨设备联合排序仍需分别验证。

**标定可选**　开启 `VISUAL_PRODUCT=1`，在工作站用同一构图的一张样图，按左上、左下、右下、右上顺序输入手机壳四角的像素坐标。选择遮挡最少的一只。下例用 100 × 100 样图，实际使用时按自己的图片调整。

```bash
python -m visual_engine.layouts ./visual-data/index desk ./example.png 42 10 40 90 80 90 78 10
```

使用容器时把样图放入索引目录，用构建索引的同一用户执行以下命令，然后重启搜图服务。

```bash
docker compose -f compose.visual.yaml run --rm --entrypoint python builder -m visual_engine.layouts /index desk /index/example.png 42 10 40 90 80 90 78 10
docker compose -f compose.visual.yaml restart search
```

同名重新标定可覆盖。索引目录中的 `case-layouts.json` 保存边缘采样、宽高比和坐标，保留在本地。移走该文件并重启即可恢复全自动识别，无需重建向量索引。

## 第三阶段 · 10 万张真实图库

在同一份 100,000 张手机壳图库快照上对比第二阶段与第三阶段。整图特征去重后 86,365 条，局部特征 84,549 条，两者都走精确向量检索。两个已发布快照合计约 489 MiB，不含模型、缩略图和构建缓存。

验收使用 100 张独立编号的第二、第三张商品图。检查了文件 ID 和预处理后的像素摘要，查询图都未出现在候选中。另有 2 张设计稿和之前的样本画面相同，以下结果已剔除这两组。

| 工作站本机 HTTP，98 组 | 第二阶段 | 第三阶段 |
| --- | ---: | ---: |
| 首位命中 | 27 | 37 |
| 前五命中 | 55（56.1%） | 64（65.3%） |
| 前三十命中 | 63 | 64 |
| 中位耗时 | 226 ms | 225 ms |
| P95 耗时 | 278 ms | 280 ms |

测试用 RTX 3060 Ti、DirectML、FP32 和已有 100 像素宽缩略图。命中按同编号或相同画面的设计稿计。计时包含工作站回环 HTTP、模型和向量检索，不含 NAS 或局域网。候选排序有所改善，端到端速度仍需实机验证。34 组未找回，保留试点开关。与第二阶段的小库试验样本不同，不能直接比较百分比。

另用全部 100 组做图库联合排序诊断，包含上述 2 组重复画面。基于去重后的图库整图特征和模型结果合并，首位命中 35/100，前五 64/100，前三十 65/100。其中第二张商品图前五命中 24/50，第三张 40/50。此项未运行 NAS 几何复核。它与上表的工作站 HTTP 测试样本数、排序方式均不同。

- **遮挡处理** 同时比对整幅印花、上半部和下半部。局部匹配有额外分数惩罚，降低小块花纹雷同造成的误判。多视角复用候选纹理。
- **建库** 支持提前解码、批量读取缓存和分段保存。用已有特征重建同一份 20,300 张快照，单次实测从 4.69 秒到 3.47 秒。六个索引数据文件的 SHA-256 全部相同。首次模型推理和文件传输不计入这个数值。
- **复测** 给下方本机回环测试追加 `--exclude-pairs 旧样本清单路径`，从当前测试中排除已用查询图以及相同设计稿的副本。两份清单的目标都需在本次索引中。

## 第二阶段 · 商品主图找设计稿

开启 `VISUAL_PRODUCT=1` 后，工作站尝试识别画面中一到两台手机的边框，校正角度，避开上方镜头区。它把印花的局部颜色和纹理与 DINOv2 特征一起比较。灰色底壳会增加一张白底参考。普通图继续走原有检索。这个开关只影响「找相似素材」，不会把模型推测标记为原稿。

在 20,300 张图库缩略图中检索。300 张查询图均为独立商品图，未将其 ID 加入候选。按同编号设计稿是否进入前 5 计分，内容完全相同的副本合并。以下为图库整图排序与模型联合检索，未模拟 NAS 几何复核。

| 样本 | 之前 | 现在 |
| --- | ---: | ---: |
| 调试用商品图 200 张 | 11 / 200 | 169 / 200 |
| 留出商品首图 50 张 | 1 / 50 | 43 / 50 |
| 留出商品第二张图 50 张 | 1 / 50 | 34 / 50 |
| **独立验收合计** | **2 / 100** | **77 / 100** |

验收编号和调试编号互不重合。标签来自本地文件编号，测试图是已有的 100 像素宽缩略图。相同陈列背景可以出现在两组中。结果不能外推至全量图库、陌生实拍或没有原稿的查询。第二张商品图仍是主要薄弱项。

- 工作站 DirectML 本机 HTTP 验收 100 次，中位 210 ms，P95 255 ms。另抽 24 张原图回查，首位 24/24。计时不含 NAS 往返和图库原有搜索。
- 在本轮 20,300 张候选中另抽 100 张，生成 500 次压缩、裁剪、镜像和背景变换查询。整图基线首位 210/500，前五 267/500。混合排序首位 358/500，前五 425/500。抽样池已变，与第一阶段分开计数。
- 独立 10 万条模拟纹理的 IVF-PQ 测试中，随机抽取 100 条自查，首位 100/100。此测试只覆盖大索引读写和查询。
- 纹理索引使用每张独立设计 864 字节的原始特征块，另有 SQLite 缓存和搜索索引。首次启用要读取缩略图，已有 DINOv2 特征可以复用。更新时保留旧快照。关闭时去掉开关并重建搜索容器即可，图库与向量缓存均保留。

## 第一阶段 · 图片变换

使用 10,000 张已授权图库缩略图，整图特征去重后为 8,680 张。开发集和评估集分开，评估集抽取 100 张，每张生成 5 种变化。下表比较图库整图匹配与混合排序，未运行图库后续几何复核。每列为正确原图进入前 5 的比例。

| 变化 | 原整图匹配 | 混合单索引 | 混合双索引 |
| --- | ---: | ---: | ---: |
| JPEG 重压缩 | 100% | 100% | 100% |
| 中心裁剪 | 60% | 75% | 77% |
| 镜像裁剪 | 56% | 73% | 77% |
| 旋转并加纯色背景 | 8% | 86% | 89% |
| 偏心裁剪 | 79% | 83% | 82% |
| 综合前 5 | 60.6% | 83.4% | 85.0% |
| 综合首位 | 47.0% | 61.0% | 63.6% |

工作站 RTX 3060 Ti、DirectML、FP32 双索引，本机 HTTP 原图回查 24/24 首位命中，中位 112 ms，P95 173 ms。该计时不含 NAS、局域网或图库原检索。80 万条合成向量测试仅验证大索引查询，不能推算真实图库准确率。全量启用前还需独立实拍、截图和无匹配样本验收。

## 工作站启动

在本分支根目录执行。下列为 Linux Shell 示例。工作站使用本地磁盘存索引。不要将模型容器与低内存 NAS 混部。

~~~sh
mkdir -p visual-data/{models,index,previews}
sudo chown 10001:10001 visual-data/models visual-data/index
export VISUAL_TOKEN="$(openssl rand -hex 32)"
export VISUAL_DETAIL=1
export VISUAL_PRODUCT=1
docker compose -f compose.visual.yaml build search
docker compose -f compose.visual.yaml run --rm builder fetch
~~~

将同一密钥保存在受保护的部署环境中。CPU 默认 FP32，改用 INT8 需设置 VISUAL_PRECISION=int8，重新下载模型并建库。NVIDIA 工作站可在每条命令的 -f compose.visual.yaml 后追加 -f compose.visual.cuda.yaml，需支持 GPU 的 Docker 环境。CI 验证 CPU 容器和 CUDA 配置解析，未实测 CUDA 容器推理。

## 缩略图与增量更新

- 小样本测试时将当前图库的缩略图快照放入 visual-data/previews。文件名必须是图库生成的 64 位十六进制 ID 加 .png。禁止用原图目录代替。ID 变更才会重新提取特征。
- 全量更新建议先在 NAS 的项目目录导出清单。命令从正在运行的图库容器只读读取当前有效 ID，不导出文件名。使用 Bash 或其他支持标准输入重定向的 Shell。

  ~~~sh
  docker compose -f compose.nas.yaml exec -T gallery python - < visual_engine/manifest.py > selected.txt
  ~~~

  将清单以 UTF-8 存到工作站 visual-data/index/selected.txt，确保 UID 10001 可读。设置 VISUAL_MANIFEST=/index/selected.txt，VISUAL_PREVIEWS 指向工作站上只读挂载的对应缩略图目录。每次增量更新前重新导出清单。清单缺尾、校验失败、缺失新缩略图时停止该索引发布。建库期间保持清单与输入稳定。

~~~sh
docker compose -f compose.visual.yaml run --rm builder build
docker compose -f compose.visual.yaml up -d --force-recreate search
curl -fsS http://127.0.0.1:8671/healthz
~~~

分批同步期间可先执行 `docker compose -f compose.visual.yaml run --rm builder build --cache-only`，只缓存已完整传入的预览图，不切换服务快照。若配置了清单，应同步提供当前批次完整且校验通过的清单。全部就绪后再用完整清单执行普通 build，确认成功后重启 search。单次只启动一个 builder。

`VISUAL_DECODE_THREADS` 控制解码线程（1–8），`VISUAL_BATCH` 控制推理批量（1–64）。CPU 默认 2 线程、每批 8 张，CUDA 覆盖文件默认 4 线程、每批 32 张。小内存设备先保持默认。建库进程按批保存，重复执行复用特征。相同清单不生成新快照。清单变动会重新构建搜索索引。更新成功后重启 search 读取新快照。保留旧快照便于回退，定期检查本地磁盘空间。双索引要求两份清单签名一致，失败后先补齐并重跑。VISUAL_DETAIL=0 仅用整图索引。10 万条独立特征以上采用 IVF-PQ，默认查询四分之一分区，可通过 VISUAL_PROBES 调节。

## 接入与回退

默认只监听工作站回环地址。完成全量覆盖与实拍验收后，使用受信任的内网 HTTPS 反向代理，仅允许 NAS 访问。切勿把模型端口公开到互联网。图库需要本分支构建的镜像。使用现有 NAS 的项目目录、环境和挂载，设置 NAS_GALLERY_IMAGE 为该镜像标签、VISUAL_ENDPOINT 为工作站服务根地址、VISUAL_TOKEN 为同一密钥。

~~~sh
docker compose -f compose.nas.yaml -f compose.visual-client.yaml up -d gallery
~~~

回退时还原 NAS_GALLERY_IMAGE，去掉客户端覆盖文件并重建 gallery。无需删除任何图库数据。未配置客户端时不会向工作站发送参考图。

## 复测

在仓库根目录使用工作站 Python 环境。安装 visual_engine/requirements.txt 和 onnxruntime。Windows 使用 DirectML 时将 onnxruntime 换成 onnxruntime-directml，并在前两条命令追加 --device dml。测试目录包含 model.onnx、thumbs/ 和 index/。

~~~sh
python -m visual_engine benchmark --model-dir "$PILOT" --source "$PILOT/thumbs" --index "$PILOT/index" --detail --seed 222 --samples 100
PYTHONPATH=. python tests/visual_loopback.py "$PILOT" --detail
PYTHONPATH=. python tests/visual_scale.py --count 800000
~~~

复测商品图时，在私有目录中保存 `links.json`，内容为查询图 ID 到设计稿 ID 的 JSON 映射。查询图片放在清单旁的 `queries/<查询图 ID>.png`。查询图不能出现在候选索引中，目标设计稿必须在索引中。评测会输出汇总命中数，不打印文件名。

~~~sh
python -m visual_engine benchmark --model-dir "$PILOT" --source "$PILOT/thumbs" --index "$PILOT/index" --product --detail --pairs "$PILOT/links.json"
PYTHONPATH=. python tests/visual_loopback.py "$PILOT" --detail --product --pairs "$PILOT/links.json"
~~~

模型文件按固定版本及 SHA-256 校验，只有 fetch 步骤需要访问模型站点。真实图库、预览图、权重和索引都不提交到 Git。
