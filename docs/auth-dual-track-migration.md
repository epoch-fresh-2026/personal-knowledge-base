# 真实鉴权双轨过渡方案（设计文档）

> 本文档是**迁移设计方案**，不是实施记录。Phase 7 仅落地策略契约、Feature Flag、白名单常量、审计事件钩子与离线单测；真实 JWT 签发/校验、前端 Token 注入与路由依赖切换属于后续独立批次，需解冻 39 条路由冻结后另行确认。

## 1. 现状与约束

当前 `shared/user_context.py::get_current_user` 通过必填 Query `user_id` 做模拟用户切换：缺失 422、格式非法 400、库中不存在 404；ID 形态 `^u_[A-Za-z0-9_]{1,64}$`。45 个路由处理函数中 42 个依赖该注入，另外 3 个为刻意公开的只读接口。模拟用户不是安全边界，上线前必须替换为真实认证。

本轮不可突破的边界：
- 39 条路由冻结与现有 364 条单测全通过；
- 不中断模拟用户演示（默认仍然以 `user_id` 运行）；
- `backend/pkb.db` 与受保护未跟踪文件不变；
- `shared/*.py` 对 `modules.*` 的导入保持为 0（Phase 5 零反向依赖守卫）。

## 2. Feature Flag 与模式语义

新增环境变量 `AUTH_MODE`（`backend/shared/config.py`），由 `shared/auth_policy.py::resolve_auth_mode()` 解析，非法值 fail-fast：

| 模式 | 语义 | 模拟 user_id | Bearer Token |
|---|---|---|---|
| `mock`（默认） | 保持现有演示行为，完全沿用 422/400/404 | 允许，唯一来源 | 不参与判定 |
| `dual` | 灰度过渡：Token 优先，缺失则回退模拟用户 | 仅在无 Token 时允许 | 存在则必须校验通过，否则 401 |
| `jwt` | 强制真实鉴权 | 禁止，任何旁路均 401 | 必须有效且主体存在 |

切换顺序：`mock` → `dual`（灰度 + 审计）→ `jwt`（强制）→ 清理 Query `user_id` 参数并解除路由冻结。任何模式回退只需改 `AUTH_MODE` 环境变量并重启，无需回滚代码。

## 3. 公开只读路由白名单

`shared/auth_policy.py::PUBLIC_READONLY_ROUTES` 锁定 39 条冻结路由中的 3 条公开只读端点：

- `GET /api/v1/tags`
- `GET /api/v1/square/folders/{folder_id}/docs`
- `GET /api/v1/users/{author_id}/docs`

白名单路由不接受当前用户身份，服务端继续强制公开/未删除过滤（广场与标签数据）；在 `dual`/`jwt` 模式下同样免 Token。白名单变更必须同步更新路由冻结清单与准入评审，禁止新增写接口进入白名单。

## 4. Token 校验、过期与撤销边界

后续接入真实 Token 时应通过 `evaluate_auth_context(..., token_verifier=...)` 注入校验器，契约要点：

- **传输**：仅接受 `Authorization: Bearer <token>`；`extract_bearer_token` 对非 Bearer 或空 Token 返回 `None`，不解析自定义 Header。
- **校验项**：签名算法白名单（如 RS256/HS256，显式拒绝 `none`）、`exp`、`nbf`、`iat`、`iss`、`aud`；允许时钟偏差不超过 30 秒。
- **主体映射**：`sub` 必须满足 `^u_[A-Za-z0-9_]{1,64}$` 且在用户表中存在且未失效（`_validate_principal`）；映射失败统一 401，不回退模拟用户。
- **过期边界**：access token 建议 15 分钟；refresh token 独立存储并轮换，刷新时复用同一撤销校验。
- **撤销机制**：以 `jti` 为键维护撤销列表（短期内存缓存 + 持久化存储，过期时间不短于 access token 生命周期）；用户软删、禁用、密码重置或密钥轮换时立即使其全部 `jti` 失效。
- **密钥托管**：生产密钥来自密钥管理服务或环境变量，不入库、不进前端、不写入日志。

## 5. 审计日志

`audit_auth_event()` 使用 `pkb.auth` logger 输出结构化字段：`mode`、`source`（`mock`/`jwt`/`public`）、`principal`、`event`、`path`、`detail`。关键事件：

- `auth.mock_used` / `auth.mock_fallback`：模拟身份被使用（灰度期重点监控）；
- `auth.mock_missing`：`dual` 模式缺少回退身份（401）；
- `auth.jwt_accepted`：真实 Token 校验通过；
- `auth.jwt_rejected` / `auth.jwt_missing`：校验失败或缺失（401）；
- 撤销命中应单独记录 `auth.jwt_revoked`。

禁止输出原始 Token、Authorization Header、密钥或请求体；`detail` 只允许固定原因枚举，避免泄漏校验细节。

## 6. 迁移路线图

1. **Phase 7（本轮）**：策略契约、Feature Flag、白名单、审计钩子、VectorStore 抽象与批量并发上限；不改任何路由签名与 `get_current_user`。
2. **接入准备**：新增独立 `get_authenticated_user` 依赖并注入 `token_verifier`，与 `get_current_user` 并存；按 `AUTH_MODE` 选择实现，前端预留 Bearer 注入点。
3. **灰度（dual）**：小流量开启 `dual`，以 `auth.mock_fallback` 占比衡量迁移进度；为仍在用模拟身份的客户端设定下线期限。
4. **强制（jwt）**：切换 `jwt`，公开白名单保持免鉴权；关闭模拟用户入口，审计告警覆盖所有 401 峰值。
5. **契约收敛**：待前端与测试全部迁移后，移除 Query `user_id` 与兼容 re-export，统一更新 39 条路由冻结清单与 OpenAPI 契约。

## 7. 当前阶段明确未覆盖

- 未签发或校验任何 JWT，未提供 `token_verifier` 生产实现；
- 未修改 `get_current_user` 与路由依赖签名，39 条路由冻结未解冻；
- 未建立 `jti` 撤销表/缓存，未接入真实前端 Authorization Header；
- `AUTH_MODE=dual|jwt` 目前仅可通过离线单测验证策略判定，不具备生产可用性，切勿直接设置为非 `mock` 值部署。
