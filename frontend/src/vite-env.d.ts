/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 后端 API 基址，例如https://host.example.com/api/v1；默认同源 /api/v1。 */
  readonly VITE_API_BASE_URL?: string;
  /** 静态媒体资源基址，例如 https://cdn.example.com；默认从 API 基址推导或同源。 */
  readonly VITE_STATIC_BASE_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
