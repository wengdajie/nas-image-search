# 本地模型搜图 · 试点

图库继续运行在 NAS。工作站用 DINOv2 Small 提取图像特征，Faiss 查找候选。仅开启「找相似素材」且没有过滤条件时，图库向配置的工作站发送最长边 640 像素的参考图。找原稿、带筛选的搜索仍用原流程。结果保留已验证的整体与局部吻合，其余按双方排名合并，最多 30 条。服务忙、超时或断线时保留本地结果。

## 试验记录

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

工作站 RTX 3060 Ti、DirectML、FP32 双索引，本机 HTTP 原图回查 24/24 首位命中，中位 112 ms，P95 173 ms。该计时不含 NAS、局域网或图库原检索。80 万条合成向量测试仅验证大索引查询，不能推算真实图库准确率。上线前仍需用独立实拍、截图和无匹配样本验收。

## 工作站启动

在本分支根目录执行。下列为 Linux Shell 示例。工作站使用本地磁盘存索引。不要将模型容器与低内存 NAS 混部。

~~~sh
mkdir -p visual-data/{models,index,previews}
sudo chown 10001:10001 visual-data/models visual-data/index
export VISUAL_TOKEN="$(openssl rand -hex 32)"
export VISUAL_DETAIL=1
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

建库进程按批保存，重复执行复用特征。相同清单不生成新快照。清单变动会重新构建搜索索引。更新成功后重启 search 读取新快照。保留旧快照便于回退，定期检查本地磁盘空间。双索引要求两份清单签名一致，失败后先补齐并重跑。VISUAL_DETAIL=0 仅用整图索引。10 万条独立特征以上采用 IVF-PQ，默认查询四分之一分区，可通过 VISUAL_PROBES 调节。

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

模型文件按固定版本及 SHA-256 校验，只有 fetch 步骤需要访问模型站点。真实图库、预览图、权重和索引都不提交到 Git。
