# 用户故事与验收场景

> 文档版本：1.4 ｜ 更新日期：2026-11-30 ｜ 依据 Issue #54 整理，业务流程完善以当前 `main` 实际代码核对
>
> 本文从**产品/用户视角**描述用户故事、主流程、异常流程与验收标准。
> 技术架构、模块职责、依赖关系与数据流见 `docs/architecture.md`；
> 错题统计与推荐的精确口径见 `docs/mistake-business-rules.md`。
> 两文内容互相引用、不重复堆砌。
> 第一轮完善将原「故事一：多源知识采集」拆为 A/B（文件 / URL）、原「故事三：检索与智能问答」拆为 A/B（检索 / Agent）；第二轮完善将原「故事二：资料组织与管理」拆为 A/B/C（文档生命周期 / 文件夹 / 标签）；第三轮完善将原「故事四：多用户与知识共享」拆为 A/B/C（公共广场 / 作者主页 / 收藏管理）；第四轮完善将原「故事五：错题管理与复习」拆为 A/B/C/D/E（错题记录管理 / 复习状态与复习记录 / 知识点整理与薄弱点分析 / 个性化复习建议 / 学习数据统计）；其余故事编号不变。

用户为本地演示场景下的模拟身份（张三 / 李四），通过左下角下拉框切换；
`user_id` 仅用于数据隔离，不是真实身份认证（详见 architecture.md 第 12 节「用户上下文与数据隔离」及第 16 节「当前系统的实现限制」）。

### 采集与检索的模块边界（以当前 `main` 代码为准）

- **Embedding 底层能力**由 `shared/embedding.py` 的 `get_embedding` 唯一实现（DashScope 兼容 API、1024 维）；`ingest/service/embedding_service.py` 只做逐块编排与维度校验，检索侧查询向量化直接复用同一函数。
- **文件与 URL 的采集流程**由 `modules/ingest` 业务组织：`ingest/controller/router.py` 仅适配请求、注入当前用户与 DB，`ingest/service/ingest_service.py` 承载解析 → 切分 → Embedding → 转正式 → 单事务入库及失败补偿。
- **普通检索**由 `modules/retrieve` 组织：`retrieve/controller/router.py` 注入当前用户，`retrieve/service/search.py` 编排关键词 + 语义混合检索，`retrieve/repository/chunk_repo.py` 负责关键词 SQL。
- **Agent** 只组织多轮检索与问答（`modules/agent/service/agent_service.py`），**不直接操作数据库**；检索经 API 层注入的 `retrieve_adapter` 闭包完成，闭包持有 DB Session 并调用 `retrieve.search`。
- **所有检索轮次**（原始问题 / 改写问题 / 二次检索）都经同一适配器注入当前 `user_id`，统一遵循 `shared/document_visibility.py` 的当前用户可见性规则；服务层 `require_user_id` fail-closed，缺失或非法用户上下文时拒绝，不退化为全局检索。

---

## 故事一 A：多格式文件收录

**用户故事**：作为学习者，我希望把 PDF、Word、Markdown 或代码文件从本地上传到知识库，系统自动解析、切分并建立向量索引，以便后续检索和问答。

**涉及的代码落点**：Router `ingest/controller/router.py::upload_document`（`POST /api/v1/documents/upload`）；Service `ingest/service/ingest_service.py::ingest_upload_file`（编排、`_parse_uploaded_file`、`_split_or_fail`、`_embed_or_fail`、失败补偿）；切分 `ingest/service/splitter.py::split_markdown`；Embedding 编排 `ingest/service/embedding_service.py::generate_chunk_embeddings` → Shared `shared/embedding.py::get_embedding`；持久化 `ingest/repository/document_repo.py::save_document`；当前用户 `shared/user_context.py::get_current_user`。

**主流程**
1. 用户在上传入口选择本地文件，可带 `is_public` 查询参数决定是否公开。Router 读取文件字节，注入当前用户 `user_id` 与 DB Session，转交 `ingest_upload_file`。
2. 收敛文件名（`_safe_upload_name` 剔除目录成分、拒绝空/`.`/`..`/空字节）并做路径越界校验（`_inside_directory` 用 realpath + commonpath），先写入独立临时目录 `.ingest_tmp`（`TEMP_DIR`，与正式 `uploads/` 分离；此时不创建 Document 记录）。
3. 按扩展名解析（`_parse_uploaded_file`）：`.pdf` 用 pypdf 逐页抽文本；`.docx` 用 python-docx 抽段落；Markdown/文本/代码类（`.md/.txt/.py/.java/.cpp/.c/.js/.ts/.html/.css/.json/.sql/.go/.rs`）按 UTF-8 读取。返回 `(文本, source_type, is_text_class)`。
4. 空内容判定：仅对文本类（`is_text_class=True`）生效，内容为空则终止；占位文本不走此分支。
5. 切分：`split_markdown` 按空行分段并合并至约 500 字一块。
6. 逐块 Embedding：经 `generate_chunk_embeddings` 调用 `shared.embedding.get_embedding`（1024 维）；全部成功后才继续，底层供应商调用只在 shared 一处。
7. 临时文件转为正式文件（`shutil.move` 到 `uploads/`），随后 `save_document` 在**同一事务**写入 Document 与全部 Chunk，Document 记录 `owner_id=当前用户`、`source_type=file`、`source_url=/uploads/...`、`is_public`。
8. 返回文档 ID、标题（原始文件名）与分块数。

**异常流程**
- 文件名空/非法或目标路径越界：400 拒绝，不落盘。
- 文本类文件解析为空或切分结果为空：终止收录（400），不留半成品。
- 任一分块 Embedding 失败：整次收录失败，无部分入库数据。
- 正式文件转存失败或数据库提交失败：回滚并在 `finally` 中补偿——按 `committed` / `moved` 状态删除正式文件或临时文件；清理失败只记录路径、阶段与原因，不静默跳过，也不覆盖原始异常。成功路径不做清理。

**验收标准**
- 收录完成后可通过正文接口读到内容，检索可命中新分块。
- 失败场景下数据库不留下部分入库数据；补偿清理成功时文件系统不残留半成品，但清理本身失败时只记录路径、阶段与原因，不保证文件一定被删除（当前没有持久化重试机制）。
- **图片、视频与未知文件的占位文本会进入 Embedding 并被持久化**（见下述"占位文本行为说明"），与旧版文档"明确不参与语义检索"的表述不同，本版按实际代码如实描述。

**占位文本行为说明（以当前代码为准，非设计意图）**
- `_parse_uploaded_file` 对图片（`.png/.jpg/.jpeg/.gif/.webp`）返回 `【图片文件】{文件名}`、`source_type=image`；对视频（`.mp4/.webm/.ogg`）返回 `【视频文件】{文件名}`、`source_type=video`；其他未知扩展返回 `【未知文件】{文件名}`、`source_type=file`；三者均标记 `is_text_class=False`，不因缺少 OCR/ASR 而失败。
- 这些占位串**非空**，因此跳过空内容判定后照常进入 `split_markdown` → `generate_chunk_embeddings` → `get_embedding`，生成向量并随 Document/Chunk 一并入库。
- 当前检索实现（`retrieve/service/search.py`、`retrieve/repository/chunk_repo.py`）**没有**按 `source_type` 排除图片/视频/未知文件：关键词检索会对占位串做 LIKE 匹配，语义检索会对其向量算相似度，因此理论上可被检索命中；命中内容是占位串本身，不含真实图像/视频信息。
- 这是代码的实际行为；代码注释中的"仅占位"描述不等于"不参与 Embedding / 不参与检索"。本次仅如实记录，不改动收录规则或检索过滤规则。

---

## 故事一 B：网页 URL 收录

**用户故事**：作为学习者，我希望提交一个网页链接，系统抓取正文、解析、切分并建立向量索引，以便把网页资料纳入同一知识库检索与问答。

**涉及的代码落点**：Router `ingest/controller/router.py::ingest_url`（`POST /api/v1/documents/url`，请求体 `URLCreate{url, is_public}`）；Service `ingest/service/ingest_service.py::ingest_web_url`（`_validate_http_url`、httpx 抓取、BeautifulSoup 提取）；其余切分 / Embedding / 持久化 / 用户上下文与故事一 A 相同。

**主流程**
1. 用户提交 URL 与可选的 `is_public`。Router 注入当前用户与 DB Session，转交 `ingest_web_url`。
2. 基础校验（`_validate_http_url`）：URL 非空，且必须带 scheme 与 hostname，scheme 仅允许 http/https。
3. 用 `httpx.AsyncClient` 抓取（超时 10 秒，`raise_for_status`），用 BeautifulSoup 提取正文文本（按行分隔、去首尾空白）。
4. 网页内容为空则终止；否则 `split_markdown` 切分。
5. 逐块 Embedding（复用 `shared.embedding.get_embedding`，任一失败整体失败）。
6. 单事务 `save_document` 入库，Document 的 `title=用户提交的原始 URL`、`source_type=url`、`source_url=用户提交的原始 URL`（不取重定向后的地址）、`owner_id=当前用户`、`is_public`。
7. 返回文档 ID、标题与分块数。

**异常流程**
- URL 为空、非 http/https 或缺少主机名：400 拒绝，不发起网络请求。
- 抓取失败（超时、非 2xx、网络异常）：400 返回明确原因。
- 网页正文为空或切分结果为空：400 终止，不创建文档。
- 任一分块 Embedding 失败：整次收录失败，无部分入库数据。
- 数据库提交失败：回滚并返回失败原因；URL 收录不写本地文件，无文件补偿环节。

**验收标准**
- 收录完成后可通过正文接口读到网页正文，检索可命中新分块。
- `source_url` 与用户提交值逐字一致，保留原始 URL。
- 失败场景下无半成品 Document/Chunk 入库。

---

### 资料管理的模块边界（以当前 `main` 代码为准）

- 三个领域的 HTTP 入口**全部集中在** `modules/manage/controller/router.py`（Issue #54 拆分后）：Router 只做请求适配、注入当前用户与 DB、错误映射；业务规则分落在 `manage/service/document_service.py`（文档生命周期与列表）、`folder_service.py`（文件夹、公开资料、收藏）、`tag_service.py`（标签）。
- 本域**没有独立 Repository 模块**，Service 直接用 SQLAlchemy `Session` 查询/提交；这与检索域的 `retrieve/repository/chunk_repo.py`、收录域的 `ingest/repository/document_repo.py` 不同。
- 可见性口径来自 `shared/document_visibility.py`：`is_document_visible_to_user`（对象级）、`visible_document_condition`（SQL 条件）、`require_user_id`（fail-closed 守卫）。`document_service` 以 re-export 保留同名符号，`folder_service`、正文读取与标签查询都复用同一规则。
- 当前用户由 `shared/user_context.py::get_current_user` 注入：缺失 422 / 格式错 400 / 用户不存在 404；服务层 fail-closed 守卫防止绕过 HTTP 层退化成全局查询。

---

## 故事二 A：文档生命周期管理

**用户故事**：作为知识库主人，我希望查看自己的文档、修改标题与公开状态，并能软删除、恢复或彻底删除文档，以便长期维护资料且不留无法追踪的孤儿文件。

**前端可达性说明（以当前 `main` 前端为准）**：上述能力中，当前前端「资料库」页实际提供操作入口的文档操作只有**查看文档、切换公开状态、软删除、移动文档**，以及标签关联、移出文件夹、标签与文件夹管理。**恢复、彻底删除、元数据修改（含重命名）、条件筛选目前只有后端接口，前端尚未开放**——`restoreDoc` / `permanentDeleteDoc` 已在 `api.ts` 封装但无组件调用；元数据修改（`PUT /documents/{doc_id}/meta`）与条件筛选（`GET /documents/filter`）连前端封装都没有；按标签筛选虽已有 `getDocumentsByTag` 封装，但无组件调用。本节仍按后端能力描述完整业务规则与验收条件，**不代表用户可在当前界面完成全部操作**。

**角色 / 目标 / 入口**：角色为文档所有者（张三 / 李四等模拟身份）；目标是整理与清理自己的文档。入口：`GET /documents/filter`、`GET /documents/all`、`GET /documents/uncategorized`、`GET /documents/{doc_id}/content`、`PUT /documents/{doc_id}/meta`、`POST /documents/{doc_id}/toggle-visibility`、`DELETE /documents/{doc_id}`、`POST /documents/{doc_id}/restore`、`DELETE /documents/{doc_id}/permanent`。

**前置条件**：按操作类别区分——
- **管理操作**（修改元数据、切换公开、软删除、恢复、彻底删除）：要求文档存在且 `owner_id=当前用户`，并按操作要求 `is_deleted` 为指定状态（软删除只针对未删除文档，恢复/彻底删除只针对已软删除文档）——统一由 `_get_document_for_owner(db, doc_id, user_id, is_deleted=...)` 三条件定位。
- **查看操作**：按接口不同应用各自的可见性规则——`GET /documents/all`、`GET /documents/uncategorized` 只返回本人文档（`owner_id=当前用户`）；`GET /documents/filter`（`list_documents`）与 `GET /documents/{doc_id}/content` 应用 `shared/document_visibility.py` 的统一口径（`未删除 且 [本人 或 已公开]`），因此本人文档与他人公开文档均可能查看到，他人私有与已软删除文档不可见。

**涉及的代码落点**：Router `manage/controller/router.py::filter_documents / list_all_docs / list_uncategorized / get_document_content / update_doc_meta / toggle_visibility / delete_doc / restore_doc / permanent_delete_doc`；Service `manage/service/document_service.py::list_documents / update_document_meta / delete_document / restore_document / permanent_delete_document` 及孤儿文件清单函数（`register_cleanup_intent`、`confirm_cleanup_intent`、`clear_cleanup_intent`、`retry_orphan_file_cleanup`、`_safe_upload_rel_path`），而切换公开状态的 `toggle_doc_visibility` 实际写在 `manage/service/folder_service.py`（文档生命周期函数体住在 document_service，此函数按现状未迁入，如实记录）；Shared `shared/document_visibility.py::require_user_id / visible_document_condition / is_document_visible_to_user`；Repository 无独立模块，Session 直接访问 `documents` / `chunks` / `document_folders` / `favorite_documents` / `document_tags`。

**正常业务流程**
1. **查看自己的文档**：`GET /documents/all`（`get_all_documents`）返回本人未软删除文档；`GET /documents/uncategorized`（`get_uncategorized_documents`）排除已归入文件夹者；`GET /documents/filter`（`list_documents`）在"当前用户可见集合"（本人含私有 + 他人公开，排除软删除）内按 `owner_id` / `keyword` / `source_type` / `is_public` 进一步筛选——`owner_id` 只是可见集合内的过滤器，篡改它也无法取到他人私有文档；`GET /documents/{doc_id}/content` 仅在 `is_document_visible_to_user` 为真时返回拼接后的正文。
2. **修改元数据**：`PUT /documents/{doc_id}/meta` 经 `update_document_meta`，**只允许 `title` 与 `is_public`**（`ALLOWED_META_FIELDS`）；标题去首尾空白且不得为空，`is_public` 直接赋值，随后 `db.commit()` + `refresh`，不改 chunks、不重建 Embedding。Router 用 `req.dict(exclude_unset=True)` 只传实际提交的字段，并把含"无权"/"不存在"的 `ValueError` 映射为 404、其余映射为 400。
3. **切换公开状态**：`POST /documents/{doc_id}/toggle-visibility` 经 `folder_service.toggle_doc_visibility`，仅对本人未删除文档翻转 `is_public`。
4. **软删除**：`DELETE /documents/{doc_id}` 经 `delete_document`，只把 `is_deleted=True`、`deleted_at=datetime.utcnow()` 后提交；**不动 chunks、关联数据与本地文件**。
5. **恢复**：`POST /documents/{doc_id}/restore` 经 `restore_document`，只把 `is_deleted=False`、`deleted_at=None` 后提交；测试确认 chunks 及 embedding、文件夹/标签/收藏关联、物理文件都原样保留。
6. **彻底删除**：`DELETE /documents/{doc_id}/permanent` 经 `permanent_delete_document`，仅对已软删除的本人文档按四步执行：① 先 `retry_orphan_file_cleanup(db)` 自愈历史清单（失败不阻断）；② 数据库删除前 write-ahead 原子预登记待清理文件（`uploads/.orphan_cleanup.json`，条目含 `doc_id`/`path`/`phase=pending|confirmed`）；③ 同一事务删除 `chunks` / `document_folders` / `favorite_documents` / `document_tags` 及 Document 本身并提交；④ 提交成功后确认意图并按安全相对路径删除物理文件，返回 `file_cleanup`（`success` / `failed: ...` / `not_applicable`）。

**异常与边界情况**
- 传 `content` 等白名单外字段：service 抛"不支持修改的字段"，Router 映射 **400**；请求模型 `DocumentUpdate` 虽声明 `content`，但被白名单拒绝。仓库内另有 `ingest/service/reindex_service.py::reindex_document`（替换 chunks 并重算向量），但**没有任何 Router 挂载它**（仅测试直接调用），因此**实际接口不支持正文修改**，修改正文需重新收录；不可把本流程写成在线编辑。
- 非所有者 / 状态不符（如未软删除就彻底删除、重复恢复）：`delete_document` / `restore_document` / `permanent_delete_document` 返回 `{"error": "文档不存在或无权操作"}`（HTTP 200 + error 体，非抛 404）；`toggle_doc_visibility` 返回 `{"error": "not found"}`；`update_document_meta` 对他人文档则抛 `ValueError` 被 Router 映射 404。正文读取对不可见文档返回 404（不泄露存在性）。标题空或纯空白：400；DB 提交异常：`update_document_meta` 回滚后上抛。
- **清单写入失败**：在 DB 删除前中止，返回"无法登记文件清理清单，已中止删除以保证可追踪性"，DB 记录与文件都保留。
- **DB 删除失败**：事务 rollback 并撤销预登记条目，避免后续误删仍属于该文档的文件。
- **文件清理失败**：**不回滚已提交的数据库**；预登记条目保留，可经 `retry_orphan_file_cleanup(db)` 幂等重试；每次彻底删除前也会自愈历史清单。非法路径（含 `/`、`\`、`..`、子目录）不写入清单、不尝试删除。
- **崩溃窗口**：pending 条目带 `db` 重试时，文档仍在→撤销意图且不删文件；文档已不在→确认意图后清理；不带 `db` 时保守保留 pending，绝不盲删。清单写入用"临时文件 + fsync + `os.replace`"，`.tmp` 在任何失败路径都被清理。
- **前端删除确认文案与实际行为不一致（当前用户可见问题）**：`FolderView.tsx::handleDelete` 的确认文案为"警告：确定要彻底删除这个文件吗？物理文件也将被删除！"，但实际调用 `deleteDoc`，后端执行软删除（`document_service.delete_document` 仅置 `is_deleted=True` / `deleted_at`，物理文件、chunks 与关联数据均保留）。文案会误导用户以为不可恢复且文件已删除；而恢复入口当前前端又未开放，用户误删后无法在当前界面自行撤销。本轮只记录，不改前端代码。

**数据变化与持久化**：元数据/公开切换只改 `documents.title`、`documents.is_public`；软删除/恢复只改 `documents.is_deleted`、`deleted_at`；彻底删除物理删除 Document 行与四类关联，并按 `uploads/` 下安全相对文件名清理文件；文件清理状态记入 `uploads/.orphan_cleanup.json`。

**涉及层**：Router 只做适配与错误映射；Service 承载归属判断、可见性与补偿；Shared 提供可见性单一定义；无独立 Repository。与其他模块协作：软删除后文档自动从广场、作者主页、标签文档、收藏、检索、正文等所有入口消失；彻底删除会清理文件夹/标签/收藏关联，但**不删除文件夹与其他文档**；正文读取只拼接 `doc.chunks.content`。

**验收标准**
- 仅所有者能修改元数据/切换公开/删除/恢复/彻底删除；他人操作不改变数据。
- 元信息接口仅接受 `title`/`is_public`，`content` 返回 400，且 chunks 数量与内容不变（无 reindex）。
- 软删除—恢复—彻底删除链路可验证：软删后各入口均排除、恢复后关联与向量完整、彻底删除后关联数据清零。
- 文件清理失败不回滚数据库，孤儿文件登记在清单中且可幂等重试；清单写入原子替换，不留 `.tmp`，损坏 JSON 被安全忽略。

---

## 故事二 B：文件夹管理

**用户故事**：作为知识库主人，我希望创建文件夹分组自己的文档、控制文件夹是否公开，并在需要时重命名或删除文件夹，以便按主题整理资料并向他人展示部分内容。

**角色 / 目标 / 入口**：角色为文件夹所有者或浏览公开文件夹的其他用户；入口：`GET /folders`、`POST /folders`、`PUT /folders/{folder_id}/name`、`DELETE /folders/{folder_id}`、`GET /folders/{folder_id}/documents`、`POST /folders/{folder_id}/documents/{doc_id}`、`DELETE /folders/{folder_id}/documents/{doc_id}`、`POST /folders/{folder_id}/toggle-public`；公开浏览另见 `GET /square/folders`、`GET /square/folders/{folder_id}/docs`。

**前置条件**：管理类操作要求文件夹 `owner_id=当前用户`；加入文档时要求文件夹与文档**同时**归当前用户所有，且文档未软删除。

**涉及的代码落点**：Router `manage/controller/router.py::list_folders / add_folder / rename_existing_folder / delete_existing_folder / list_folder_docs / move_doc / remove_from_folder / toggle_folder_visibility / square_folders / get_square_folder_docs`；Service `manage/service/folder_service.py::create_folder / get_all_folders / rename_folder / delete_folder / get_documents_in_folder / add_doc_to_folder / remove_doc_from_folder / toggle_folder_public / get_public_folders / get_public_docs_in_folder / get_all_documents / get_uncategorized_documents`（`_serialize_document` 附带标签）；Shared 可见性经 `document_service` re-export；无独立 Repository，Session 直接访问 `folders` / `document_folders` / `favorite_folders`。

**正常业务流程**
1. **创建**：`POST /folders` → `create_folder` 生成 uuid4 id、`owner_id=当前用户`、`is_public` 默认 `False`。注意此接口**不校验名称非空**（与重命名的校验不同）。
2. **查看自己的文件夹**：`GET /folders` → `get_all_folders` 只返回本人文件夹（id/name/is_public）。
3. **重命名**：`PUT /folders/{id}/name` → `rename_folder` 校验归属与 `new_name.strip()` 非空后更新 `name`。
4. **删除**：`DELETE /folders/{id}` → `delete_folder` 校验归属后删除该文件夹的 `document_folders`、`favorite_folders` 关联和 `folders` 行（显式 `.delete()`），**不删除任何文档**，原文档变为"未分类"。
5. **加入文档**：`POST /folders/{folder_id}/documents/{doc_id}` → `add_doc_to_folder` 只新增 `document_folders` 关联；已存在则直接成功（幂等）；**不改变文档归属或 `is_public`**。
6. **移出文档**：`DELETE /folders/{folder_id}/documents/{doc_id}` → `remove_doc_from_folder` 只删关联、不删文档；文档归属也须为当前用户，但**不要求未删除**（便于清理已软删除文档的历史关联）。
7. **查看文件夹内文档**：`GET /folders/{id}/documents` → `get_documents_in_folder`：所有者看到其中全部未软删除文档（含自身私有文档）；非所有者仅当文件夹公开时可见，且只看到其中 `is_public=True`、未软删除的文档；私有文件夹对非所有者返回 `{"error": "文件夹不存在或无权访问"}`。
8. **公开文件夹**：`POST /folders/{id}/toggle-public` → `toggle_folder_public` 仅翻转 `folders.is_public`，**绝不批量修改其中文档的 `is_public`**；`GET /square/folders` 列出所有公开文件夹，`GET /square/folders/{id}/docs` 仅当文件夹存在且公开时返回其中自身公开且未删除的文档，私有/不存在的文件夹返回空列表（不泄露内容）。

**异常与边界情况**
- 对他人文件夹做重命名/删除/切换公开：返回 `{"error": "文件夹不存在或无权限"}`；加入时文件夹错误为"文件夹不存在或无权操作"；移出跨用户历史关联（文件夹是自己的但文档不是）返回"文档不存在或无权操作"。均不改变数据。
- 加入**他人公开文档**也被拒绝（公开不等于可管理）；加入已软删除的自有文档同样拒绝。新名称纯空白：返回"文件夹名不能为空"。
- 已软删除文档不出现在文件夹详情与公开文件夹详情中；文档公开状态不因加入/移出文件夹而变化。
- **与任务措辞的差异（如实记录，不擅自改规则）**：任务描述"他人的公共文件夹中，只能展示当前用户自己的公开文档"。实际代码 `get_documents_in_folder` 对非所有者只过滤 `Document.is_public == True`（叠加 `is_deleted == False`），**没有再按 `owner_id == 当前用户` 过滤**；`get_public_docs_in_folder` 同样只按文档自身公开状态过滤。由于加入文档时限制"只能把自己的文档加入自己的文件夹"，正常数据下公开文件夹里的文档属于文件夹创建者，因此非所有者看到的是"该文件夹内公开的文档（通常是文件夹创建者的公开文档）"，而非"浏览者本人拥有的公开文档"。此处按实际代码描述。
- 另一个易混点：文件夹 `is_public` 与文档 `is_public` 是两个独立字段；公开文件夹**不会**使其中的私有文档自动公开。

**数据变化与持久化**：`folders(id, name, owner_id, is_public)` 随创建/重命名/切换公开/删除变化；`document_folders(document_id, folder_id)` 联合主键随加入/移出增删，删除文件夹时显式清空其全部关联；`favorite_folders` 在删除文件夹时一并清理。文档表不受文件夹操作影响。

**涉及层与协作**：Router 仅适配并直接返回 service 的 `{"error": ...}` 结果（本组路由未做 ValueError→HTTP 映射，错误以 200 响应体返回）；Service 内联书写文件夹与文档的归属/公开过滤条件，未复用 `visible_document_condition`，但语义与统一可见性一致。与故事二 A 协作：删除文档会清理 `document_folders` 关联；软删除文档保留关联但详情入口过滤。与故事二 C 协作：文档序列化附带标签列表。与故事四协作：收藏只建立用户私有关系，不改变所有权或公开状态。

**验收标准**
- 文件夹创建/列表/重命名/删除/公开切换严格限定所有者；他人操作不改变数据。
- 仅能将自己拥有且未软删除的文档加入自己的文件夹，重复加入幂等；移出只删关联。
- 私有文件夹不可通过 folder_id 直连读取；对非所有者，公开文件夹详情**只展示该文件夹内 `is_public=True` 且未软删除的文档**——按当前正常关联规则（只能把本人文档加入本人文件夹），这些文档通常属于**文件夹创建者**，而不是浏览者本人；代码未按 `owner_id == 浏览者` 过滤，也不因文件夹公开而自动公开任何文档。
- 删除文件夹不删除文档，文档回到未分类列表；取消文件夹公开不反向修改文档公开状态。

---

## 故事二 C：标签管理

**用户故事**：作为知识库使用者，我希望能使用全局共享的标签给自己的文档打标、按标签查找资料，并在必要时置顶或删除由我创建的标签，以便跨用户复用统一的分类词汇。

**角色 / 目标 / 入口**：角色为具有有效当前用户上下文的用户（当前模拟用户，非真实登录认证；标签创建者拥有删除特权）；入口：`GET /tags`、`POST /tags`、`DELETE /tags/{tag_id}`、`POST /tags/{tag_id}/pin`、`POST /documents/{doc_id}/tags/{tag_id}`、`DELETE /documents/{doc_id}/tags/{tag_id}`、`GET /tags/{tag_name}/documents`。

**前置条件**：除 `GET /tags`（无当前用户依赖，直接列全局标签）外均经 `get_current_user` 注入用户；加/移除标签要求文档为本人所有且未软删除；删除标签要求当前用户是创建者且标签无关联。

**涉及的代码落点**：Router `manage/controller/router.py::list_tags / add_tag / remove_tag / toggle_tag_pin / add_document_tag / remove_document_tag / get_tag_documents`（创建错误 400，其余 `ValueError` 404；置顶路由注释明确"全局共享状态，无需按用户过滤"）；Service `manage/service/tag_service.py::create_tag / _normalize_name / get_all_tags / delete_tag / pin_tag / add_tag_to_doc / remove_tag_from_doc / list_documents_by_tag`；Shared `shared/document_visibility.py::visible_document_condition`（含 `require_user_id` fail-closed）在按标签查文档时复用；无独立 Repository，Session 直接访问 `tags` / `document_tags`。

**正常业务流程**
1. **创建**：`POST /tags` → `create_tag` 对名称去首尾空白、非空校验，按"去空白 + `casefold()`"规范化后在 Python 层全局查重（兼容大小写/空白差异），创建 `Tag(id=uuid4, name=去空白原值, pinned=False, creator_id=当前用户)`。空名/重名 → 400。
2. **查看**：`GET /tags` → `get_all_tags` 返回**全部全局标签**（不按用户过滤），按 `pinned` 倒序、`name` 升序排列。
3. **置顶**：`POST /tags/{id}/pin` → `pin_tag` 翻转 `pinned`；这是**全局状态，任何具有有效当前用户上下文的用户（当前模拟用户）都可切换**，不要求创建者身份，所有用户看到一致结果。
4. **删除**：`DELETE /tags/{id}` → `delete_tag` 先查存在，再校验 `creator_id == 当前用户`，再校验无任何 `document_tags` 关联，最后删除标签行；成功返回 `{"message": "标签删除成功"}`。
5. **加标签**：`POST /documents/{doc_id}/tags/{tag_id}` → `add_tag_to_doc` 校验文档未软删除且 owner 为当前用户、标签存在、无同关联，再新增 `document_tags` 行；重复添加 → 404。
6. **移除标签**：`DELETE /documents/{doc_id}/tags/{tag_id}` → `remove_tag_from_doc` 校验文档未软删除且 owner 为当前用户、关联存在，再删除该行。
7. **查看标签关联文档**：`GET /tags/{tag_name}/documents` → `list_documents_by_tag` 按 `Tag.name == tag_name` **精确匹配**（未做 casefold/去空白）找标签，再用 `visible_document_condition(user_id)` 过滤：未软删除且（本人文档 或 他人公开文档），排除他人私有与全部软删除文档。

**异常与边界情况**
- 标签不存在：删除/置顶/关联/按标签查询抛 `ValueError` → 404。
- 非创建者删除、`creator_id IS NULL` 的历史标签：一律 404（"只有标签创建者可以删除标签"），数据不变；历史迁移标签因此无人可冒名删除。
- 标签仍有关联文档：即使创建者也不能删，404 并提示"请先解除关联后再删除"，且不静默删除任何关联；各文档所有者逐一解除后即可删除。
- 给他人文档（含他人公开文档）加/移除标签：404（"无权管理该文档"）；给已软删除文档加/移除标签：404（"文档不存在"）。
- 按标签查询缺失/非法 user_id：`require_user_id` fail-closed 抛 `UserScopeRequiredError`，HTTP 入口均注入有效用户，不会退化为全局查询。

**关键规则核对**：标签是**全局共享词汇，不是用户私有标签系统**——所有用户看到同一份标签列表、置顶状态一致，且可在自己的文档上使用他人创建的标签；只有创建者能删除无关联的标签。任务要求"标签关联文档时必须遵守文档可见性规则"：实际代码中**写关联**（加/移除）按更严格的"文档所有者"校验；**读关联**（按标签查文档）复用 shared 可见性单一定义；两处都不会借标签暴露他人私有或已软删除文档。

**数据变化与持久化**：`tags(id, name, pinned, creator_id)` 的 `name` 有数据库唯一约束且 service 另做规范化查重，`pinned` 随置顶翻转，`creator_id` 创建时写入（历史数据经迁移补列为 NULL）；`document_tags(document_id, tag_id)` 联合主键随加/移除增删。彻底删除文档（故事二 A）会清理该文档的 `document_tags` 关联，使标签回到"可删除"状态。

**涉及层与协作**：Router 仅注入用户与映射错误；Service 承载全局唯一、创建者、置顶与关联规则；Shared 提供可见性条件；无独立 Repository。与故事二 B 协作：文件夹详情的文档序列化会附带标签（含 `pinned`）；与故事三 A 协作：按标签查文档与检索使用同一可见性口径；与故事六协作：`GET /tags` 与置顶状态不按用户过滤。

**验收标准**
- 标签全局唯一（规范化后）、全局可见、置顶全局一致；创建者字段正确记录。
- 仅创建者可删除无关联标签；非创建者、`creator_id=NULL`、有关联标签均拒绝且数据不变；关联解除后可删。
- 只有文档所有者能加/移除标签；按标签查文档只返回当前用户可见范围（本人 + 他人公开）并排除软删除，缺失用户上下文 fail-closed。

---

## 故事三 A：知识检索

**用户故事**：作为学习者，我希望用关键词或自然语言查询，系统结合关键词与语义检索，在我有权查看的范围内返回最相关的资料分块。

**涉及的代码落点**：Router `retrieve/controller/router.py::search_docs`（`GET /api/v1/search?q=&top_k=`）；Service `retrieve/service/search.py::search`（`tokenize`、`cosine_similarity`、混合排序）；Repository `retrieve/repository/chunk_repo.py::search_by_keywords`；Shared `shared/document_visibility.py::require_user_id` / `visible_document_condition`、`shared/embedding.py::get_embedding`（查询向量化）；当前用户 `shared/user_context.py::get_current_user`。

**主流程**
1. 用户输入查询词与可选 `top_k`。Router 注入当前用户与 DB Session，调用 `search(db, q, user_id=current_user.id, top_k=top_k)`。
2. 服务入口先做 fail-closed 校验 `require_user_id(user_id)`：缺失或非法用户上下文直接拒绝，不退化全局检索；空查询返回空结果。
3. 关键词检索：`tokenize`（jieba 分词 + 停用词/短词过滤）得到关键词，`chunk_repo.search_by_keywords` 用 LIKE 匹配，并在 SQL 中叠加文档可见条件。
4. 语义检索：用 `shared.embedding.get_embedding(query)` 将查询向量化；在数据库层筛选 `Chunk.embedding` 非空且其 Document 满足可见条件的分块，逐块算余弦相似度（维度不符/解析失败者跳过），保留相似度最高的 `top_k*3` 个候选。
5. 二次回查：对语义候选 id 回查数据库时**再次叠加**可见条件（纵深防御，避免仅靠候选 id 绕过范围）。
6. 混合评分与排序：有语义分时用 `0.7×语义分 + 0.3×关键词分`，Embedding 不可用时退化为纯关键词分；按综合分降序，返回前 `top_k` 条，每条含 chunk_id、document_id、content、分块序号与各路得分。

**异常流程**
- Embedding 服务不可用或查询向量化失败：降级为关键词检索，仍返回结果。
- 单个分块的向量 JSON 解析失败或维度不符：跳过该分块，不影响整体。
- 缺少或非法用户上下文：服务层 fail-closed 拒绝（HTTP 层缺失 422 / 格式 400 / 用户不存在 404）。

**验收标准**
- 关键词检索、语义检索主查、语义回查三处都应用当前用户可见条件，返回结果只含本人文档（含私有）与他人公开文档，排除他人私有与软删除文档（#46，PR #56）。
- 缺少或非法用户上下文时拒绝查询，不退化为全局检索。
- Embedding 不可用时仍有关键词结果；命中结果可追溯到 document_id 与 chunk_index。

---

## 故事三 B：Agent 智能问答

**用户故事**：作为学习者，我希望用自然语言提问，系统自动改写查询、组织多轮检索、筛选资料并生成带来源引用的回答，让我直接得到有依据的结论。

**涉及的代码落点**：Router `agent/controller/router.py::agent_chat_endpoint`（`POST /api/v1/agent/ask`，请求体 `AskRequest{question, top_k=3}`，闭包 `retrieve_adapter`）；Service `agent/service/agent_service.py::agent_chat` 及 `rewrite_query` / `refine_query` / `merge_results` / `is_sufficient` / `build_sources`；Tools `agent/tools/retrieve_tool.py::retrieve`、`agent/tools/qa_tool.py::generate_answer`；Shared `shared/llm.py::chat_completion`；检索仍由 `retrieve/service/search.py` 承担。

**主流程**
1. 用户提问并设置 `top_k`。Router 注入当前用户与 DB Session，定义 `retrieve_adapter(query, top_k)`——它调用 `retrieve.search` 并传入 `current_user.id`，再把该适配器传给 Agent 服务；Agent 自身不接收 DB Session。
2. 查询改写：`rewrite_query` 调用 `shared.llm.chat_completion` 把问题改写为检索词，失败则回退原问题。
3. 第一轮多路检索：对「原始问题」与「改写问题」（去重后）分别经工具调用适配器检索，每轮记录步骤状态与结果数。
4. 合并与筛选：`merge_results` 按 chunk_id 去重保留最高分（优先用检索返回的混合评分，否则用覆盖率与排名兜底），过滤低于阈值的分块并排序。
5. 充分性判断：`is_sufficient` 以最高分是否达到阈值判定；不足时 `refine_query` 生成新查询并再检索一轮（最多两轮，`MAX_RETRIEVAL_ROUNDS=2`，步骤数上限 8 防止无限执行），然后重新合并判断。
6. 生成回答：结果充分则 `qa_tool.generate_answer` 把分块编号拼成上下文，调用 `chat_completion` 生成带 `[1][2]` 引用标注的答案；不足则返回"无法可靠回答"的兜底文案。
7. 防幻觉与溯源：答案若含拒答关键词则来源列表置空，否则提取 chunk_id / document_id / content 作为 sources；返回 answer、sources、rewritten_query 与执行步骤 steps。

**异常流程**
- 检索调用出错：记录该轮 retrieve 步骤为 failed（含错误原因），不直接崩溃，继续后续流程。
- 改写 / 二次检索词生成 / 回答生成出错：分别回退原问题或返回兜底回答，并记录步骤状态。
- Agent 不直接接触数据库：DB Session 仅存在于 Router 层的适配器闭包，Agent 只通过 `retrieve_func` 拿到结果。

**验收标准**
- 任一检索轮次（原始问题、改写问题、二次检索）都经同一适配器注入当前用户，遵循与故事三 A 完全相同的可见性规则，无法绕过。
- 回答附带相关来源；已软删除文档与他人私有文档不出现在任何检索结果与来源中（#46 / #47，PR #56）。
- 检索或生成出错时记录步骤状态、不直接崩溃；检索不足时给出兜底回答而非编造。

---

### 共享与收藏的模块边界（以当前 `main` 代码为准）

- 三个领域的 Router 都在 `manage/controller/router.py`：广场 / 作者主页 / 收藏的入口分别为 `/square`、`/square/folders`、`/square/folders/{folder_id}/docs`、`/users/{author_id}/docs`、`/favorites/doc/{doc_id}`、`/favorites/folder/{folder_id}`、`/favorites`；Service 全在 `manage/service/folder_service.py`。
- **用户上下文注入并不一致**：`/square`、`/square/folders`、三个收藏接口注入 `current_user.id`；而 `/square/folders/{folder_id}/docs` 与 `/users/{author_id}/docs` 两个 Router **没有 `get_current_user` 依赖**，只按资源自身公开状态查询。文档如实记录此现状，不将其描述为"统一按当前用户过滤"。
- 前端在 `frontend/src/api.ts`（`getSquareDocs` / `getSquareFolders` / `getSquareFolderDocs` / `getUserPublicDocs` / `toggleFavDoc` / `toggleFavFolder` / `getMyFavorites`）与 `components/SquareView.tsx`、`components/UserProfileView.tsx`、`components/FavoriteView.tsx`；入口在 `App.tsx` 侧边栏"🌐 公共广场"与"⭐️ 我的收藏"。`user_id` 来自 `getCurrentUser()` 的**模拟用户上下文**（localStorage，张三/李四二选一，非法值回退张三），不是真实登录认证。

---

## 故事四 A：公共广场

**用户故事**：作为浏览者，我希望在公共广场看到他人公开的文档与公开文件夹、进入公开文件夹查看其中公开文档，并直接收藏感兴趣的资源，同时看不到他人私有或已删除的内容。

**角色 / 目标 / 入口**：角色为当前模拟用户（浏览者）；目标为发现并收藏公开资源。入口：侧边栏"🌐 公共广场"→ `SquareView`；页面含关键词搜索框、"公开的收藏夹"区与"公开的单文件"区；点击文件夹打开详情弹窗，点击单文件作者头像进入作者主页（见故事四 B）。

**前置条件**：`GET /square`、`GET /square/folders` 需有效当前用户上下文（注入 `current_user.id`，用于计算 `is_favorited`）；`GET /square/folders/{folder_id}/docs` 不需要用户上下文，只按文件夹公开状态判定。

**涉及的代码落点**：Router `manage/controller/router.py::get_square`（`GET /square`，`keyword` 查询参数）、`square_folders`（`GET /square/folders`）、`get_square_folder_docs`（`GET /square/folders/{folder_id}/docs`，**无当前用户依赖**）；Service `folder_service.py::get_public_documents / get_public_folders / get_public_docs_in_folder`；Shared 无直接可见性条件调用（这三个函数内联 `is_public==True` / `is_deleted==False` 过滤）；Repository 无独立模块，Session 直接查 `documents` / `folders` / `document_folders` / `favorite_documents` / `favorite_folders` / `users`；前端 `api.ts` 与 `SquareView.tsx`。

**正常业务流程**
1. **进入与加载**：`App.tsx` 侧边栏切到 `square` → `SquareView` 的 `useEffect` 并行调用 `getSquareDocs('')` 与 `getSquareFolders()`，分别 `GET /square?keyword=&user_id=…` 与 `GET /square/folders?user_id=…`，结果写入 `docs` / `folders` state 渲染。
2. **文档列表（公开的单文件）**：`get_public_documents(db, keyword, user_id)` 查 `Document`：条件 `is_public==True`、`is_deleted==False`，并**排除已归入任何公开文件夹的文档**（`~Document.id.in_(doc_ids_in_public_folders)`，避免与文件夹详情重复展示）；`keyword` 非空时对 `Document.title` 或 `User.nickname` 做 LIKE；再按当前用户已收藏的 `favorite_documents` 集合标注 `is_favorited`。返回每项 `{id,title,source_type,source_url,author_name,author_avatar,author_id,is_favorited}`。
3. **文件夹列表（公开的收藏夹）**：`get_public_folders(db, user_id)` 查 `Folder.is_public==True`，按当前用户已收藏的 `favorite_folders` 标注 `is_favorited`，返回 `{id,name,owner_name,is_favorited}`。
4. **文件夹详情**：点击文件夹 → `handleOpenFolder` 调 `getSquareFolderDocs(folder.id)`（`GET /square/folders/{folder_id}/docs`，**不带 user_id**）→ `get_public_docs_in_folder`：文件夹须存在且 `is_public==True`，再取其 `document_folders` 关联中 `is_public==True` 且 `is_deleted==False` 的文档，返回 `{id,title,source_type,source_url}`（无作者信息与收藏标记）。
5. **文档预览与收藏**：文件夹详情内点击文档 → 非图片/视频调 `getDocContent`（`GET /documents/{id}/content`，注入当前用户，走统一可见性；见故事三 A 与故事二 A）拼接 `chunks.content` 预览；图片/视频按 `source_url` 直接渲染 `<img>/<video>`。点"收藏"按钮 → `toggleFavDoc(id)` / `toggleFavFolder(id)`（见故事四 C），随后 `loadData(keyword)` 重新拉取广场列表刷新 `is_favorited`。
6. **数据流向**：SQLite 表 → Service 构造 dict 列表 → FastAPI JSON 响应 → axios `.data` → React `useState` → 列表/弹窗渲染；收藏按钮只改收藏关系表，再靠重新拉取更新按钮状态。

**异常与边界情况**
- **他人私有与软删除**：广场文档/文件夹列表及文件夹详情都要求资源自身 `is_public==True`；软删除文档（`is_deleted==True`）一律不出现。私有文档即便被猜测 id，正文接口也返回 404 不泄露存在性（见故事二 A）。
- **不存在或不可见的文件夹详情**：`get_public_docs_in_folder` 对私有文件夹或不存在的 folder_id 都返回**空列表 `[]`（HTTP 200）**，而非 404——前端显示"这个公开收藏夹还是空的"。这与正文读取的 404 口径不同，按代码如实记录。
- **文档公开与文件夹公开相互独立**：`toggle_folder_public` 只翻转 `folders.is_public`，不批量改文档 `is_public`（见故事二 B）；因此公开文件夹里只会出现本身已公开的文档，私有文档不会因为加入公开文件夹而暴露。
- 广场关键词搜索只匹配标题与作者昵称，不做语义检索；搜索失败时前端仅 `console.error`，保留旧列表。

**数据变化与持久化**：本故事的三个查询均为只读，不改变任何表；点击收藏时仅 `favorite_documents` / `favorite_folders` 增删关系行（见故事四 C）。涉及的库表：`documents`（`is_public` / `is_deleted`）、`folders`（`is_public`）、`document_folders`（文件夹成员）、`users`（`nickname` / `avatar` 用于作者展示）、两张收藏表（用于 `is_favorited`）。

**涉及层与模块协作**：Router 注入用户或按公开状态直查（两个详情接口不注入用户）；Service 内联公开/删除过滤，未调用 shared 可见性条件，但对外呈现的都是"公开且未删除"资源；广场文档列表通过"排除公开文件夹内文档"与文件夹详情分工去重。与故事二 B 协作：公开状态由文件夹管理模块切换；与故事二 A 协作：正文读取走统一可见性；与故事四 B/C 协作：作者头像跳转作者主页，收藏按钮走收藏服务。

**验收标准**
- 广场文档/文件夹只展示 `is_public==True` 且未软删除的资源；他人私有与软删除文档不出现。
- 公开文件夹详情只展示其中 `is_public==True` 且未软删除的文档；私有/不存在文件夹返回空列表而非 404。
- 文档公开与文件夹公开独立，公开文件夹不会自动公开其中的私有文档。
- 列表 `is_favorited` 按当前模拟用户计算；数据从 DB 经 Service/Router/axios 到 React state 的流向可追踪。

---

## 故事四 B：作者主页

**用户故事**：作为浏览者，我希望从广场文档的作者信息进入某个作者的主页，查看该作者公开的资料列表，以便了解其分享内容。

**角色 / 目标 / 入口**：角色为浏览者与"被访问的作者"（两者可能不同）；入口为广场"公开的单文件"区中点击作者头像/昵称（`onViewUser(d.author_id)`）→ `App.tsx` 设 `viewingUserId` 并切到 `profile` 页；页面有"⬅ 返回广场"按钮。

**前置条件**：目标作者 id 来自路径参数 `author_id`（广场列表返回的 `author_id`）；接口**不依赖当前用户上下文**，不读取或覆盖当前操作者身份（Issue #45 裁决）。

**涉及的代码落点**：Router `manage/controller/router.py::user_profile`（`GET /users/{author_id}/docs`，**仅路径参数 + DB，无 `get_current_user`**）；Service `folder_service.py::get_user_public_docs`；无独立 Repository，Session 直查 `documents`；前端 `api.ts::getUserPublicDocs`（`GET /users/{userId}/docs`，**不传 user_id**）与 `components/UserProfileView.tsx`。

**正常业务流程**
1. 广场点击作者头像 → `onViewUser(author_id)` → `App.tsx` 记录 `viewingUserId`、切到 `profile` tab。
2. `UserProfileView` 的 `useEffect` 调 `getUserPublicDocs(userId)` → `GET /users/{author_id}/docs`。
3. `get_user_public_docs(db, author_id)` 查 `Document`：`owner_id==author_id`、`is_public==True`、`is_deleted==False`，返回 `{id,title,source_type}` 三项。
4. 页面渲染一个"公开资料列表"，每条显示 `📄 {title}`；无更多字段。

**异常与边界情况**
- **作者不存在 / 无公开内容**：查询按 `owner_id` 过滤，两者都返回**空列表**（HTTP 200），前端显示"该用户还没有公开资料。"；没有 404 或专门的作者不存在处理。
- **私有与软删除过滤**：只返回 `is_public==True` 且 `is_deleted==False` 的文档；作者私有文档与已软删除文档都不出现。
- **当前用户 ≠ 被访问作者**：`author_id` 是"被查看目标"，与当前模拟用户无关；接口不注入 `user_id`，因此不存在"用当前用户身份冒名查看"的问题，也不返回收藏状态。

**当前实现不具备的能力（如实记录，勿写成已实现）**：作者主页**只展示公开文档标题列表**——不展示作者昵称/头像、不展示公开文件夹、不展示任何统计数据（文档数、收藏数、学习数据等均无）、不提供收藏按钮、不提供文档正文预览。`get_user_public_docs` 的返回字段只有 `id`/`title`/`source_type`；`manage` Router 中也**没有**作者资料或作者统计接口（仅 `/users/{author_id}/docs` 一个）。旧文档笼统写"在作者主页看到 A 的公开资源"容易被误读为上述能力均已实现，本版按实际代码收敛。

**数据变化与持久化**：纯只读查询，无任何表变更。涉及 `documents` 表的 `owner_id` / `is_public` / `is_deleted` 三列。

**涉及层与模块协作**：Router 不注入当前用户，Service 只按目标作者 + 公开状态过滤；与故事四 A 协作：作者入口来自广场文档列表的 `author_name`/`author_avatar`/`author_id`；与故事二 A 协作：软删除文档自动从作者主页消失；与故事四 C 协作：作者主页本身无收藏入口，收藏在广场完成。

**验收标准**
- 作者主页只展示目标作者 `is_public==True` 且未软删除的文档；私有/已删除文档不出现。
- `author_id` 为被访问作者，与当前模拟用户解耦；接口无需用户上下文。
- 作者不存在或无公开内容时返回空列表并显示提示，不报错。
- 不声称存在作者信息、公开文件夹、统计数据、收藏或预览等未实现能力。

---

## 故事四 C：收藏管理

**用户故事**：作为浏览者，我希望收藏自己有权访问的文档或文件夹、在"我的收藏"中查看并取消收藏，以便快速回到感兴趣的资料，同时不改变资料的归属与公开状态。

**角色 / 目标 / 入口**：角色为当前模拟用户（收藏关系归属者）；入口为广场列表/文件夹详情的"收藏"按钮（`toggleFavDoc` / `toggleFavFolder`）与侧边栏"⭐️ 我的收藏"→ `FavoriteView`。

**前置条件**：三个收藏接口均注入 `current_user.id`（模拟用户上下文，非真实认证）；新增收藏要求资源存在且当前用户可访问，取消收藏只按"当前用户 + 资源 id"定位关系。

**涉及的代码落点**：Router `manage/controller/router.py::fav_doc`（`POST /favorites/doc/{doc_id}`）、`fav_folder`（`POST /favorites/folder/{folder_id}`）、`my_favorites`（`GET /favorites`）；Service `folder_service.py::toggle_favorite_doc / toggle_favorite_folder / get_my_favorites`（后者用 `visible_document_condition` 来自 shared，经 `document_service` re-export）；Shared `shared/document_visibility.py::is_document_visible_to_user / visible_document_condition`；Repository 无独立模块，Session 直查 `favorite_documents` / `favorite_folders` / `documents` / `folders`；前端 `FavoriteView.tsx`（取消收藏有 `window.confirm` 确认，点收藏夹走 `getSquareFolderDocs` 看其中公开文档）。

**正常业务流程**
1. **收藏文档**：`toggle_favorite_doc(db, user_id, doc_id)` 先按 `(user_id, document_id)` 查关系；不存在则查 `Document`：不存在或 `is_deleted==True` → `{"error":"文档不存在"}`；再用 `is_document_visible_to_user(doc, user_id)` 判定（`未删除 且 [本人 或 已公开]`），不可访问 → `{"error":"文档不存在或无权收藏"}`；通过则 `db.add(FavoriteDocument(user_id=当前用户, document_id=doc_id))` 并提交，返回 `{"status":"added"}`。
2. **收藏文件夹**：`toggle_favorite_folder(db, user_id, folder_id)` 先按 `(user_id, folder_id)` 查关系；不存在则查 `Folder`：不存在 → `{"error":"文件夹不存在"}`；`folder.owner_id != user_id and not folder.is_public` → `{"error":"文件夹不存在或无权收藏"}`；通过则新增 `FavoriteFolder(user_id=当前用户, folder_id=…)` 并提交。
3. **重复收藏（toggle）**：关系已存在时**第二次点击即取消**——只 `db.delete(关系)` 并提交，返回 `{"status":"removed"}`；第三点击再加回。测试验证 added→removed→added 循环。注意：取消分支**不重新校验资源可见性**，即使资源已转私有或软删除也允许取消，便于清理无效关系。
4. **查看收藏列表**：`GET /favorites` → `get_my_favorites(db, user_id)`：文档侧 `FavoriteDocument join Document`，条件 `FavoriteDocument.user_id==当前用户` 且 `visible_document_condition(user_id)`；文件夹侧 `FavoriteFolder join Folder`，条件 `FavoriteFolder.user_id==当前用户` 且（`Folder.owner_id==当前用户` 或 `is_public==True`）。返回 `{documents:[{id,title,source_type,source_url,owner_name}], folders:[{id,name,owner_name}]}`。前端分"收藏的单文件""收藏的收藏夹"两栏，点开可预览或看其中公开文档。
5. **取消收藏**：`FavoriteView` 点击"取消"并确认 → 再次调用对应 toggle 接口，删除的是**当前用户自己的**那条关系；不触碰被收藏资源本身。

**异常与边界情况**
- 收藏他人私有文档 / 私有文件夹：被拒（`文档不存在或无权收藏` / `文件夹不存在或无权收藏`），不建立关系；收藏自己私有文档/私有文件夹**允许**（本人可见即可）。
- 资源不存在：文档返回"文档不存在"、文件夹返回"文件夹不存在"；已软删除文档不可新增收藏（"文档不存在"）。
- **本人私有文件夹的打开限制**：当前允许用户收藏自己的私有文件夹（收藏条件 `owner_id==user_id or is_public`），且收藏列表对自有文件夹不过滤 `is_public`，因此它会出现在收藏列表中。但 `FavoriteView` 点击文件夹时调用的是 `getSquareFolderDocs`（`GET /square/folders/{folder_id}/docs`），该接口只读取 `is_public==True` 的文件夹及其内部公开且未删除的文档，因此本人私有文件夹虽然可以出现在收藏列表中，点击后仍可能返回空列表。当前实现尚未根据文件夹所有权切换到本人文件夹详情接口，应如实记录为现有功能限制，不要描述成已经支持从收藏列表查看本人私有文件夹的全部内容。
- **收藏列表的隐藏策略**：状态变化不删除收藏关系——文档软删除后关系保留、列表隐藏，恢复（`restore_document` 仅复位 `is_deleted=False`）后只要当前用户仍满足可见性条件即可重新显示；文档转为私有（`toggle_doc_visibility` 翻转 `is_public`）、文件夹转为私有（`toggle_folder_public` 翻转 `is_public`）后关系同样保留，但对无权访问的当前用户隐藏，重新公开后可再次显示。物理删除则不同：彻底删除文档（`permanent_delete_document`）会在同一事务清理对应的 `favorite_documents` 关系，删除文件夹（`delete_folder`）会清理对应的 `favorite_folders` 关系，因此不会留下需要通过列表过滤隐藏的收藏关系。
- **收藏只建立关系**：不复制资源、不改变所有权或 `is_public`（测试验证收藏文件夹后 owner 与公开状态不变）。
- **删除资源时的关系清理**：彻底删除文档（`permanent_delete_document`，故事二 A）在同一事务删除其 `favorite_documents` 关系；文档软删除（`delete_document`）只修改 `is_deleted` / `deleted_at` 状态位，`favorite_documents` 关系保留，但列表按可见性过滤隐藏。文件夹没有软删除流程：删除文件夹（`delete_folder`，故事二 B）会物理删除 `folders` 记录，并清理 `document_folders` 与 `favorite_folders` 中的对应关系，**不删除文件夹内的文档**（文档变为未分类）。

**关键规则核对（与审查清单逐条对照）**
1. "文档所有者或公开且未删除的文档可以收藏" —— **一致**：`is_document_visible_to_user` 即 `未删除 且 [本人 或 已公开]`。
2. "文件夹所有者或公开文件夹可以收藏" —— **一致**：`owner_id==user_id or is_public`。
3. "用户只能取消自己的收藏关系" —— **一致**：取消按 `(user_id, resource_id)` 定位，先查自己的关系。
4. "收藏列表隐藏已删除或当前用户不可见的资源" —— **一致**：文档用 `visible_document_condition`，文件夹用 owner-or-public，且隐藏而非删除关系。
5. "收藏只建立关系，不改变资源所有权和公开状态" —— **一致**。
- **与原文档不一致处**：旧文档写"收藏私有文档/文件夹被拒绝"，实际**自己的**私有文档/文件夹可收藏（他人私有才拒绝）；旧文档未说明 toggle 的重复点击语义、隐藏而非删除关系、以及删除资源时清理收藏关系。本版按代码修正，未改任何规则。

**数据变化与持久化**：`favorite_documents(user_id, document_id)`、`favorite_folders(user_id, folder_id)` 两张联合主键表；收藏/取消只增删其中的关系行，字段不含 `created_at` 等时间戳。文档/文件夹表本身不变；彻底删除文档、删除文件夹时由各自生命周期服务清理对应收藏关系。

**涉及层与模块协作**：Router 统一注入当前模拟用户；Service 用 shared 可见性判定可收藏性与列表过滤；与故事四 A 协作：广场按钮触发收藏并刷新 `is_favorited`；与故事二 A/B 协作：删除资源时清理收藏关系；与故事三 A 协作：收藏列表过滤与检索共用同一 shared 可见性口径。

**验收标准**
- 本人文档/文件夹与他人公开文档/文件夹可收藏；他人私有与软删除文档不可新增收藏；重复点击按 added→removed→added 切换。
- 取消收藏只删当前用户自己的关系，不删除资源；取消时资源不可见也允许。
- 收藏列表只展示当前用户可见、未删除的资源；失效关系隐藏但保留，恢复可见后重新出现。
- 收藏不改变资源所有权与公开状态；彻底删除文档、删除文件夹时对应收藏关系被清理。

---

## 故事五：错题学习（A–E）

> 与故事一至四的边界：错题、复习记录、知识点文本、推荐与学习统计属于独立数据域，不写入 `documents` / `chunks`，不走文档可见性与混合检索（故事一、故事三），不参与文件夹、标签、广场、收藏（故事二、故事四）。`user_id` 的含义与故事六一致：模拟用户上下文，不是真实身份认证。故事五五个页面均注入当前用户；故事四 A 的公开浏览类接口不注入当前用户，二者是既有裁决下的不同口径，不构成冲突。

---

## 故事五 A：错题记录管理

**用户与目的**：作为学习者，我希望新增、查看、修改和删除自己的错题，记录题目、正确答案、我的错误答案、错误原因和知识点文本，以便沉淀复习素材。

**触发条件**：侧边栏「📝 错题管理」进入 `MistakeView.tsx`；页面加载/状态筛选触发列表请求；表单「保存错题」、卡片「编辑错题」「删除错题」按钮触发写操作。

**前置条件**：所有接口注入 `get_current_user` 得到的当前模拟用户（`user_id` 查询参数：缺失 422、格式错 400、用户不存在 404；非真实认证）；写操作要求错题存在且 `user_id==当前用户`。

**涉及的代码落点**：Router `modules/mistake/controller/router.py::create_mistake / list_mistakes / update_mistake / delete_mistake`（`POST /api/v1/mistakes`、`GET /mistakes`、`PUT /mistakes/{id}`、`DELETE /mistakes/{id}`）；Model `mistake/domain/models.py::Mistake`；无独立 Service、无 Repository，CRUD 直接写在 Router；Shared `shared/user_context.py::get_current_user`、`shared/db.py::get_db`；前端 `MistakeView.tsx`（原生 `fetch` 到 `API_BASE=http://127.0.0.1:8000/api/v1`）。

**正常流程**
1. 创建：`POST /mistakes?user_id=…` → Router 按 `MistakeCreate` 取 `question`（必填），`correct_answer` / `wrong_answer` / `error_reason` / `knowledge_points` 默认空串；构造 `Mistake` 时固定 `status="pending"`、`review_count=0`、`last_reviewed_at=None` → `db.add` → `db.commit` → `db.refresh` → 返回 `{id, message}`。
2. 查看：`GET /mistakes?user_id=…[&status=…]` → 只查 `Mistake.user_id==当前用户`，可选状态限定为 `pending` / `reviewing` / `mastered`，按 `created_at desc` 排序；返回题目、三类答案/原因、知识点文本、状态、次数、最近复习时间和创建时间。
3. 修改：`PUT /mistakes/{id}?user_id=…` → 按 `id + user_id` 定位 → 整体覆盖 `question` / `correct_answer` / `wrong_answer` / `error_reason` / `knowledge_points`；前端用 5 次 `window.prompt` 收集后提交；**不改状态、复习次数、最近复习时间**。
4. 删除：`DELETE /mistakes/{id}?user_id=…` → 按 `id + user_id` 定位 → `db.delete(mistake)` + `db.commit`，**物理删除**，无 `is_deleted` / `deleted_at`，不可恢复。

**异常流程**
- ID 不存在或属于他人：故事五 A 中按 ID 操作的 `PUT` / `DELETE` 返回 HTTP 200 `{"message": "未找到错题"}`（不是 404），数据不变；列表天然不含他人数据（#53 集成测试覆盖）。
- 无效状态筛选：`GET /mistakes` 返回 HTTP 200 `{"message": "无效的复习状态"}`。
- 重复题目：当前代码未处理，`POST` 不做去重，同题可多次录入。
- 已删除错题再次操作：查不到，返回上述「未找到错题」。
- 删除时数据库异常：Router 无 `try/except`，异常上抛，事务内不留部分删除，也无补偿逻辑。
- 前端只检查 `response.ok`，不解析 error body；后端以 HTTP 200 返回错误时，前端可能把「未找到错题」当成成功并提示修改/删除成功，随后刷新列表才暴露数据未变。

**数据变化**：`mistakes` 行新增/整体覆盖/物理删除；删除时其 `mistake_review_records` 由 ORM relationship `cascade="all, delete-orphan"` 在同事务清理；无独立知识点表、无软删除字段。

**模块协作**：Router 直接持有 Session 完成 CRUD（无 mistake Service / Repository 层）；Model 定义表与级联；`shared/user_context.py` 提供模拟身份；`shared/db.py` 提供 Session；`modules/ingest/domain/models.py` 的 `User` 供外键与身份校验；前端 `App.tsx` 侧边栏挂载页面，切换用户时写 localStorage 并整页 reload。

**当前功能限制**：❌ 无重复错题检查；❌ 无软删除与恢复；❌ 无他人错题查看；❌ 后端错误通过 HTTP 200 + message 返回，前端可能误报成功；❌ 删除失败无专门错误响应；后端允许空串题目（仅前端拦截纯空白）。

**验收标准**：创建后状态为 `pending`、次数 0、最近复习时间为 null；只处理当前模拟用户的错题；编辑仅改五个内容字段；物理删除后该错题及其复习记录均不存在；跨用户写操作返回「未找到错题」且不改库。

---

## 故事五 B：复习状态与复习记录

**用户与目的**：作为学习者，我希望既能直接标记复习状态，也能在某次复习完成后留下可统计的记录，二者互不混淆。

**触发条件**：`MistakeView.tsx` 卡片上的状态下拉框触发状态修改；卡片「完成一次复习」「复习并标记为已掌握」按钮触发完成复习；`ReviewRecommendationView.tsx` 的同类按钮经 `api.ts::completeMistakeReview` 也触发完成复习。

**前置条件**：当前模拟用户有效；错题 `id + user_id` 可定位；请求状态必须是 `pending` / `reviewing` / `mastered`。

**涉及的代码落点**：Router `mistake/controller/router.py::update_mistake_status`（`PATCH /mistakes/{id}/status`，L197-228）、`complete_mistake_review`（`POST /mistakes/{id}/review`，L233-288）；Model `mistake/domain/models.py::Mistake` 与 `MistakeReviewRecord`（含 `review_records` relationship）；前端 `MistakeView.tsx`、`ReviewRecommendationView.tsx`、`api.ts::completeMistakeReview`。

**正常流程**

| 用户操作 | 接口 / 函数 | `status` | `review_count` | `last_reviewed_at` | `mistake_review_records` |
|---|---|---|---|---|---|
| 仅修改复习状态 | `PATCH .../status` → `update_mistake_status` | 改为请求值 | **不变** | **不变** | **不新增** |
| 完成一次复习（复习中） | `POST .../review` → `complete_mistake_review` | `reviewing` | `+1` | 更新为本次 UTC 时间 | 新增 1 条 |
| 完成一次复习（已掌握） | `POST .../review` → `complete_mistake_review` | `mastered` | `+1` | 更新为本次 UTC 时间 | 新增 1 条 |

1. 状态修改：校验状态枚举 → 按 `id + user_id` 定位 → 只写 `mistake.status` → `commit` + `refresh` → 返回 `{id, status, message}`；**不增加复习次数、不写最近复习时间、不新增复习记录**。
2. 完成复习：校验状态枚举与归属 → `reviewed_at = datetime.utcnow()` → 同一内存对象上写 `status`、`review_count = (review_count or 0) + 1`、`last_reviewed_at = reviewed_at` → 构造 `MistakeReviewRecord(id, mistake_id, user_id, status, reviewed_at)` 并 `db.add` → **同一个 `db.commit()`** 同时持久化错题更新与新记录 → 返回 `review_record_id` 等字段。
3. 复习记录字段：`id`、`mistake_id`、`user_id`、`status`（本次复习后的状态）、`reviewed_at`（带索引）。

**异常流程**
- 无效状态 / 错题不存在或不属于当前用户：均返回 HTTP 200 的 `{"message": "无效的复习状态"}` 或 `{"message": "未找到错题"}`，不产生任何写入。
- 复习写入中途失败：错题字段更新与新记录在同一事务内，未提交变更不会落库；Router 本身没有显式 `try/except/rollback`，由 Session 生命周期丢弃未提交状态，测试 `test_complete_review_rolls_back_on_failure` 覆盖该语义；异常不会转成友好错误体。
- 重复完成复习：当前代码未处理幂等，每次点击都会再加一次次数并新增一条记录。
- 跨用户复习：按 `user_id` 过滤后返回「未找到错题」，不改变数据。
- 前端仍只检查 `response.ok`，错误体为 HTTP 200 时可能提示「复习状态更新成功！」而实际未更新。

**数据变化**：`PATCH` 仅改 `mistakes.status`；`POST review` 同时改 `status` / `review_count` / `last_reviewed_at` 并向 `mistake_review_records` 插入一行；删除错题时记录由 **ORM 级联**删除——真实库 DDL 的 `FOREIGN KEY(mistake_id) REFERENCES mistakes(id)` **没有 `ON DELETE CASCADE`**，当前 SQLite 引擎默认不启用外键强制，因此不可把 ORM 级联写成数据库外键级联。

**模块协作**：Router 同时承担状态修改与复习写入（无 Service 封装）；Model 的 relationship 负责删除级联；`shared/user_context.py` 注入模拟用户；`shared/db.py` 的 Session 保证一次复习单事务；前端两个页面的按钮共用同一后端接口。

**当前功能限制**：❌ 无复习历史查看接口；❌ 无撤销、重做或编辑历史记录；❌ 无重复复习拦截；❌ Router 无显式回滚与错误响应封装；完成复习后 `MistakeView` 刷新错题列表、`ReviewRecommendationView` 刷新推荐列表，但不会自动刷新统计页。

**验收标准**：`PATCH` 后次数、最近复习时间、记录条数三项均不变；`POST review` 后三项同时变化且新增一条记录；一次复习的两类写入同事务；状态枚举外的值被拒；删除错题后其记录通过 ORM 级联清理；重复复习按每次新增处理。

---

## 故事五 C：知识点整理与薄弱点分析

**用户与目的**：作为学习者，我希望从错题自带的知识点文本中看到哪些知识点仍有未掌握错题，以便定位薄弱环节。

**触发条件**：侧边栏「📊 薄弱知识点」进入 `KnowledgePointView.tsx` 自动加载；页面「刷新数据」按钮；学习概览页（故事五 E）也复用同一统计结果。

**前置条件**：当前模拟用户有效；知识点来自错题的 `knowledge_points` 文本，允许为空。

**涉及的代码落点**：Router `mistake/controller/router.py::list_knowledge_point_statistics`（`GET /mistakes/knowledge-points`）；Service `mistake/service/knowledge_point_service.py::split_knowledge_points / get_knowledge_point_statistics`；Model `mistake/domain/models.py::Mistake.knowledge_points`（普通 `Text` 列）；前端 `KnowledgePointView.tsx`、`api.ts::getKnowledgePointStatistics`。

**正常流程**
1. 用户在错题创建/编辑时填写知识点文本（故事五 A）；按英文逗号、中文逗号、顿号、英文分号、中文分号和换行（`, ， 、 ; ； \r\n`）拆分，压缩连续空白，去空项，按 `casefold()` 去重，保留首次出现的写法。
2. `get_knowledge_point_statistics(db, user_id)` 只查当前用户全部错题，对每个知识点累计 `total_mistakes`、三种状态计数和 `review_count` 之和。
3. 计算 `unmastered_count = pending_count + reviewing_count`，`weak_rate = unmastered_count / total_mistakes`（保留 4 位），`status` 为 `weak`（有未掌握）或 `mastered`（全部已掌握）；未知状态计入 `pending` 以免误判为已掌握。
4. 按未掌握数降序、薄弱率降序、错题总数降序、知识点名称升序排列；返回 `user_id`、`total_knowledge_points`、`weak_knowledge_points`、`items`；前端渲染汇总卡片与知识点卡片，空数据显示空状态。

**异常流程**
- 知识点文本为空 / 无错题：拆分返回 `[]`，统计返回 0 / 0 / 空列表，前端显示「暂无知识点统计数据」。
- 知识点不存在或属于他人：当前无独立知识点实体，概念不适用；统计天然只覆盖当前用户错题。
- 同一知识点不同写法：仅按 `casefold()` 判重，不做同义词、错别字或语义归一化。

**数据变化**：全程只读，不写任何表；知识点不是独立实体或数据表，没有 `knowledge_point_id`，只作为 `mistakes.knowledge_points` 文本存在；删除/编辑错题会通过影响文本来源间接改变统计结果。

**模块协作**：`knowledge_point_service.py` 是唯一实现；被 Router 直接暴露，也被 `recommendation_service.py` 和 `analytics_service.py` 复用；前端页面只读展示与刷新，无写接口。

**当前功能限制**：❌ 不能独立创建、重命名或删除知识点；❌ 无知识点归属关系与知识点详情页；❌ 无 AI / LLM 归一化或分析；❌ 不能从知识点卡片跳转到关联错题列表。

**验收标准**：分隔符拆分与去重正确；只统计当前用户错题；`weak_rate` 与 `status` 口径一致；排序规则稳定；空数据返回空结构；不产生任何数据库写入。

---

## 故事五 D：个性化复习建议

**用户与目的**：作为学习者，我希望系统把待复习和复习中的错题按优先级排好并给出理由，以便先处理最需要巩固的内容。

**触发条件**：侧边栏「💡 智能复习建议」进入 `ReviewRecommendationView.tsx` 自动加载；「刷新建议」按钮；在该页完成复习后自动重新加载。

**前置条件**：当前模拟用户有效；候选仅 `pending` / `reviewing` 错题；`limit` 经 `Query(10, ge=1, le=50)` 约束，Service 内再钳制到 `[1, 50]`。

**涉及的代码落点**：Router `mistake/controller/router.py::list_review_recommendations`（`GET /mistakes/recommendations`）；Service `mistake/service/recommendation_service.py::get_review_recommendations / calculate_recommendation / calculate_days_since_review`（复用 `knowledge_point_service`）；前端 `ReviewRecommendationView.tsx`、`api.ts::getReviewRecommendations / completeMistakeReview`。

**正常流程**
1. 查询当前用户且状态为 `pending` / `reviewing` 的错题；`mastered` 不进入候选。
2. 调用 `get_knowledge_point_statistics(db, user_id)` 得到知识点条目，按名称 `casefold()` 建索引。
3. 对每道错题计算分数：`pending +60`、`reviewing +35`；关联任一 `weak` 知识点时 `+ round(max(weak_rate) * 20)`；`last_reviewed_at is None` 且 `reviewing` 时 `+10`；距上次复习 `days >= 7` 时 `+20`、`3 <= days < 7` 时 `+10`（`days` 按 UTC 计算且不小于 0）。
4. 分数 `>=60` 为 `high`、`>=35` 为 `medium`、其余为 `low`；先按分数降序，再按距复习天数降序（`None` 视为 0），最后按 `mistake_id` 升序；返回前 `limit` 条，理由中最多列 3 个匹配薄弱知识点。
5. 前端展示优先级、分数、复习次数、距复习天数、知识点标签和推荐理由；点击「完成一次复习」或「复习并标记为已掌握」走故事五 B 的 `POST review`，成功后重新拉取建议。

**异常流程**
- 无候选错题：返回 `total_recommendations=0`、`returned_count=0`、空 `items`，前端显示空状态。
- `limit` 越界：FastAPI `Query` 校验返回 422；Service 层另有 `[1, 50]` 钳制作为兜底。
- 已掌握错题 / 他人错题：分别被状态条件与 `user_id` 条件排除。
- 本接口不写库，无事务失败场景；前端只检查 `response.ok`，HTTP 200 错误体场景沿用前述限制。

**数据变化**：只读；不修改错题、复习记录或任何统计表。

**模块协作**：`recommendation_service.py` 复用 `knowledge_point_service.py` 的拆分与统计；Router 注入当前用户；前端完成复习时调用故事五 B 的同一接口，形成「建议 → 复习 → 重算建议」闭环。

**当前功能限制**：推荐是**确定性规则评分**，不使用 AI / LLM，也不做自适应调节；无推荐结果反馈/忽略机制；推荐页不支持直接 `PATCH` 状态，只能通过完成复习改变状态。

**验收标准**：候选范围排除 `mastered`；权重、阈值、排序、理由上限与 `docs/mistake-business-rules.md` 一致；用户隔离与 `limit` 钳制有效；无数据库写入；无 AI 参与。

---

## 故事五 E：学习数据统计

**用户与目的**：作为学习者，我希望看到错题总量、累计复习次数、历史记录条数、状态分布和按时间的学习趋势，以便了解学习投入与掌握进度。

**触发条件**：侧边栏「📈 学习数据统计」进入 `LearningAnalyticsView.tsx` 自动加载；「刷新数据」按钮；7 / 30 / 90 天与「每日统计 / 每周统计」切换。

**前置条件**：当前模拟用户有效；`days` 限定 7–365，`granularity` 限定 `day` / `week`。

**涉及的代码落点**：Router `mistake/controller/router.py::learning_analytics_overview`（`GET /mistakes/analytics/overview`）、`learning_analytics_trends`（`GET /mistakes/analytics/trends`）；Service `mistake/service/analytics_service.py::get_learning_overview / get_learning_trends`（复用 `knowledge_point_service`）；Model `Mistake` / `MistakeReviewRecord`；前端 `LearningAnalyticsView.tsx`、`api.ts::getLearningOverview / getLearningTrends`。

**正常流程**
1. 概览：`total_mistakes` 为当前用户实际存在的错题行数；`status_distribution` 按当前 `status` 计数；`total_reviews` 为各错题 `review_count` **字段累加**；`recorded_review_count` 为 `mistake_review_records` 中当前用户的**记录条数**；`mastered_mistakes` 为已掌握数；知识点总数与薄弱数复用故事五 C 的统计。
2. 趋势：以 **UTC** 当天为 `end_date`，`start_date = end_date - (days - 1)`，窗口 `[start_datetime, end_datetime)`；日粒度按 UTC 日期分桶，周粒度按所在周的周一分桶。
3. `review_count` 按复习记录 `reviewed_at` 归桶，`mastered_review_count` 统计其中 `status == "mastered"` 的记录，`new_mistake_count` 按错题 `created_at` 归桶；不通过错题当前状态推算历史复习。
4. 前端用概览卡片、状态分布条和折线图展示，并明确把「累计复习次数」与「复习历史记录条数」分开展示。

**异常流程**
- 参数越界：`days` 由 Router 的 `Query(30, ge=7, le=365)` 拦截并返回 422；`granularity` 无 Query 约束，非 `day` / `week` 时 Service 抛 `ValueError`，Router 捕获并返回 HTTP 400 `detail`；前端显示「学习数据加载失败」。
- 无错题 / 无记录：各项为 0，趋势仍返回完整空桶列表，前端显示空状态；历史趋势只能从复习记录功能上线后开始积累。
- 两个复习计数不一致：历史数据或状态直接修改会导致 `total_reviews != recorded_review_count`，代码分别返回、前端分别展示，不合并、不互相替代。
- 用户未切换 / 切换后：统计始终按请求中的当前模拟用户查询，与故事六一致。

**数据变化**：全程只读，不写错题、复习记录或其他表。

**模块协作**：`analytics_service.py` 直接查询两张错题相关表并复用知识点统计；Router 注入当前用户并转换参数异常；前端 `App.tsx` 侧边栏挂载页面，与推荐页、知识点页各自独立取数。

**当前功能限制**：❌ 时间口径固定 UTC，不能选择本地时区；❌ 无导出、对比或自定义指标；❌ 趋势依赖复习记录表，上线前的历史无法重建；`total_reviews` 与 `recorded_review_count` 不可混用。

**验收标准**：两个复习计数分别统计且分别展示；状态分布与知识点统计口径一致；趋势按 UTC 日/周分桶且依据真实记录时间；days 越界返回 422，granularity 非法返回 400；用户隔离；无数据库写入。

---

## 故事六：模拟用户上下文

**用户故事**：作为演示者，我希望切换用户后，各接口只处理当前用户的数据。

**主流程**
1. 前端在个人数据请求中传 `user_id`。
2. 后端 `get_current_user` 统一校验：缺失 422、格式错误 400、不存在 404。

**异常流程**
- 作者主页路径参数 `author_id` 表示被查看目标，与当前操作者是两个概念，不混用。
- 全局标签、置顶标签等共享状态不按用户过滤。

**验收标准**
- 所有需要身份的接口都接入当前用户上下文（公开浏览类接口按既有裁决不强制）。
- 明确声明这不是真实身份认证。
