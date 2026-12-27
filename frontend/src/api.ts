import axios from 'axios';

/** 后端 API 基址：VITE_API_BASE_URL 优先，未配置时走同源 /api/v1（Vite 代理或反代）。 */
export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL?.trim().replace(/\/+$/, '') || '/api/v1'
);

/** 静态资源基址：VITE_STATIC_BASE_URL 优先；否则按 API 基址推导 origin，同源部署为空串。 */
export const STATIC_BASE_URL = (() => {
  const configured = import.meta.env.VITE_STATIC_BASE_URL?.trim();
  if (configured) return configured.replace(/\/+$/, '');
  if (/^https?:\/\//i.test(API_BASE_URL)) {
    return new URL(API_BASE_URL).origin;
  }
  return '';
})();

/** 解析后端 /uploads/... 媒体地址；绝对 URL / data / blob 保持原样。 */
export const resolveMediaUrl = (sourceUrl?: string | null): string => {
  if (!sourceUrl) return '';
  if (/^(?:https?:\/\/|data:|blob:)/i.test(sourceUrl)) return sourceUrl;
  return `${STATIC_BASE_URL}${sourceUrl.startsWith('/') ? sourceUrl : `/${sourceUrl}`}`;
};

const api = axios.create({ baseURL: API_BASE_URL });

// ==================== 模拟用户上下文（Issue #45）====================
// 注意：这是模拟用户切换，仅用于个人数据隔离，不是真实身份认证。
export interface MockUser {
  id: string;
  name: string;
  avatar: string;
}

// 允许名单：只有这两个模拟用户可切换。
export const MOCK_USERS: Record<string, MockUser> = {
  u_zhangsan: { id: 'u_zhangsan', name: '张三', avatar: '🧑‍💻' },
  u_lisi: { id: 'u_lisi', name: '李四', avatar: '👩‍💻' },
};

export const DEFAULT_USER: MockUser = MOCK_USERS.u_zhangsan;

/** 按允许名单解析模拟用户，未知值安全回退到默认用户。 */
export const resolveMockUser = (value: string): MockUser =>
  Object.prototype.hasOwnProperty.call(MOCK_USERS, value)
    ? MOCK_USERS[value]
    : DEFAULT_USER;

/**
 * 统一获取当前模拟用户。
 *
 * 首次访问（localStorage 无值）默认张三；
 * 若 localStorage 数据无法解析、结构不完整或不在允许名单中，
 * 安全回退到张三。回退只发生在前端初始化，后端不会静默使用默认用户。
 */
export const getCurrentUser = (): MockUser => {
  try {
    const saved = localStorage.getItem('currentUser');
    if (saved) {
      const parsed = JSON.parse(saved);
      if (
        parsed &&
        typeof parsed === 'object' &&
        typeof parsed.id === 'string' &&
        Object.prototype.hasOwnProperty.call(MOCK_USERS, parsed.id)
      ) {
        return MOCK_USERS[parsed.id];
      }
    }
  } catch {
    // 解析失败时安全回退到默认用户
  }
  return DEFAULT_USER;
};

/** 统一获取当前模拟用户的 user_id，供所有请求参数与页面共享。 */
export const getUserId = (): string => getCurrentUser().id;

/** 统一的 API 错误解析：兼容当前 detail/message 与目标 error.code/error.message。 */
export interface ApiErrorInfo {
  code: string | null;
  message: string;
}

export const extractApiError = (error: unknown): ApiErrorInfo => {
  if (typeof error === 'object' && error !== null) {
    const data = (error as { response?: { data?: unknown } }).response?.data;

    if (typeof data === 'object' && data !== null) {
      const body = data as Record<string, unknown>;
      const nested = body.error;

      if (typeof nested === 'object' && nested !== null) {
        const err = nested as Record<string, unknown>;
        const code = typeof err.code === 'string' ? err.code : null;
        const message = typeof err.message === 'string' ? err.message : '';
        if (message) return { code, message };
      }

      if (typeof body.detail === 'string' && body.detail) {
        return { code: null, message: body.detail };
      }

      if (typeof body.message === 'string' && body.message) {
        return { code: null, message: body.message };
      }
    }

    if (error instanceof Error && error.message) {
      return { code: null, message: error.message };
    }
  }

  return { code: null, message: '请求出错了，请检查后端。' };
};

/** 检索 / 问答响应契约（与 backend/modules/retrieve、agent 对齐）。 */
export interface SourceItem {
  chunk_id: string;
  document_id: string;
  content: string;
}

export interface AgentStep {
  step: number;
  action: string;
  status: string;
  [key: string]: unknown;
}

export interface AgentAskResponse {
  answer: string;
  sources: SourceItem[];
  rewritten_query: string;
  steps: AgentStep[];
}

export interface SearchResultItem {
  chunk_id: string;
  document_id: string;
  content: string;
  chunk_index: number;
  semantic_score: number;
  keyword_score: number;
  retrieval_score: number;
}

export interface SearchResponse {
  query: string;
  keywords: string[];
  results: SearchResultItem[];
}

export const uploadFile = async (file: File, isPublic: boolean) => {
  const formData = new FormData();
  formData.append('file', file);
  const user = getCurrentUser();
  return (await api.post(`/documents/upload?user_id=${user.id}&is_public=${isPublic}`, formData)).data;
};

export const ingestUrl = async (url: string, isPublic: boolean) => {
  const user = getCurrentUser();
  return (await api.post(`/documents/url?user_id=${user.id}`, { url, is_public: isPublic })).data;
};

export const askQuestion = async (
  question: string,
  topK: number = 3
): Promise<AgentAskResponse> =>
  (
    await api.post(
      '/agent/ask',
      { question, top_k: topK },
      { params: { user_id: getUserId() } }
    )
  ).data;

export const searchKnowledge = async (
  query: string,
  topK: number = 5
): Promise<SearchResponse> =>
  (
    await api.get('/search', {
      params: { q: query, top_k: topK, user_id: getUserId() },
    })
  ).data;
export const getFolders = async () => (await api.get('/folders', { params: { user_id: getCurrentUser().id } })).data;
export const createFolder = async (name: string) => (await api.post('/folders', { name }, { params: { user_id: getCurrentUser().id } })).data;
export const getFolderDocs = async (folderId: string) => (await api.get(`/folders/${folderId}/documents`, { params: { user_id: getCurrentUser().id } })).data;
export const moveDocToFolder = async (folderId: string, docId: string) => (await api.post(`/folders/${folderId}/documents/${docId}`, {}, { params: { user_id: getCurrentUser().id } })).data;
export const toggleDocVisibility = async (docId: string) => (await api.post(`/documents/${docId}/toggle-visibility`, {}, { params: { user_id: getCurrentUser().id } })).data;

export const getAllDocs = async () =>
  (await api.get('/documents/all', { params: { user_id: getCurrentUser().id } })).data;

export const getUncategorizedDocs = async () =>
  (await api.get('/documents/uncategorized', { params: { user_id: getCurrentUser().id } })).data;

export const getSquareDocs = async (keyword: string = '') =>
  (await api.get('/square', { params: { keyword, user_id: getCurrentUser().id } })).data;
export const getSquareFolders = async () =>
  (await api.get('/square/folders', { params: { user_id: getCurrentUser().id } })).data;
export const getUserPublicDocs = async (userId: string) => (await api.get(`/users/${userId}/docs`)).data;

export const toggleFavDoc = async (docId: string) => (await api.post(`/favorites/doc/${docId}`, {}, { params: { user_id: getCurrentUser().id } })).data;
export const toggleFavFolder = async (folderId: string) => (await api.post(`/favorites/folder/${folderId}`, {}, { params: { user_id: getCurrentUser().id } })).data;
export const getMyFavorites = async () => (await api.get('/favorites', { params: { user_id: getCurrentUser().id } })).data;
export const getDocContent = async (docId: string) => (await api.get(`/documents/${docId}/content`, { params: { user_id: getCurrentUser().id } })).data;

export const removeDocFromFolder = async (folderId: string, docId: string) =>
  (await api.delete(`/folders/${folderId}/documents/${docId}`, { params: { user_id: getCurrentUser().id } })).data;

// 删除文档（Issue #47：后端为软删除，仅所有者可删除自己的文档）
export const deleteDoc = async (docId: string) =>
  (await api.delete(`/documents/${docId}`, { params: { user_id: getCurrentUser().id } })).data;

// 恢复软删除文档（Issue #47 规则 C）
export const restoreDoc = async (docId: string) =>
  (await api.post(`/documents/${docId}/restore`, {}, { params: { user_id: getCurrentUser().id } })).data;

// 彻底删除文档（Issue #47 规则 C，含关联数据与文件清理）
export const permanentDeleteDoc = async (docId: string) =>
  (await api.delete(`/documents/${docId}/permanent`, { params: { user_id: getCurrentUser().id } })).data;

export const toggleFolderPublic = async (folderId: string) =>
  (await api.post(`/folders/${folderId}/toggle-public`, {}, { params: { user_id: getCurrentUser().id } })).data;

export const getSquareFolderDocs = async (folderId: string) =>
  (await api.get(`/square/folders/${folderId}/docs`)).data;

export const deleteFolder = async (folderId: string) =>
  (await api.delete(`/folders/${folderId}`, { params: { user_id: getCurrentUser().id } })).data;

export const renameFolder = async (folderId: string, newName: string) =>
  (await api.put(`/folders/${folderId}/name`, { new_name: newName }, { params: { user_id: getCurrentUser().id } })).data;

// ==================== 薄弱知识点分析 ====================

export interface KnowledgePointItem {
  knowledge_point: string;
  total_mistakes: number;
  pending_count: number;
  reviewing_count: number;
  mastered_count: number;
  review_count: number;
  unmastered_count: number;
  weak_rate: number;
  status: 'weak' | 'mastered';
}

export interface KnowledgePointStatistics {
  user_id: string;
  total_knowledge_points: number;
  weak_knowledge_points: number;
  items: KnowledgePointItem[];
}

export const getKnowledgePointStatistics = async (
  userId: string = getCurrentUser().id
): Promise<KnowledgePointStatistics> =>
  (
    await api.get('/mistakes/knowledge-points', {
      params: { user_id: userId },
    })
  ).data;

// ==================== 个性化智能复习建议 ====================

export interface ReviewRecommendationItem {
  mistake_id: string;
  question: string;
  knowledge_points: string[];
  status: 'pending' | 'reviewing';
  review_count: number;
  last_reviewed_at: string | null;
  days_since_last_review: number | null;
  priority: 'high' | 'medium' | 'low';
  priority_score: number;
  reasons: string[];
}

export interface ReviewRecommendationResponse {
  user_id: string;
  total_recommendations: number;
  returned_count: number;
  items: ReviewRecommendationItem[];
}

export const getReviewRecommendations = async (
  limit: number = 10
): Promise<ReviewRecommendationResponse> =>
  (
    await api.get('/mistakes/recommendations', {
      params: {
        user_id: getCurrentUser().id,
        limit,
      },
    })
  ).data;

export const completeMistakeReview = async (
  mistakeId: string,
  status: 'reviewing' | 'mastered'
) =>
  (
    await api.post(
      `/mistakes/${encodeURIComponent(mistakeId)}/review`,
      { status },
      {
        params: {
          user_id: getCurrentUser().id,
        },
      }
    )
  ).data;

// ==================== 学习数据统计与可视化 ====================

export interface LearningOverview {
  user_id: string;
  total_mistakes: number;
  total_reviews: number;
  recorded_review_count: number;
  mastered_mistakes: number;
  total_knowledge_points: number;
  weak_knowledge_points: number;
  status_distribution: {
    pending: number;
    reviewing: number;
    mastered: number;
  };
  knowledge_points: KnowledgePointItem[];
}

export interface LearningTrendItem {
  date: string;
  review_count: number;
  mastered_review_count: number;
  new_mistake_count: number;
}

export interface LearningTrendResponse {
  user_id: string;
  granularity: 'day' | 'week';
  start_date: string;
  end_date: string;
  days: number;
  items: LearningTrendItem[];
}

export const getLearningOverview = async (
  userId: string = getCurrentUser().id
): Promise<LearningOverview> =>
  (
    await api.get('/mistakes/analytics/overview', {
      params: { user_id: userId },
    })
  ).data;

export const getLearningTrends = async (
  days: number = 30,
  granularity: 'day' | 'week' = 'day',
  userId: string = getCurrentUser().id
): Promise<LearningTrendResponse> =>
  (
    await api.get('/mistakes/analytics/trends', {
      params: {
        user_id: userId,
        days,
        granularity,
      },
    })
  ).data;

// ==================== 标签管理 ====================

export interface TagItem {
  id: string;
  name: string;
  pinned: boolean;
}

export interface DocumentTagItem {
  id: string;
  name: string;
  pinned: boolean;
}

export interface TagDocumentItem {
  id: string;
  title: string;
  source_type: string;
  source_url: string | null;
  is_public: boolean;
  owner_id: string;
  tags: DocumentTagItem[];
}

// 获取全部标签
export const getAllTags = async (): Promise<TagItem[]> =>
  (await api.get('/tags')).data;

// 创建标签
export const createTag = async (name: string) =>
  (await api.post('/tags', { name }, { params: { user_id: getCurrentUser().id } })).data;

// 删除标签
export const deleteTag = async (tagId: string) =>
  (await api.delete(`/tags/${encodeURIComponent(tagId)}`, { params: { user_id: getCurrentUser().id } })).data;

// 置顶或取消置顶标签
export const toggleTagPin = async (tagId: string) =>
  (await api.post(`/tags/${encodeURIComponent(tagId)}/pin`, {}, { params: { user_id: getCurrentUser().id } })).data;

// 给文档添加标签
export const addTagToDocument = async (
  docId: string,
  tagId: string
) =>
  (
    await api.post(
      `/documents/${encodeURIComponent(docId)}/tags/${encodeURIComponent(tagId)}`,
      {},
      { params: { user_id: getCurrentUser().id } }
    )
  ).data;

// 从文档移除标签
export const removeTagFromDocument = async (
  docId: string,
  tagId: string
) =>
  (
    await api.delete(
      `/documents/${encodeURIComponent(docId)}/tags/${encodeURIComponent(tagId)}`,
      { params: { user_id: getCurrentUser().id } }
    )
  ).data;

// 根据标签获取文档
export const getDocumentsByTag = async (tagName: string) =>
  (
    await api.get(`/tags/${encodeURIComponent(tagName)}/documents`, {
      params: { user_id: getCurrentUser().id },
    })
  ).data;
