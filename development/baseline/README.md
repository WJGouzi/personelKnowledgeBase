# 知序：个人本地知识库

一个可运行的基础版本：NAS 原始资料、PostgreSQL 状态与版本、本地 Qdrant 索引、
多平台模型 API、证据问答、NAS Markdown Wiki 和管理前端。没有安装本地大模型。

## 当前已部署

- 前端：<http://127.0.0.1:5173>
- 后端：<http://127.0.0.1:8765/health>
- PostgreSQL 17：`127.0.0.1:5432`，数据库 `knowledgebase`。
- 原始资料固定：`/Volumes/wangjun_dataHouse/knowledgeBase`。
- Python 环境、向量数据、加密主密钥及运行日志：
  `~/Library/Application Support/KnowledgeBase`。
- 数据库连接和本地 API 访问令牌存于权限 `0600` 的 `.env`，不进入版本控制。
- PostgreSQL 使用本机密码认证，应用账户没有超级用户权限。

## 使用顺序

1. “NAS 存储”管理固定连接和目录，不要求选择文件夹。首次启动补建缺少的目录，
   保留已有内容；历史 raw 文件只列清单，需确认后入库。
2. 可以通过页面上传文件，也可以直接放入 `raw/`。开启自动发现后，每 30 秒扫描，
   新增或已确认来源的修改连续两次内容一致才入库；断线或文件消失不自动下线。
3. 在“模型与平台”添加服务商的连接，API 地址需包含平台要求的版本路径。
   支持 OpenAI 兼容与 Anthropic 原生协议；原生 Gemini 等其他协议尚未适配。
4. 手动添加模型或获取平台模型列表，声明能力后测试实际调用。
5. 分别配置问答、Wiki、比较、Embedding、重排序任务。备用平台需显式授权。
6. 未配置 Embedding 时只做真实关键词检索；配置后，在任务中心重新处理已有入库任务。
7. 配置 Wiki 模型后，入库生成来源摘要并创建或关联主题，主题自动更新以草稿或建议保留。
   未配置时只生成明确标注的原文摘录，不伪造模型归纳。
   对配置模型前已入库的资料，可在任务中心重新处理，补建来源摘要及主题。
8. 问答重新检索有效原文，已审核且来源有效的 Wiki 辅助定位和归纳，不复用旧答案缓存。
9. 来源下线立即排除当前检索，不删除文件。历史模式只检索历史证据。

## NAS 目录

`raw/files` 保存上传原件，`raw/webpages` 保存网页快照；
`.knowledgebase` 继续保存受保护的版本快照。既有历史目录不移动、不删除。
新上传文件按来源和版本分目录，避免同名覆盖。

`wiki/index.md` 是总入口，`wiki/sources` 保存来源页，
`wiki/topics` 保存主题页，`wiki/reviews` 保存比较记录与更新建议。
主题引用带原始版本快照链接，不能用新版本冒充旧证据。

直接修改 NAS 的 Wiki 文件时，系统检测内容变化后保留原文件并写出审核建议；
暂不自动把 NAS 手工改动导回数据库。应用内修改则受修订号保护并同步到 NAS。
`wiki/concepts` 和 `site` 目前只建立目录，独立概念编译及站点构建尚未实现。
`schema/knowledgebase-rules.md` 是默认规则说明，暂不支持通过改文件动态配置编译器。

## 启动

当前服务已经启动。以后需要重新启动时：

```bash
brew services start postgresql@17
"/Users/wangjun/Library/Application Support/KnowledgeBase/venv/bin/python" scripts/run.py
```

启动器不替换占用端口的进程；Ctrl+C 只停止本次启动器创建的子进程。
Qdrant 为单进程嵌入式存储，不要同时启动多个后端，或使用多个 Uvicorn Worker。
前端通过本机 Vite 代理访问后端；访问令牌留在代理服务端，不写入浏览器代码。
当前是本机开发部署，不应通过公网或局域网暴露 Vite 或后端端口。

## 测试

最新后端及 PostgreSQL 回归：61 项通过。新增测试覆盖 NAS 自动发现、
历史确认、重复保护、文件变化、下线、Wiki 文件保护和主题多来源更新。
本次整改范围见 [NAS 与 LLM Wiki 整改说明](docs/NAS与LLMWiki整改说明.md)；
早期基础版验收记录见 [基础版交付与验收](docs/基础版交付与验收.md)。

```bash
KB_TEST_POSTGRES=1 "/Users/wangjun/Library/Application Support/KnowledgeBase/venv/bin/python" -m pytest -q -o cache_dir=/tmp/knowledgebase-pytest-cache
"/Users/wangjun/Library/Application Support/KnowledgeBase/venv/bin/python" scripts/verify_nas_api.py
"/Users/wangjun/Library/Application Support/KnowledgeBase/venv/bin/python" scripts/verify_ui.py
npm --prefix frontend run build
```

NAS API 验收只创建随机标识的自身测试资料，完成后按来源编号清理。
该脚本仅在无云端模型路由时运行，避免测试资料产生外部 API 费用。
PostgreSQL 测试使用随机独立 schema，并删除自身 schema，不清空业务数据库。
API 测试中的 Mock 不代表云端服务商已验收。当前没有配置真实模型密钥，
未验证云端向量化、模型归纳、问答效果和服务商计费。

## 已实现与限制

- 支持 TXT、Markdown、PDF 文本、DOCX、XLSX、CSV、PPTX、HTML 与公开网页正文。
- 扫描 PDF 缺少文本时明确失败，需要后续 OCR；图片、音视频暂不解析。
- Excel 公式保留并标注“未计算”，不伪造计算值；尚无结构化统计查询。
- 当前为单一工作空间，尚未实现多逻辑知识库与细粒度知识条目失效。
- 关键词使用中文分词与 BM25，向量使用 Qdrant，两路融合后保留来源多样性。
  关键词初期在当前有效片段集合上计算，规模扩大后需优化索引。
- 关联检测是文本启发式，不是事实冲突裁决。模型比较每份最多读取 12 个片段，
  是初步比较，不是完整文档审查；确认记录不会自动替代或下线资料。
- 当前知识治理以 Wiki 及来源证据为单位，尚未实现独立事实实体图谱。
- 回答检查引用编号及来源有效性，但不能保证每条生成事实都已被正确解释；
  高风险结论仍需人工核对原文。
- 模型 API 使用非流式调用；流式输出、多轮研究、费用预算、定时网页抓取与图谱视图后续增加。
- Embedding 已绑定后禁止直接切换；完整离线重建与切换工具尚未实现。
- 后台任务持久化并可重试；当前执行中的任务不强制中止，恢复可能再次产生 API 费用。
- 初始表结构使用 SQLAlchemy 建立；后续 schema 变更需要增加版本化迁移。

## 备份原则

原始资料和版本快照在 NAS；PostgreSQL 包含人工修订、审核和反馈，必须独立备份。
普通导出不包含密钥。恢复模型凭据需要加密主密钥，应单独保护并备份。
Qdrant 目录复制应先停止后端；不要复制正在写入的目录冒充一致性备份。
自动备份恢复工具尚未实现，当前 Wiki 可导出为带来源的 Markdown。
