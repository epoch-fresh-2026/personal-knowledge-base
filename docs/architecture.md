# Personal Knowledge Base — 系统架构与数据流

> 文档版本：2.0
> 更新日期：2026-11-30
> 文档状态：基于 `main` `b0931aa007c220feeef6b59c69761c63071b86c8` 的实际代码完成全量梳理
> 适用仓库：`epoch-fresh-2026/personal-knowledge-base`
>
> 阅读约定：本文描述**当前代码里真实存在**的组成、调用关系和数据流向；未实现能力与未来设想集中在第 15、16 节。
> 产品视角的用户故事、主流程与验收标准见 `docs/user-stories.md`；错题领域的具体口径见 `docs/mistake-business-rules.md`；本文不重复堆砌用户场景，只回答“系统由什么组成、模块如何协作、数据如何流动”。

---

## 1. 项目定位与系统边界

Personal Knowledge Base 是一个面向个人学习与知识管理的本地演示型 Web 系统。它把两条业务链路放在同一个应用里：

1. **个人知识管理链路**：上传文件或收录网页 → 解析、切分、生成向量 → 入库 → 检索 / Agent 问答 → 文件夹、标签、收藏、广场分享。
2. **学习反馈链路**：记录错题与知识点 → 标记状态 / 完成复习 → 知识点统计 → 规则推荐 → 学习趋势分析。

当前系统边界如下：

| 属于当前系统 | 不属于当前系统 |
|---|---|
| 文件/URL 收录、文本解析、分块、1024 维 Embedding | 真实注册登录、Token/Session、服务端授权 |
| SQLite 持久化、本地文件存储、混合检索、Agent 问答 | PostgreSQL / pgvector / 独立向量数据库 |
| 文档/文件夹/标签/收藏/广场CRUD | OCR、图片理解、视频 ASR、在线正文编辑 |
| 错题、复习记录、知识点文本统计、确定性推荐 | AI 生成的个性化模型、复习任务持久化表 |
| 模拟用户 `u_zhangsan` / `u_lisi` 的数据隔离 | 生产级审计、限流、密钥托管、可观测性体系 |

系统当前是**单机开发/演示架构**：前后端分离部署，后端单进程，数据库为本地 SQLite，外部依赖只有 DashScope Embedding、DeepSeek LLM 和收录 URL 时的目标网站。

---

## 2. 技术架构总览

### 2.1 技术栈

| 层次 | 实际实现 | 主要职责 |
|---|---|---|
| 页面层 | React + TypeScript + Vite | Tab 式页面切换、表单、列表、弹窗、SVG 图表 |
| 前端请求层 | Axios（`api.ts`）为主，MistakeView 原生 `fetch` 为例外 | 调用 `/api/v1`；携带 `user_id` 查询参数 |
| Web 层 | FastAPI | 路由注册、Query/Body 参数解析、依赖注入、HTTPException |
| 业务层 | 各模块 service + 部分 Router 内联逻辑 | 收录、检索、问答编排、管理规则、错题规则 |
| 共享层 | `backend/shared/` | 配置、DB Session、模拟用户、可见性、Embedding、LLM 客户端 |
| 持久层 | SQLite + SQLAlchemy ORM | 11 张业务表的读写 |
| 文件层 | `backend/uploads/`、`.ingest_tmp/`、`.orphan_cleanup.json` | 原始文件、暂存文件、删除补偿清单 |
| 外部服务 | DashScope Embedding、DeepSeek、目标网页 | 向量化、问答/改写、URL 正文抓取 |

### 2.2 系统架构图

```mermaid
flowchart TB
    subgraph FE["前端层"]
        APP["App.tsx<br/>Tab 页面容器与模拟用户切换"]
        UP["UploadPanel"]
        CHAT["ChatArea"]
        MGTUI["FolderView / SquareView<br/>FavoriteView / UserProfileView"]
        MISUI["MistakeView / KnowledgePointView<br/>ReviewRecommendationView<br/>LearningAnalyticsView"]
        AX["api.ts<br/>Axios 封装"]
        FETCH["MistakeView<br/>原生 fetch"]
    end

    subgraph APIL["API 路由层"]
        MAIN["main.py<br/>FastAPI /api/v1"]
        AGG["api/router.py<br/>仅汇总注册"]
        RING["ingest router"]
        RRET["retrieve router"]
        RAG["agent router"]
        RMGT["manage router"]
        RMIS["mistake router"]
    end

    subgraph BIZ["业务模块层"]
        ING["ingest<br/>解析/切分/Embedding编排/入库"]
        RET["retrieve<br/>关键词+语义混合检索"]
        AG["agent<br/>改写/多轮检索/答案组织"]
        MGT["manage<br/>文档生命周期/文件夹/标签/广场/收藏"]
        MIS["mistake<br/>错题/复习/知识点/推荐/统计"]
    end

    subgraph SHARED["shared 共享能力层"]
        CFG["config.py"]
        DB["db.py"]
        UC["user_context.py"]
        VIS["document_visibility.py"]
        EMB["embedding.py<br/>唯一 get_embedding"]
        LLM["llm.py<br/>chat_completion"]
    end

    subgraph STORE["持久化与文件系统"]
        SQLITE[("SQLite<br/>backend/pkb.db<br/>11 张表")]
        FS[("文件系统<br/>uploads/ 正式文件<br/>.ingest_tmp/ 暂存<br/>.orphan_cleanup.json 清单")]
    end

    subgraph EXT["外部服务"]
        DASHSCOPE["DashScope / 百炼<br/>text-embedding-v3 1024维"]
        DEEPSEEK["DeepSeek<br/>deepseek-chat"]
        WEB["用户提交的 URL<br/>目标网站"]
    end

    APP --> AX
    APP --> FETCH
    UP --> AX
    CHAT --> AX
    MGTUI --> AX
    MISUI --> FETCH
    MISUI --> AX
    AX --> MAIN
    FETCH --> MAIN
    MAIN --> AGG
    AGG --> RING
    AGG --> RRET
    AGG --> RAG
    AGG --> RMGT
    AGG --> RMIS

    RING --> ING
    RRET --> RET
    RAG --> AG
    RMGT --> MGT
    RMIS --> MIS

    AG -->|"retrieve_adapter 调用 search"| RET

    ING --> EMB
    RET --> EMB
    AG --> LLM

    ING --> DB
    RET --> DB
    MGT --> DB
    MIS --> DB
    ING --> FS
    MGT --> FS

    RET --> VIS
    MGT --> VIS

    DB --> SQLITE
    EMB --> DASHSCOPE
    LLM --> DEEPSEEK
    ING -->|"URL 收录抓取"| WEB

    UC -.->|"所有需要身份的接口依赖"| APIL
    CFG -.-> DB
    CFG -.-> EMB
    CFG -.-> LLM
```

**读图要点**

- `user_id` 是查询参数，由前端显式传入，不是 Header/Cookie；`get_current_user` 负责格式校验与查库校验。
- `GET /search` 后端存在，但前端**没有独立检索页面/API 调用**；普通检索经由 Agent 问答链路间接触发。
- Agent 不持有 DB Session：检索能力由 Agent Router 构造的 `retrieve_adapter` 闭包注入，闭包内部才访问 retrieve 与 DB。
- Embedding 供应商调用只有 `shared/embedding.py::get_embedding` 一份，入库与检索都复用它。
- SQLite 里保存业务数据、文本分块和向量 JSON；原始文件保存在本地文件系统；外部模型请求/响应只存在于内存，不落库。

---

## 3. 前端结构与页面/API 对应关系

### 3.1 前端入口与路由机制

- 入口链：`frontend/index.html` → `src/main.tsx` → `src/App.tsx`。
- 项目**没有 React Router**。`App.tsx` 定义 `Tab` 联合类型，用 `useState<Tab>('chat')` 切换 `chat/upload/folder/square/profile/favorite/mistake/knowledge/recommendation/analytics` 十个页面；作者主页由 `SquareView` 的 `onViewUser(author_id)` 回调切入。
- `src/api.ts` 创建唯一 Axios 实例，`baseURL = http://localhost:8000/api/v1`。
- `MistakeView.tsx` 是例外：它自定义 `API_BASE = http://127.0.0.1:8000/api/v1`，用原生 `fetch` 完成错题 CRUD/状态/复习请求，不经过 `api.ts`。

### 3.2 页面 → API 方法 → 后端接口映射

| 前端页面/组件 | API 方法 | HTTP + 路径 | 后端 Router / 函数 |
|---|---|---|---|
| UploadPanel | `uploadFile` | POST `/documents/upload` | ingest router `upload_document` |
| UploadPanel | `ingestUrl` | POST `/documents/url` | ingest router `ingest_url` |
| ChatArea | `askQuestion` | POST `/agent/ask` | agent router `agent_chat_endpoint` |
| FolderView / UploadPanel | `getFolders` | GET `/folders` | manage router `list_folders` |
| FolderView | `createFolder` | POST `/folders` | manage router `add_folder` |
| FolderView | `renameFolder` | PUT `/folders/{folder_id}/name` | manage router `rename_existing_folder` |
| FolderView | `deleteFolder` | DELETE `/folders/{folder_id}` | manage router `delete_existing_folder` |
| FolderView | `getFolderDocs` | GET `/folders/{folder_id}/documents` | manage router `list_folder_docs` |
| FolderView / UploadPanel | `moveDocToFolder` | POST `/folders/{folder_id}/documents/{doc_id}` | manage router `move_doc` |
| FolderView | `removeDocFromFolder` | DELETE `/folders/{folder_id}/documents/{doc_id}` | manage router `remove_from_folder` |
| FolderView | `toggleFolderPublic` | POST `/folders/{folder_id}/toggle-public` | manage router `toggle_folder_visibility` |
| FolderView | `getAllDocs` | GET `/documents/all` | manage router `list_all_docs` |
| FolderView | `getUncategorizedDocs` | GET `/documents/uncategorized` | manage router `list_uncategorized` |
| FolderView / SquareView / FavoriteView | `getDocContent` | GET `/documents/{doc_id}/content` | manage router `get_document_content` |
| FolderView | `toggleDocVisibility` | POST `/documents/{doc_id}/toggle-visibility` | manage router `toggle_visibility` |
| FolderView | `deleteDoc` | DELETE `/documents/{doc_id}` | manage router `delete_doc`（软删除） |
| FolderView | `createTag` | POST `/tags` | manage router `add_tag` |
| FolderView | `getAllTags` | GET `/tags` | manage router `list_tags`（无用户上下文） |
| FolderView | `deleteTag` | DELETE `/tags/{tag_id}` | manage router `remove_tag` |
| FolderView | `toggleTagPin` | POST `/tags/{tag_id}/pin` | manage router `toggle_tag_pin` |
| FolderView | `addTagToDocument` | POST `/documents/{doc_id}/tags/{tag_id}` | manage router `add_document_tag` |
| FolderView | `removeTagFromDocument` | DELETE `/documents/{doc_id}/tags/{tag_id}` | manage router `remove_document_tag` |
| SquareView | `getSquareDocs` | GET `/square` | manage router `get_square` |
| SquareView | `getSquareFolders` | GET `/square/folders` | manage router `square_folders` |
| SquareView / FavoriteView | `getSquareFolderDocs` | GET `/square/folders/{folder_id}/docs` | manage router `get_square_folder_docs`（无用户上下文） |
| SquareView / FavoriteView | `toggleFavDoc` | POST `/favorites/doc/{doc_id}` | manage router `fav_doc` |
| SquareView / FavoriteView | `toggleFavFolder` | POST `/favorites/folder/{folder_id}` | manage router `fav_folder` |
| FavoriteView | `getMyFavorites` | GET `/favorites` | manage router `my_favorites` |
| UserProfileView | `getUserPublicDocs` | GET `/users/{author_id}/docs` | manage router `user_profile`（路径参数是目标作者，无用户上下文） |
| KnowledgePointView | `getKnowledgePointStatistics` | GET `/mistakes/knowledge-points` | mistake router `list_knowledge_point_statistics` |
| ReviewRecommendationView | `getReviewRecommendations` | GET `/mistakes/recommendations` | mistake router `list_review_recommendations` |
| ReviewRecommendationView | `completeMistakeReview` | POST `/mistakes/{id}/review` | mistake router `complete_mistake_review` |
| LearningAnalyticsView | `getLearningOverview` | GET `/mistakes/analytics/overview` | mistake router `learning_analytics_overview` |
| LearningAnalyticsView | `getLearningTrends` | GET `/mistakes/analytics/trends` | mistake router `learning_analytics_trends` |
| MistakeView（fetch） | 直接 `fetch` | GET `/mistakes?user_id=…[&status=…]` | mistake router `list_mistakes` |
| MistakeView（fetch） | 直接 `fetch` | POST `/mistakes?user_id=…` | mistake router `create_mistake` |
| MistakeView（fetch） | 直接 `fetch` | PUT `/mistakes/{id}?user_id=…` | mistake router `update_mistake` |
| MistakeView（fetch） | 直接 `fetch` | DELETE `/mistakes/{id}?user_id=…` | mistake router `delete_mistake` |
| MistakeView（fetch） | 直接 `fetch` | PATCH `/mistakes/{id}/status?user_id=…` | mistake router `update_mistake_status` |
| MistakeView（fetch） | 直接 `fetch` | POST `/mistakes/{id}/review?user_id=…` | mistake router `complete_mistake_review` |

**前端已封装但当前组件未调用**：`restoreDoc`、`permanentDeleteDoc`、`getDocumentsByTag`。后端存在但前端没有页面调用的端点还有 `GET /documents/filter`、`PUT /documents/{doc_id}/meta`。因此“恢复/彻底删除/按标签查文档/元数据编辑”目前是**后端能力**，不是当前前端可见功能。

### 3.3 前端用户上下文与响应处理

- `api.ts` 定义 `MockUser{id,name,avatar}`，允许名单仅 `u_zhangsan`/`u_lisi`，默认张三；`getCurrentUser()` 从 `localStorage.currentUser` 读取并校验，非法值回退默认用户。
- `App.tsx::handleSwitchUser` 写 localStorage 后执行 `window.location.reload()`，全页刷新以重新读取用户。
- 传递方式：绝大多数方法用 Axios `params: { user_id }`；上传/URL 用 URL 拼接；MistakeView 用 `URLSearchParams` 或字符串拼接。
- `api.ts` **没有 Axios 拦截器、没有统一响应包装、没有 `detail` 解析**；组件各自 `try/catch`/`console.error`/`alert` 或页面内错误状态。
- `MistakeView` 检查 `response.ok`；但 mistake Router 的业务失败常以 HTTP 200 + `{"message": ...}` 返回，前端可能误报成功，直到刷新列表才发现数据未变。这是已确认的前后端契约不一致（见第 14 节）。

---

## 4. 后端 API 结构

### 4.1 应用入口与路由注册

| 步骤 | 位置 | 作用 |
|---|---|---|
| 创建 App | `backend/main.py:9` | `FastAPI(title="Personal Knowledge Base")` |
| CORS | `main.py:11-17` | 开发配置，`allow_origins=["*"]` |
| 静态目录 | `main.py:20,22` | 创建 `uploads/` 并挂载 `/uploads` |
| 建表 | `main.py:24` → `shared/db.py::init_db` | `create_all` + 初始化两个模拟用户 |
| 汇总路由 | `main.py:25` | `include_router(api_router, prefix="/api/v1")` |
| 健康检查 | `main.py:27-29` | `GET /health`，不在 `/api/v1` 下 |
| 路由汇总 | `api/router.py:22-28` | 注册 mistake → ingest → retrieve → agent → manage；无任何业务实现 |

当前共有 **45 个 `/api/v1` 业务端点**，另有 `GET /health` 和 `/uploads` 静态挂载。全部接口**没有声明 `response_model`**，返回裸 `dict`/`list`/ORM 对象；应用**没有全局异常处理器**，错误在各 Router/Service 内局部处理。

### 4.2 端点清单

#### ingest（2）

| 方法 | 路径 | 处理函数 | 委托 | 用户上下文 |
|---|---|---|---|---|
| POST | `/api/v1/documents/upload` | `upload_document` | `ingest_service.ingest_upload_file` | 是 |
| POST | `/api/v1/documents/url` | `ingest_url` | `ingest_service.ingest_web_url` | 是 |

#### retrieve（1）

| 方法 | 路径 | 处理函数 | 委托 | 用户上下文 |
|---|---|---|---|---|
| GET | `/api/v1/search` | `search_docs` | `retrieve.service.search.search` | 是 |

#### agent（1）

| 方法 | 路径 | 处理函数 | 委托 | 用户上下文 |
|---|---|---|---|---|
| POST | `/api/v1/agent/ask` | `agent_chat_endpoint` | `agent_service.agent_chat`，检索由 `retrieve_adapter` 注入 | 是 |

#### manage（31）

| 方法 | 路径 | 处理函数 | 委托 | 用户上下文 |
|---|---|---|---|---|
| GET | `/api/v1/tags` | `list_tags` | `tag_service.get_all_tags` | 无 |
| POST | `/api/v1/tags` | `add_tag` | `tag_service.create_tag` | 是 |
| DELETE | `/api/v1/tags/{tag_id}` | `remove_tag` | `tag_service.delete_tag` | 是 |
| POST | `/api/v1/tags/{tag_id}/pin` | `toggle_tag_pin` | `tag_service.pin_tag` | 有依赖但逻辑不使用 |
| POST | `/api/v1/documents/{doc_id}/tags/{tag_id}` | `add_document_tag` | `tag_service.add_tag_to_doc` | 是 |
| DELETE | `/api/v1/documents/{doc_id}/tags/{tag_id}` | `remove_document_tag` | `tag_service.remove_tag_from_doc` | 是 |
| GET | `/api/v1/tags/{tag_name}/documents` | `get_tag_documents` | `tag_service.list_documents_by_tag` | 是 |
| GET | `/api/v1/documents/filter` | `filter_documents` | `document_service.list_documents` | 是 |
| PUT | `/api/v1/documents/{doc_id}/meta` | `update_doc_meta` | `document_service.update_document_meta` | 是 |
| GET | `/api/v1/folders` | `list_folders` | `folder_service.get_all_folders` | 是 |
| POST | `/api/v1/folders` | `add_folder` | `folder_service.create_folder` | 是 |
| PUT | `/api/v1/folders/{folder_id}/name` | `rename_existing_folder` | `folder_service.rename_folder` | 是 |
| DELETE | `/api/v1/folders/{folder_id}` | `delete_existing_folder` | `folder_service.delete_folder` | 是 |
| GET | `/api/v1/folders/{folder_id}/documents` | `list_folder_docs` | `folder_service.get_documents_in_folder` | 是 |
| POST | `/api/v1/folders/{folder_id}/documents/{doc_id}` | `move_doc` | `folder_service.add_doc_to_folder` | 是 |
| DELETE | `/api/v1/folders/{folder_id}/documents/{doc_id}` | `remove_from_folder` | `folder_service.remove_doc_from_folder` | 是 |
| POST | `/api/v1/folders/{folder_id}/toggle-public` | `toggle_folder_visibility` | `folder_service.toggle_folder_public` | 是 |
| GET | `/api/v1/documents/all` | `list_all_docs` | `folder_service.get_all_documents` | 是 |
| GET | `/api/v1/documents/uncategorized` | `list_uncategorized` | `folder_service.get_uncategorized_documents` | 是 |
| GET | `/api/v1/documents/{doc_id}/content` | `get_document_content` | **Router 直接查 Document + chunks** | 是 |
| POST | `/api/v1/documents/{doc_id}/toggle-visibility` | `toggle_visibility` | `folder_service.toggle_doc_visibility` | 是 |
| DELETE | `/api/v1/documents/{doc_id}` | `delete_doc` | `document_service.delete_document`（软删） | 是 |
| POST | `/api/v1/documents/{doc_id}/restore` | `restore_doc` | `document_service.restore_document` | 是 |
| DELETE | `/api/v1/documents/{doc_id}/permanent` | `permanent_delete_doc` | `document_service.permanent_delete_document` | 是 |
| GET | `/api/v1/square` | `get_square` | `folder_service.get_public_documents` | 是 |
| GET | `/api/v1/square/folders` | `square_folders` | `folder_service.get_public_folders` | 是 |
| GET | `/api/v1/square/folders/{folder_id}/docs` | `get_square_folder_docs` | `folder_service.get_public_docs_in_folder` | 无 |
| GET | `/api/v1/users/{author_id}/docs` | `user_profile` | `folder_service.get_user_public_docs` | 无 |
| POST | `/api/v1/favorites/doc/{doc_id}` | `fav_doc` | `folder_service.toggle_favorite_doc` | 是 |
| POST | `/api/v1/favorites/folder/{folder_id}` | `fav_folder` | `folder_service.toggle_favorite_folder` | 是 |
| GET | `/api/v1/favorites` | `my_favorites` | `folder_service.get_my_favorites` | 是 |

#### mistake（10，Router 自带 `prefix="/mistakes"`）

| 方法 | 路径 | 处理函数 | 委托 | 用户上下文 |
|---|---|---|---|---|
| POST | `/api/v1/mistakes` | `create_mistake` | **Router 直接 ORM** | 是 |
| GET | `/api/v1/mistakes` | `list_mistakes` | **Router 直接 ORM** | 是 |
| PUT | `/api/v1/mistakes/{id}` | `update_mistake` | **Router 直接 ORM** | 是 |
| DELETE | `/api/v1/mistakes/{id}` | `delete_mistake` | **Router 直接 ORM** | 是 |
| PATCH | `/api/v1/mistakes/{id}/status` | `update_mistake_status` | **Router 直接 ORM** | 是 |
| POST | `/api/v1/mistakes/{id}/review` | `complete_mistake_review` | **Router 直接 ORM** | 是 |
| GET | `/api/v1/mistakes/knowledge-points` | `list_knowledge_point_statistics` | `knowledge_point_service` | 是 |
| GET | `/api/v1/mistakes/recommendations` | `list_review_recommendations` | `recommendation_service` | 是 |
| GET | `/api/v1/mistakes/analytics/overview` | `learning_analytics_overview` | `analytics_service` | 是 |
| GET | `/api/v1/mistakes/analytics/trends` | `learning_analytics_trends` | `analytics_service` | 是 |

### 4.3 请求模型、依赖与异常

- 请求 Pydantic 模型定义在各自 Router 文件内部，如 `URLCreate`、`AskRequest`、`TagCreate`、`DocumentUpdate`、`FolderCreate`、`MistakeCreate` 等；`DocumentUpdate` 声明了 `content` 字段，但 Service 白名单只接受 `title`/`is_public`，传 `content` 会返回 400。
- `get_current_user` 用 `Query(...)` 要求 `user_id`：缺失 422、格式错误 400、用户不存在 404。
- 不要求用户上下文的端点：`GET /tags`、`GET /square/folders/{folder_id}/docs`、`GET /users/{author_id}/docs`、`GET /health`、静态 `/uploads`。
- 无全局异常处理；Service 层抛 `ValueError`/`IngestError`/`RuntimeError`，Router 局部映射为 HTTPException；mistake CRUD 多用 HTTP 200 + `{"message": ...}` 表达业务失败，风格与其余模块不同。

---

## 5. 业务模块职责

当前 `backend/modules/` 下实际只有五个业务模块：`ingest`、`retrieve`、`agent`、`manage`、`mistake`。不能把它们统一描述为 Controller/Service/Repository 三层：只有 ingest/retrieve 具备不完整三层形态，manage 是 Controller-Service，mistake 是 Router 内联 CRUD + Service 分析，agent 是 Controller-Service-Tools。

### 5.1 职责总表

| 模块 | 解决的业务问题 | 用户操作入口 | 对外能力 | 依赖 | 读写数据 | 外部服务 | 不属于本模块 |
|---|---|---|---|---|---|---|---|
| ingest | 把文件/URL 变成可检索文档与向量分块 | 上传、URL 收录 | `ingest_upload_file`、`ingest_web_url` | shared.embedding/db/user_context | `documents`、`chunks`、文件系统 | DashScope、目标网页 | 元数据修改、生命周期、检索、问答 |
| retrieve | 在可见范围内做混合检索 | `GET /search`；Agent 各轮检索 | `search`、`chunk_repo.search_by_keywords` | shared.visibility/embedding；ingest.Chunk | 只读 `chunks`/`documents` | DashScope Embedding | 身份判断、生成答案、文档管理 |
| agent | 组织改写、多轮检索、结果筛选、带引用回答 | `POST /agent/ask` | `agent_chat` | retrieve.service、shared.llm | 不直接碰库 | DeepSeek | 检索算法、SQL、可见性规则 |
| manage | 文档生命周期、文件夹、标签、广场、收藏 | 资料库/文件夹/标签/广场/收藏页面 | 3 个 service 的公开函数 | ingest 模型、shared.visibility/db | documents/chunks/folders/tags/favorites 等 + 本地文件 | 无 | 解析、Embedding、检索、问答 |
| mistake | 错题、复习、知识点统计、推荐、学习分析 | 错题/知识点/建议/统计页面 | Router CRUD + 3 个 service | shared.db/user_context；ingest.User | `mistakes`、`mistake_review_records` | 无 | 文档、检索、Embedding、LLM |

### 5.2 ingest：资料收录

1. **业务问题**：把本地文件或网页 URL 转成带 1024 维向量的文档分块，并保证失败时不留可检索半成品。
2. **进入操作**：`POST /documents/upload`、`POST /documents/url`。
3. **对外能力**：`ingest_upload_file`、`ingest_web_url`；`document_repo.save_document` 是仓库层唯一在生产链路被调用的函数；`reindex_document` 无 HTTP 入口，仅测试调用。
4. **内部流程**：文件名收敛与越界校验 → `.ingest_tmp` 暂存 → 解析 → 空内容判定 → `split_markdown` 切分 → 逐块 Embedding → `shutil.move` 到 `uploads/` → 单事务保存 Document/Chunk。
5. **调用关系**：只经 shared 调用 Embedding、DB Session、用户上下文，不调用其他业务模块服务。
6. **数据读写**：写 `documents`、`chunks` 和本地文件；URL 收录只保存 `source_url` 字符串，不把网页正文写成文件。
7. **外部服务**：DashScope Embedding；URL 抓取用 httpx；PDF/DOCX 用 pypdf/python-docx 本地解析。
8. **不属于本模块**：文档元数据修改、软删/恢复/彻底删除在 manage；供应商请求实现在 shared。
9. **边界**：入库失败走 `IngestError` → Router HTTPException；清理失败只记录日志，不引入新清单。彻底删除的 `.orphan_cleanup.json` 属于 manage 的另一套补偿机制。

### 5.3 retrieve：知识检索

1. **业务问题**：在“未删除 且（本人或公开）”范围内，从分块中找出与查询最相关的内容。
2. **进入操作**：`GET /search`（后端存在；当前前端无独立检索页）；Agent 的所有检索轮次。
3. **对外能力**：`search(db, query, user_id, top_k)` 与 `chunk_repo.search_by_keywords`。
4. **内部流程**：`require_user_id` fail-closed → jieba 分词 → 关键词 LIKE 检索 → 查询向量化 → SQL 筛可见且非空的 embedding → Python 余弦相似度 → top_k*3 候选 → id 回查再次叠加可见条件 → `0.7×语义 + 0.3×关键词` 混合排序 → top_k。
5. **调用关系**：直接 import ingest 的 `Chunk`；复用 shared.visibility 与 shared.embedding；不写库。
6. **数据读写**：只读 `chunks`，通过 relationship 检查 `documents` 可见性。
7. **外部服务**：Embedding；失败时 `print` 并降级为纯关键词检索。
8. **不属于本模块**：不定义可见性规则（规则在 shared），不调 LLM，不管理文档。
9. **边界**：repository 只有关键词 SQL，语义候选查询仍写在 service，属于不完整 Repository 形态。

### 5.4 agent：智能问答

1. **业务问题**：把用户问题转化为有来源依据的回答，减少幻觉和无依据生成。
2. **进入操作**：`POST /agent/ask`。
3. **对外能力**：`agent_chat(question, top_k, retrieve_func)`。
4. **内部流程**：查询改写 → 原始/改写问题多路检索 → 合并去重与阈值 0.35 过滤 → 充分性阈值 0.5 → 不足时 `refine_query` 再检索一轮（最多 2 轮、步骤上限 8）→ QA 生成 → 拒答检测与 sources 构造。
5. **调用关系**：Router 直接 import `retrieve.service.search` 并构造适配器；Service 侧只调用本模块 tools 与 `shared.llm`。
6. **数据读写**：完全不直接访问数据库；DB Session 只在 Router 的适配器闭包里。
7. **外部服务**：DeepSeek 三次调用——改写、二次检索词、生成回答。
8. **不属于本模块**：检索算法、SQL、可见性规则、Embedding 实现。
9. **边界**：这是业务模块中唯一“API 层做跨模块编排”的显式例子，见第 7、14 节。

### 5.5 manage：资料管理

1. **业务问题**：文档元数据与生命周期、文件夹、标签、公开浏览、收藏。
2. **进入操作**：资料库、文件夹、标签、广场、作者主页、收藏页面。
3. **对外能力**：`document_service`（列表/元数据/删除生命周期）、`folder_service`（文件夹/广场/收藏/文档公开切换）、`tag_service`（标签）。
4. **内部流程**：Router 适配 + Service 规则；Service 直接使用 SQLAlchemy Session，无 Repository；正文读取是 Router 直接 ORM 的例外。
5. **调用关系**：直接 import ingest 定义的 `Document/Chunk/FavoriteDocument/User`；复用 shared.visibility；`document_service` 对可见性符号做 re-export 兼容。
6. **数据读写**：`documents`、`chunks`、`favorite_documents`、`folders`、`document_folders`、`favorite_folders`、`tags`、`document_tags`；还会读写 `uploads/.orphan_cleanup.json`。
7. **外部服务**：无；只有本地文件 I/O。
8. **不属于本模块**：解析、切分、Embedding、检索、LLM。
9. **边界**：文档软删除只改状态位；文件夹删除是物理删除，只清关联不删文档。两者不能混写。

### 5.6 mistake：错题与学习管理

1. **业务问题**：错题沉淀、复习状态与历史、薄弱知识点分析、规则化推荐、学习趋势。
2. **进入操作**：错题管理、薄弱知识点、智能复习建议、学习数据统计四个页面。
3. **对外能力**：Router 内联 6 个 CRUD/复习接口；3 个 Service 提供统计、推荐、分析。
4. **内部流程**：查当前用户数据 → 按状态/知识点/时间计算 → 返回；完成复习时更新错题与插入复习记录同事务。
5. **调用关系**：`recommendation_service` 和 `analytics_service` 复用 `knowledge_point_service`；不调用其他业务模块服务；Controller 只 import ingest 的 `User` 类型。
6. **数据读写**：只读写 `mistakes`、`mistake_review_records`。
7. **外部服务**：无；推荐是纯 Python 打分，不是 AI 模型。
8. **不属于本模块**：文档、文件夹、标签、广场、收藏、检索、Embedding、LLM。
9. **边界**：CRUD 无独立 Service/Repository；错误响应风格与其他模块不一致；知识点只是文本字段，没有独立表。

---

## 6. shared 共享能力层

### 6.1 共享能力清单

| 能力 | 文件 | 使用者 | 为什么共享 | 重复实现的后果 |
|---|---|---|---|---|
| 配置 | `shared/config.py` | db、embedding、llm、测试 | 统一读取 `backend/.env`，解析绝对路径 | 各模块各自读环境变量，路径与密钥口径漂移 |
| DB Session / 建表 | `shared/db.py` | 所有 Router、user_context、迁移/脚本 | 单 Engine、单 Session 生命周期、`init_db` 统一建表 | 多 Session 策略、连接参数不一致 |
| 模拟用户 | `shared/user_context.py` | 所有需要身份的 Router | 统一 Query 校验、格式与存在性检查 | 各接口自行解析 `user_id`，出现默认身份或越权 |
| 文档可见性 | `shared/document_visibility.py` | retrieve、manage、正文读取 | “未删除且本人或公开”必须只有一个定义 | 检索/广场/收藏/正文各自实现，逐渐分叉 |
| Embedding | `shared/embedding.py` | ingest、retrieve、reindex、backfill | 供应商协议、1024 维校验只实现一次 | 入库和检索向量口径不同，无法互检 |
| LLM | `shared/llm.py` | agent 的改写/精炼/QA | DeepSeek 请求与响应解析集中 | prompt 与错误处理散落，难统一降级 |

### 6.2 `get_embedding()` 的实际调用核实

**供应商 HTTP 请求的唯一实现**是 `shared/embedding.py::get_embedding()`：它从 `shared/config.py` 读取 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL`，拼接 DashScope 兼容端点，强制 `dimension=1024`，校验返回向量长度与数值合法（拒绝 NaN/Inf），无重试、无缓存。完整 Base URL 默认值定义在 `shared/config.py`（`https://dashscope.aliyuncs.com/compatible-mode/v1`），请求路径片段在 `shared/embedding.py` 拼接；两者都在 shared 层。

**适配层**是 `modules/ingest/service/embedding_service.py::generate_chunk_embeddings()`：它逐块调用 `get_embedding()`、校验 1024 维、把向量 `json.dumps` 写入 `chunk.embedding`，自身不实现任何供应商 HTTP 请求。检索侧 `retrieve/search.py` 也直接调用同一个 `get_embedding()`。因此“实现在 shared、编排在 ingest、检索直接复用”是准确分工。

| 流程 | 调用链 | 失败语义 |
|---|---|---|
| 文件上传 | `ingest_upload_file` → `_embed_or_fail` → `generate_chunk_embeddings` → `get_embedding` | 任一分块失败即整次收录失败；无降级 |
| URL 收录 | `ingest_web_url` → `_embed_or_fail` → 同上 | 同上；仅回滚 DB，无本地文件补偿 |
| 检索 | `retrieve.search` → `get_embedding(query)` | 失败则 `semantic_scores={}`，降级为关键词检索 |
| reindex | `reindex_service.reindex_document` → 同上 | 无 HTTP 入口，仅测试直接调用 |
| backfill | `backfill_embeddings.py` → 同上 | 命令行脚本，非 Web 启动流程 |

测试 `test_ingest_flow.py::test_shared_embedding_is_single_implementation` 断言 ingest 侧的 `embedding_service`（而非 `ingest_service` 本身）与 retrieve 的 `search` 模块引用的 `get_embedding` 与 shared 中的是同一函数对象；`test_no_duplicate_vendor_request_implementation` 断言请求路径 marker `embeddings/text-embedding/text-embedding` 只出现在 `shared/embedding.py`（完整 Base URL 仍配置在 `shared/config.py`，测试断言的是请求路径片段而非完整 URL）。因此“Embedding 供应商实现应放在共享位置”在本项目中**已实现**。

### 6.3 shared 是否承担了不应承担的业务职责

- `document_visibility.py` 是纯规则与 SQLAlchemy 条件构造，不含业务流程编排，属于合理共享。
- `db.py` 的 `init_db()` 显式 import 三个模块的 domain models 以建表，这使 shared 反向依赖业务模块；是技术性反向依赖，不是业务职责下沉。
- `document_visibility.py` import ingest 的 `Document` 模型，`user_context.py` import ingest 的 `User` 模型（用于校验用户是否存在），二者都与 ingest 依赖 shared 形成**包级双向耦合**；文件级未发现循环导入，但模块边界不纯净，见第 14、15 节。

---

## 7. 模块依赖关系

### 7.1 依赖图

实线表示实际运行时调用或直接 import；虚线表示数据模型/共享能力依赖，不代表业务流程调用。

```mermaid
flowchart LR
    subgraph BIZ["业务模块"]
        ING["ingest"]
        RET["retrieve"]
        AG["agent"]
        MGT["manage"]
        MIS["mistake"]
    end

    subgraph SH["shared"]
        SDB["db / config"]
        SUC["user_context"]
        SVI["document_visibility"]
        SEM["embedding"]
        SLL["llm"]
    end

    subgraph DATA["数据模型归属"]
        DIMG["ingest.domain<br/>User / Document / Chunk / FavoriteDocument"]
        DMGT["manage.domain<br/>Folder / Tag / 关联表"]
        DMIS["mistake.domain<br/>Mistake / ReviewRecord"]
    end

    AG -->|"Router 构造适配器并调用 search"| RET
    RET -.->|"直接 import Chunk"| DIMG
    MGT -.->|"直接读写 Document/Chunk/FavoriteDocument/User"| DIMG
    MGT -.-> DMGT
    MIS -.->|"仅 User 类型"| DIMG
    MIS -.-> DMIS
    ING -.-> DIMG
    ING -.->|"兼容重导出"| DMIS

    ING -.-> SEM
    ING -.-> SDB
    ING -.-> SUC
    RET -.-> SEM
    RET -.-> SVI
    RET -.-> SDB
    RET -.-> SUC
    AG -.-> SLL
    AG -.-> SUC
    MGT -.-> SVI
    MGT -.-> SDB
    MGT -.-> SUC
    MIS -.-> SDB
    MIS -.-> SUC

    SDB -.->|"create_all 导入全部 models"| DIMG
    SDB -.-> DMGT
    SDB -.-> DMIS
    SVI -.->|"import Document"| DIMG
    SUC -.->|"import User 校验存在性"| DIMG
```

### 7.2 直接依赖与间接依赖

- **直接业务调用**：只有 `agent → retrieve`（Router 的 `retrieve_adapter`）一处。其他模块之间主要是数据模型/表依赖，不是服务级业务调用。
- **间接依赖**：Agent 经 retrieve 间接依赖 shared.embedding、shared.visibility 和 ingest.Chunk；manage/mistake 经 ingest 模型间接依赖 ingest 的表定义。
- **shared 使用者**：见第 6.1 节；所有业务模块都使用 shared，但使用面不同。
- **跨业务模块操作内部数据**：
  - manage 永久删除时直接删 `Chunk`、`FavoriteDocument`、`DocumentFolder`、`DocumentTag`、`Document`（`document_service.py`）。
  - retrieve 直接 `db.query(Chunk)`（`search.py`、`chunk_repo.py`）。
  - mistake Controller 仅用 `User` 类型，不读写 ingest 业务表。

### 7.3 循环依赖检查

- 静态 AST 扫描未发现**文件级 Python 循环导入**。
- 包级存在双向耦合：`modules.ingest → shared`（embedding/db/user_context）与 `shared → modules.ingest`（document_visibility 导入 Document、user_context 导入 User、db 导入全部 models）；`manage/mistake → shared` 与 `shared.db → manage/mistake.domain` 同理。
- 这不是运行时死循环，但意味着 shared 不是完全独立的基础设施层；若把模型迁移到独立包，耦合会显著收敛。
- 没有发现“两个模块互相调用对方 service”的循环业务依赖。

---

## 8. 数据模型与持久化

### 8.1 表清单

实际 SQLite 中共 11 张业务表：

| 表 | 定义位置 | 用途 |
|---|---|---|
| `users` | `ingest/domain/models.py` | 模拟用户 id / nickname / avatar |
| `documents` | `ingest/domain/models.py` | 文档元数据、来源、公开状态、软删除标记、owner |
| `chunks` | `ingest/domain/models.py` | 分块正文 `content` 与向量 JSON `embedding` |
| `favorite_documents` | `ingest/domain/models.py` | 用户-文档收藏关系（联合主键） |
| `folders` | `manage/domain/models.py` | 文件夹与公开状态 |
| `document_folders` | `manage/domain/models.py` | 文档-文件夹关系（联合主键） |
| `favorite_folders` | `manage/domain/models.py` | 用户-文件夹收藏关系（联合主键） |
| `tags` | `manage/domain/models.py` | 全局标签、pinned、creator_id |
| `document_tags` | `manage/domain/models.py` | 文档-标签关系（联合主键） |
| `mistakes` | `mistake/domain/models.py` | 错题内容、知识点文本、状态、次数、最近复习时间 |
| `mistake_review_records` | `mistake/domain/models.py` | 每次完成复习生成的记录 |

`ingest/domain/models.py` 对 `Mistake`/`MistakeReviewRecord` 的 import 是兼容重导出，二者是同一 ORM 类对象，不产生第二套表。

### 8.2 关系图

```mermaid
erDiagram
    USERS ||--o{ DOCUMENTS : owns
    USERS ||--o{ FOLDERS : owns
    USERS ||--o{ MISTAKES : records
    USERS ||--o{ FAVORITE_DOCUMENTS : favorites
    DOCUMENTS ||--o{ FAVORITE_DOCUMENTS : saved
    USERS ||--o{ FAVORITE_FOLDERS : favorites
    FOLDERS ||--o{ FAVORITE_FOLDERS : saved
    DOCUMENTS ||--o{ CHUNKS : contains
    DOCUMENTS ||--o{ DOCUMENT_FOLDERS : assigned
    FOLDERS ||--o{ DOCUMENT_FOLDERS : contains
    DOCUMENTS ||--o{ DOCUMENT_TAGS : tagged
    TAGS ||--o{ DOCUMENT_TAGS : labels
    MISTAKES ||--o{ MISTAKE_REVIEW_RECORDS : "has history"
    USERS ||--o{ MISTAKE_REVIEW_RECORDS : "owns records"
```

### 8.3 ORM cascade 与真实 DDL 的差异

- ORM 中 `Document.chunks` 和 `Mistake.review_records` 声明 `cascade="all, delete-orphan"`；这是 **SQLAlchemy 会话层**行为，在通过 ORM 删除父对象时生效。
- 直接读取 `backend/pkb.db` 的 `sqlite_master` 与 `PRAGMA foreign_key_list()`：所有外键均为 `NO ACTION`，**没有任何 `ON DELETE CASCADE`**。
- SQLite 连接未设置 `PRAGMA foreign_keys=ON`，默认不强制外键约束。
- 因此永久删除文档时，`document_service.py` 必须手写删除 `Chunk`、`DocumentFolder`、`FavoriteDocument`、`DocumentTag`，再删 `Document`；文件夹删除也要手写清 `document_folders`/`favorite_folders`。
- `tags.creator_id` 在模型里有 FK 定义，但真实库由裸 `ALTER TABLE` 迁移添加列，**没有外键约束**。
- 结论：不能把 ORM cascade 写成数据库级联；级联一致性目前依赖应用代码。

### 8.4 数据分类与落点

| 类别 | 存储位置 | 说明 |
|---|---|---|
| 业务数据 | `backend/pkb.db` | 用户、文档、文件夹、标签、收藏、错题、复习记录等 |
| 原始文件 | `backend/uploads/{uuid}_{安全文件名}` | 文件本体；通过 `/uploads` 静态访问；URL 收录不落原始网页文件 |
| 暂存文件 | `.ingest_tmp/` | 收录过程中生成，成功后 move 到 uploads，失败由 finally 清理 |
| 文本分块 | `chunks.content` TEXT | 每块约 500 字符，正文接口把同文档 chunks 拼接返回 |
| 向量 | `chunks.embedding` TEXT | 1024 维浮点数组的 JSON 字符串；Python 端 `json.loads` 后算余弦相似度 |
| 删除补偿清单 | `uploads/.orphan_cleanup.json` | 彻底删除前 write-ahead 登记，pending/confirmed 两阶段；不是归档目录 |
| 外部模型请求/响应 | 仅内存 | prompt、embedding 数组、answer 文本不落库，无审计表或缓存表 |

根目录 `pkb.db` 是 0 字节空文件，代码实际使用的是 `backend/pkb.db`（由 `shared/config.py` 解析相对路径得到）。

### 8.5 SQLite 配置

- `DATABASE_URL` 默认 `sqlite:///./pkb.db`，被解析为 `backend/pkb.db` 绝对路径。
- 引擎使用 `connect_args={"check_same_thread": False}`（仅 SQLite），Session 为 `autoflush=False, autocommit=False`。
- `init_db()` 通过 `Base.metadata.create_all` 建表，并在 users 为空时插入两个演示用户。
- 未配置 WAL、外键强制、连接池调优或 `pool_pre_ping`。

---

## 9. 核心业务数据流

### 9.1 流程 A：文档上传与入库

`前端入口 → API → 业务 → shared → 数据层/FS → 返回结果`

```mermaid
sequenceDiagram
    participant U as 用户
    participant FE as UploadPanel / api.ts
    participant API as ingest Router
    participant SVC as ingest_service
    participant P as 解析/切分
    participant EMB as shared.embedding
    participant FS as .ingest_tmp / uploads
    participant DB as SQLite

    U->>FE: 选择文件，可带 is_public
    FE->>API: POST /documents/upload?user_id=...&is_public=...
    API->>SVC: ingest_upload_file(bytes, filename, user_id, ...)
    SVC->>FS: 安全文件名校验后写入 .ingest_tmp
    SVC->>P: 解析 PDF/DOCX/文本/占位
    P-->>SVC: 文本与 source_type
    SVC->>P: split_markdown 约500字分块
    SVC->>EMB: 逐块 get_embedding 1024维
    EMB-->>SVC: 向量（任一失败整体失败）
    SVC->>FS: shutil.move 到 uploads/
    SVC->>DB: 单事务保存 Document + Chunks
    DB-->>SVC: 提交成功
    SVC-->>API: {id, title, chunks_count}
    API-->>FE: JSON 响应
    Note over SVC,FS: 未提交则按 committed/moved 删除正式或临时文件；清理失败仅记日志
```

关键事实：

- 暂存时不创建 Document；空文本类内容直接失败。
- 图片/视频/未知文件生成占位文本，且**占位文本会进入 Embedding 并持久化、可被检索命中**（与 README 旧表述不同，本次同步修正）。
- 单事务在 `document_repo.save_document` 提交；提交前失败 `db.rollback()`；`finally` 做文件补偿，`_safe_remove` 只记日志不抛错。
- 限制：若在 `shutil.move` 之后、DB commit 之前进程崩溃，uploads 中可能残留无 Document 的文件；上传链路没有 `.orphan_cleanup.json` 那样的持久化重试清单。
- URL 收录链路相同但无临时文件：`_validate_http_url` → httpx 抓取 → BeautifulSoup 提取 → 切分 → Embedding → 单事务；`source_url` 保留用户提交原值。

### 9.2 流程 B：RAG 检索与问答

```mermaid
sequenceDiagram
    participant U as 用户
    participant FE as ChatArea / api.ts
    participant API as agent Router
    participant AD as retrieve_adapter
    participant AG as agent_service
    participant RET as retrieve.search
    participant VIS as shared.document_visibility
    participant EMB as shared.embedding
    participant DB as SQLite
    participant LLM as DeepSeek via shared.llm

    U->>FE: 输入问题
    FE->>API: POST /agent/ask?user_id=...
    API->>AD: 构造闭包，注入 db 与 current_user.id
    API->>AG: agent_chat(question, top_k, retrieve_func)
    AG->>LLM: rewrite_query 查询改写（失败回退原问题）
    AG->>AD: 原始问题 + 改写问题分别检索
    AD->>RET: search(db, q, user_id, top_k)
    RET->>VIS: require_user_id + visible_document_condition
    RET->>DB: 关键词 LIKE 与语义候选查询
    RET->>EMB: 查询向量化（失败降级关键词）
    RET-->>AD: 0.7语义 + 0.3关键词 排序结果
    AD-->>AG: 检索结果
    AG->>AG: merge_results 阈值0.35，is_sufficient 阈值0.5
    alt 结果不足
        AG->>LLM: refine_query 生成二次检索词
        AG->>AD: 第二轮检索并重新合并
    end
    alt 仍不足
        AG-->>API: 兜底回答 + 空 sources
    else 结果充分
        AG->>AG: remove_internal_fields 去内部字段
        AG->>LLM: qa_tool.generate_answer 带编号上下文（基于 clean_chunks）
        LLM-->>AG: 回答文本
        AG->>AG: 拒答检测 + build_sources（基于 clean_chunks）
        AG-->>API: answer / sources / rewritten_query / steps
    end
    API-->>FE: JSON 响应
```

关键事实：

- 前端没有 `/search` 页面；后端 `GET /search` 由 Agent 适配器间接调用。
- 所有检索轮次（原始/改写/二次）共用同一个 `retrieve_adapter`，因此同一 `user_id` 与可见性规则不可绕过。
- 可见性条件恒为 `is_deleted == False AND (owner_id == user_id OR is_public == True)`，关键词与语义主查、语义回查都叠加它。
- Embedding 失败在检索侧是**降级**，在入库侧是**整体失败**，同一共享函数的失败语义按场景不同。
- Agent 步骤上限 8、检索轮次上限 2；LLM 最多调用 3 次；推荐/统计模块不调用 LLM。

### 9.3 流程 C：文档管理与生命周期

```mermaid
flowchart TB
    A["前端 FolderView 操作"] --> B["manage Router"]
    B --> C1["PUT /documents/{id}/meta<br/>只改 title/is_public"]
    B --> C2["POST toggle-visibility<br/>只改 Document.is_public"]
    B --> C3["DELETE /documents/{id}<br/>软删除"]
    B --> C4["POST restore<br/>清 is_deleted/deleted_at"]
    B --> C5["DELETE permanent<br/>彻底删除"]
    C3 --> D["chunks/向量/关联/文件全部保留<br/>仅查询层过滤"]
    C5 --> E["retry_orphan_file_cleanup 自愈"]
    E --> F["write-ahead 登记 .orphan_cleanup.json"]
    F --> G["单事务删 Chunk/DocumentFolder/<br/>FavoriteDocument/DocumentTag/Document"]
    G --> H["确认清单并删除物理文件<br/>失败不回滚DB，留清单可重试"]
```

必须区分：

- **文档软删除**：只改 `documents.is_deleted` / `deleted_at`；chunks、向量、文件夹/标签/收藏关系、物理文件都保留；恢复后原样可用。
- **文件夹删除**：文件夹没有软删除。`delete_folder()` 物理删除 `folders` 记录并清 `document_folders` / `favorite_folders`，**不删除任何文档**，文档回到未分类。
- **彻底删除文档**：仅针对已软删除文档；write-ahead 清单登记失败则中止删除；DB 删除失败 rollback 并撤销清单；文件删除失败不回滚 DB，残留清单可幂等重试。
- **正文修改**：`PUT /meta` 不接受 `content`；`reindex_document` 没有 HTTP 入口；当前前端没有在线编辑正文流程。

### 9.4 流程 D：用户数据隔离

```mermaid
flowchart LR
    FE["前端 getCurrentUser()<br/>localStorage: u_zhangsan/u_lisi"] -->|"user_id 查询参数"| API["Router Depends(get_current_user)"]
    API --> V["validate_user_id_format<br/>正则 ^u_[A-Za-z0-9_]{1,64}$"]
    V --> Q["查 users 表<br/>缺失422 / 格式400 / 不存在404"]
    Q --> SVC["Service 使用 current_user.id"]
    SVC --> VIS["visible_document_condition<br/>fail-closed"]
    VIS --> R["未删除 且 (本人 或 公开)"]
```

| 场景 | 结果 |
|---|---|
| 本人私有文档 | 可查看、管理、检索、收藏 |
| 他人公开文档 | 可查看、检索、收藏；不可改元数据/打标签/加入自己的文件夹 |
| 他人私有文档 | 正文 404、检索不可见、广场不出现、收藏被拒、写入按 `id+user_id` 查不到 |
| 软删除文档 | 与“不可见”同等处理；彻底删除前仍保留数据 |
| 公开浏览接口 | `GET /tags`、`GET /square/folders/{id}/docs`、`GET /users/{id}/docs` 无当前用户上下文；只按资源公开状态查询 |
| 限制 | `user_id` 客户端可伪造，不是安全边界；生产需服务端认证授权 |

### 9.5 流程 E：文件夹、标签、收藏与广场

| 业务 | 创建/关联 | 谁可操作 | 可见性 | 删除影响 |
|---|---|---|---|---|
| 文件夹 | `folders` + `document_folders`；加入仅允许本人文档→本人文件夹 | 所有者 | 所有者看全部未删文档；非所有者仅公开文件夹内公开未删文档 | 物理删文件夹，清两类关联，不删文档 |
| 标签 | 全局 `tags`，`creator_id` 记录创建者；`document_tags` 关联本人文档 | 全局共享；仅创建者可删无关联标签 | 列表全局；按标签查文档复用 shared 可见性 | 文档彻底删除会清关联，标签恢复可删 |
| 收藏 | `favorite_documents` / `favorite_folders` 只建关系 | 当前模拟用户 | 文档用 shared 可见性；文件夹用 owner-or-public | 状态变化隐藏但保留关系；物理删除资源时清关系 |
| 广场 | 查公开未删文档/文件夹，排除公开文件夹内文档避免重复 | 浏览者 | 只按资源 `is_public`；两个详情接口无用户上下文 | 只读，不改变资源 |

作者主页 `GET /users/{author_id}/docs` 只返回目标作者的公开未删文档 `{id,title,source_type}`；不展示作者信息、公开文件夹、统计、收藏或正文预览。

### 9.6 流程 F：错题管理与复习

```mermaid
flowchart TB
    A["MistakeView / 建议页"] --> B["mistake Router 内联 CRUD"]
    B --> C["mistakes 表<br/>按 user_id 隔离"]
    C --> D["PATCH status<br/>只改状态"]
    C --> E["POST review<br/>状态+次数+时间+复习记录同事务"]
    E --> F["mistake_review_records 新增一条"]
    C --> G["knowledge_point_service<br/>文本拆分与统计"]
    G --> H["recommendation_service<br/>确定性打分"]
    C --> I["analytics_service<br/>概览与 UTC 趋势"]
```

- 创建默认 `pending`、`review_count=0`；编辑只覆盖五个内容字段；删除为物理删除，ORM 级联删复习记录。
- `PATCH /status` 不增加次数、不写复习记录；`POST /review` 同事务更新错题并插入一条记录。
- 知识点按 `, ， 、 ; ； \r\n` 拆分，仅为文本字段，无独立表；推荐是规则评分，不调用 AI。
- 推荐评分：基础分 pending +60 / reviewing +35；关联 weak 知识点时 `score += round(max_weak_rate * 20)`（`recommendation_service.py` 对最大薄弱率取整后再乘 20）；距上次复习 `days >= 7` 加 20、`3 <= days < 7` 加 10、`days is None` 且 reviewing 加 10；档位 high >= 60 / medium >= 35。精确口径见 `docs/mistake-business-rules.md`。
- 统计与推荐均按当前用户隔离；趋势固定 UTC 日/周分桶。

### 9.7 流程 G：其他实际存在的业务

- **health/check**：`GET /health` 返回 `{"status":"ok"}`，无 `/api/v1` 前缀。
- **静态文件**：`app.mount("/uploads", StaticFiles(...))`，前端按 `source_url` 直接渲染图片/视频。
- **reindex/backfill**：`ingest/reindex_service.py` 与 `backend/backfill_embeddings.py` 存在，但都不是 HTTP 流程；前者仅测试调用，后者是命令行脚本。
- 不存在第六个业务模块，也没有为凑数量虚构的业务流程。

---

## 10. 外部 AI 服务调用

| 服务 | 实现位置 | 调用者 | 模型/参数 | 错误处理 | 是否持久化 |
|---|---|---|---|---|---|
| DashScope / 百炼 Embedding | `shared/embedding.py::get_embedding` | ingest、retrieve、reindex、backfill | `text-embedding-v3`，`dimension=1024`，1024 维校验 | 入库失败终止；检索失败降级关键词 | 只把向量数组写入 `chunks.embedding`；请求/响应不落库 |
| DeepSeek LLM | `shared/llm.py::chat_completion` | agent 的 rewrite/refine/QA | `deepseek-chat`，`temperature=0.1` | 改写/精炼失败回退原问题；QA 失败返回兜底回答并记录 step | 不落库；仅 Agent `steps` 记录状态，不含原始响应 |
| 目标网页 | `ingest_service.py::ingest_web_url` | URL 收录 | httpx GET，10 秒超时 | 包装为 `IngestError(400)` | 只存 `source_url` 和解析后的文本分块 |

密钥从 `backend/.env` 读取；`.env.example` 是占位示例。生产部署前需要收窄 CORS、改用密钥托管，并允许服务端禁用/替换供应商端点。

---

## 11. 事务与异常处理

| 场景 | 事务边界 | 失败行为 |
|---|---|---|
| 文件/URL 入库 | `save_document` 一次 commit，Document 与全部 Chunk 同事务 |  rollback；文件由 finally 补偿；清理失败仅日志 |
| 完成复习 | Router 中一次 `db.commit()`，更新错题 + 新增记录 | 未提交变更丢弃；无专门 rollback 代码 |
| 彻底删除文档 | write-ahead 清单 + DB 单事务 + 文件删除 | 清单写失败中止；DB 失败 rollback 并撤清单；文件失败不回滚 DB |
| 软删/恢复/元数据 | 单表 commit | Service 抛 ValueError，Router 映射 400/404 |
| 文件夹删除 | 显式删除关联 + 文件夹行 | 无 write-ahead；不删文档 |
| 检索/问答 | 无写事务 | 检索降级、Agent 兜底，不抛 HTTPException |

**异常处理现状**：没有全局 exception handler；ingest 用 `IngestError`；manage 用局部 `ValueError → HTTPException`；mistake 大量返回 HTTP 200 + `{"message": ...}`；Agent/Retrieve 内部吞掉异常并降级。该不一致是已确认工程问题，不是文档表述差异。

---

## 12. 用户上下文与数据隔离

1. 前端 `getCurrentUser()` 从 localStorage 读取模拟用户，仅允许 `u_zhangsan`/`u_lisi`，非法回退张三。
2. 通过 query `user_id` 传给后端；`get_current_user` 校验格式与存在性。
3. 服务层调用 `shared.document_visibility.require_user_id` 做 fail-closed 守卫；缺失用户上下文不会退化成全库查询。
4. 统一可见性条件：`Document.is_deleted == False AND (Document.owner_id == user_id OR Document.is_public == True)`。
5. 对象级判定用 `is_document_visible_to_user`，SQL 级用 `visible_document_condition`；文档_service 的 re-export 是同一函数对象，不是第二份实现。
6. 作者主页路径参数 `author_id` 是被查看目标，与当前用户无关；全局标签与置顶标签不按用户过滤。
7. 当前机制没有认证、签名或服务端会话；客户端可任意指定 `user_id`，因此隔离只适用于本地演示，不构成安全边界。

---

## 13. 当前架构的合理设计

| 设计 | 代码依据 | 为什么合理 |
|---|---|---|
| Embedding 单一实现 | `shared/embedding.py`；ingest/retrieve 共用同一函数，测试断言同一对象 | 避免入库和检索向量口径漂移 |
| 可见性单一定义 | `shared/document_visibility.py`；retrieve/manage/正文读取复用 | 多入口共享同一“未删除且本人或公开”口径 |
| fail-closed 守卫 | `require_user_id` 在检索与标签文档查询使用 | 缺失上下文时拒绝而非全库暴露 |
| 路由按业务域拆分 | `api/router.py` 仅注册 5 个模块 Router | HTTP 入口清晰，Issue #54 已验证 |
| 收录单事务 + 文件补偿 | `document_repo.save_document` + `ingest_service.finally` | 数据库与文件一致性有明确补偿策略 |
| 彻底删除 write-ahead 清单 | `document_service.register_cleanup_intent` 等 | 解决“DB 已删但文件未删”的崩溃窗口，可幂等重试 |
| Agent 不碰数据库 | `agent_service.py` 注释与 Router 适配器注入 | 检索权限由统一适配器保证，工作流与数据访问解耦 |
| 推荐确定性规则 | `recommendation_service.py` | 可解释、可测试，不依赖不可复现的模型输出 |
| 不虚构 pgvector | 向量存 `chunks.embedding` TEXT，Python 余弦 | 文档与实现一致，不把规划写成现状 |
| 保留 `.gitkeep` 而不造空实现 | retrieve/domain、manage/repository | 遵循“不为目录整齐机械分层” |

---

## 14. 已确认的工程问题

以下问题均有当前代码证据，属于**已确认**，不是推测。本次只记录与分析，不实施重构。

### 14.1 模型归属与模块边界错位

- **涉及模块**：ingest、manage、retrieve、mistake、shared。
- **证据**：`users`/`documents`/`chunks`/`favorite_documents` 定义在 `ingest/domain/models.py`；`manage`、`retrieve`、`mistake` 都 import 它们；`shared/db.py` 和 `shared/document_visibility.py` 反向 import 业务模型。
- **影响**：ingest 事实持有全库核心模型；shared 不是完全独立基础设施；模块边界更多由目录而非数据所有权决定。
- **未来原则**：把跨模块数据模型抽出独立数据契约层，业务模块依赖契约而非彼此目录；保持 shared 不依赖业务实现。

### 14.2 分层形态不统一

- **证据**：mistake 6 个 CRUD/复习接口直接在 Router 写 ORM；manage 的 `get_document_content` 直接 `db.query(Document)`；manage/repository 只有 `.gitkeep`；retrieve 的语义 SQL 写在 service。
- **影响**：同一系统内错误映射、事务边界、测试复用方式不一致。
- **未来原则**：按业务复杂度决定是否下沉 Service/Repository，不机械补空层；但应对“直接写库的 Router”做一致性收敛。

### 14.3 数据库级联依赖手写代码

- **证据**：真实 DDL 全部 `NO ACTION`、无 `ON DELETE CASCADE`；SQLite 未开 `foreign_keys=ON`；`document_service.py` 手写删 4 类关联；`folder_service.delete_folder` 手写清关联。
- **影响**：新增关联表或删除路径时容易漏清理，产生孤儿行；ORM cascade 只在特定删除方式下生效。
- **未来原则**：统一“数据库约束 + 应用清理”策略，补测所有删除路径的关联清理。

### 14.4 错误响应契约不一致

- **证据**：mistake Router 多处返回 HTTP 200 + `{"message": ...}`；前端 MistakeView 只检查 `response.ok`；其余模块用 HTTPException。
- **影响**：前端可能把失败当成功提示，用户需刷新后才发现问题。
- **未来原则**：全系统统一错误码与响应结构，`message` 类业务失败应使用合适状态码或统一响应包装。

### 14.5 图片/视频占位文本进入检索链路

- **证据**：`_parse_uploaded_file` 对图片/视频/未知文件返回非空占位串；`is_text_class=False` 只跳过空内容判定；检索未按 `source_type` 排除。
- **影响**：占位串会被 Embedding 并可能被检索命中，用户看到的是占位文本而非真实媒体内容；README 旧表述与代码不符。
- **未来原则**：明确产品语义——要么排除占位文本参与检索，要么在 UI 上说明命中结果只是占位串；本次已在 README/用户故事按实际代码同步。

### 14.6 Agent 的跨模块编排放在 API 层

- **证据**：`agent/controller/router.py` import `retrieve.service.search` 并构造 `retrieve_adapter`。
- **影响**：Controller 承担了业务编排职责；若新增检索入口需重复构造适配器。
- **未来原则**：把适配器工厂移入 Agent Service 或独立装配层，保持 Router 薄。

### 14.7 上传补偿存在进程崩溃窗口

- **证据**：`ingest_service.py` 在 `shutil.move` 后、DB commit 前仅靠内存标志 `moved/committed` 做 finally 清理；没有 write-ahead 清单。
- **影响**：进程被杀时可能留下无 Document 的 uploads 文件，且无持久化记录可重试。
- **未来原则**：对“文件已落盘、事务未提交”的窗口引入与彻底删除一致的持久化意图记录。

### 14.8 无全局响应模型与异常处理

- **证据**：全部 Router 无 `response_model`；`main.py` 无 `add_exception_handler`。
- **影响**：OpenAPI 契约弱，前端无法依赖统一字段；错误处理散落各层。
- **未来原则**：为对外接口补响应模型与全局异常映射，但应先梳理业务错误语义，不为补而补。

### 14.9 开发期安全配置不适合生产

- **证据**：CORS `allow_origins=["*"]`；密钥从 `backend/.env` 明文读取；模拟用户可伪造。
- **影响**：仅适合作业/演示环境。
- **未来原则**：生产前完成服务端认证授权、密钥托管、CORS 白名单与请求审计。

### 14.10 软删除确认文案与后端行为不一致

- **证据**：`FolderView.tsx::handleDelete` 的确认文案称"确定要彻底删除这个文件吗？物理文件也将被删除！"，但实际调用的是 `deleteDoc`，后端经 `manage/controller/router.py::delete_doc` → `manage/service/document_service.py::delete_document` 执行软删除，仅置 `is_deleted=True` 与 `deleted_at`，**物理文件、chunks 与关联数据全部保留**。
- **影响**：这是当前代码中**已存在的用户可见问题**，不是已修复项。文案让用户以为执行的是不可恢复的物理删除，实际只是可恢复的软删除；同时前端没有恢复入口（见第 3.2、16 节），用户无法在当前界面自行撤销，误删后只能靠后端/API 恢复。
- **未来原则**：确认文案应与软删除语义一致（说明"从资料库移除、可恢复"），或同步开放前端恢复入口；本轮只记录，不改前端代码。

---

## 15. 潜在风险与后续改进方向

以下有迹象但未形成确认故障，或属于容量/工程化风险，需未来验证后再决定是否修改。

1. **检索性能**：语义检索把满足可见条件的分块从 SQLite 全量取出，在 Python 里 `json.loads` + 余弦计算；数据量增长后可能成为瓶颈。可先加基准测试，再考虑向量索引或分页候选。
2. **Embedding 串行与无重试**：逐块串行 POST，供应商限流或抖动会拖慢收录；无重试/缓存/批量接口。需量化失败率后再设计。
3. **SQLite 并发**：单文件库、未开 WAL、无连接池调优；多用户并发写入可能出现锁等待。
4. **前端状态路由**：Tab 用组件 state，不支持 URL 直达/浏览器前进后退；页面较多时体验受限。
5. **前端错误封装**：FavoriteView 取消收藏无 try/catch；api.ts 无拦截器；错误提示口径依赖各组件自行实现。
6. **公开接口无用户上下文**：`GET /square/folders/{id}/docs` 与作者主页仅按公开状态返回；当前设计有意为之，但未来若要做个性化收藏标记/权限扩展需重新评估。
7. **知识点仅文本**：无独立实体，无法做知识点合并、同义词、跨用户统计或知识点详情；如需扩展应新增数据表与迁移。
8. **趋势时间口径**：固定 UTC，不支持本地时区；历史数据缺失时趋势无法回补。
9. **测试覆盖盲点**：reindex/backfill 无 HTTP 入口，仅脚本/测试覆盖；前端错误分支多数未自动化。
10. **shared 包级双向耦合**：短期不影响运行，长期建议把模型契约独立成包，切断 shared → 业务目录的反向依赖。

改进原则：**先按业务确定职责与数据所有权，再调整模块边界；先补测试和契约，再重构实现；不为目录整齐制造空分层，不把规划能力写成现状。**

---

## 16. 当前系统的实现限制

- 无注册/登录/Token/Session；`user_id` 可伪造，不构成安全边界。
- 向量存 SQLite TEXT + Python 余弦；无 pgvector、无独立向量数据库、无向量索引。
- 图片/视频/未知文件只有占位文本；无 OCR、ASR、图像/视频理解。
- 正文不支持在线编辑；`reindex_document` 无 HTTP 入口；历史向量补全靠命令行脚本。
- 文件夹无软删除；文档软删除与彻底删除是两套流程。
- 前端未接入恢复、彻底删除、按标签查文档、文档筛选/元数据编辑接口。
- 后端没有独立检索页面；普通检索通过 Agent 间接使用。
- 错题无软删除、无重复检查、无复习历史查看接口；完成复习无幂等拦截。
- 推荐为确定性规则评分，无 AI/自适应调节；结果不持久化为任务表。
- 统计固定 UTC；无导出、对比、自定义指标。
- 作者主页只展示公开文档标题列表；无作者统计、公开文件夹、收藏、预览。
- CORS 与 `.env` 密钥为开发配置；生产部署前必须治理。

---

## 17. 文档分工与一致性

| 文档 | 回答的问题 | 不重复的内容 |
|---|---|---|
| `README.md` | 项目是什么、怎么跑、核心功能概览 | 不放完整调用链和验收标准 |
| `docs/user-stories.md` | 用户如何使用、主/异常流程、验收标准 | 不展开内部模块实现细节 |
| `docs/mistake-business-rules.md` | 错题统计字段、权重、阈值、排序口径 | 不复述前端页面与通用架构 |
| `docs/architecture.md`（本文） | 系统组成、模块职责、依赖、数据流、工程问题 | 不把用户故事改写成技术小说，不把规则文档复制一遍 |

本次同步修正了 README 中“图片/视频暂不参与语义检索”的旧表述，使其与当前代码及用户故事 v1.4 一致；错题口径、用户故事验收标准与本文的数据流描述保持同源。

---

## 18. 自检结论

- 五个业务模块名称均对应真实 `backend/modules/` 目录。
- 路由数量按源码静态核验：ingest 2、retrieve 1、agent 1、manage 31、mistake 10，共 45 个 `/api/v1` 端点，另有 `/health` 与静态挂载。
- 所有核心数据流都有真实前端入口与后端落点；未确认的脚本入口（reindex/backfill）已明确标注为非 HTTP。
- 11 张表、ORM cascade 与真实 DDL 差异来自当前源码与数据库只读核验。
- 未将 PostgreSQL/pgvector、OCR/ASR、真实认证等未实现能力写成现状。
- Mermaid 图按当前渲染语法编写，节点标签使用 `<br/>` 换行，避免 `\n` 转义问题。
- 与 `user-stories.md`、`mistake-business-rules.md` 的口径核对一致；冲突点已按当前代码修正。

**结论**：一个未参与开发的人，按顺序阅读 README → 用户故事 → 业务规则 → 本文，已经能够理解系统组成、模块职责、核心业务流程和数据走向；但仍不能仅凭这些文档完成生产级改造，必须先处理第 14 节已确认的工程问题，尤其模型归属、分层一致性、DDL 级联与错误响应契约。
