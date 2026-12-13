import { ref, reactive, watch, computed } from 'vue'
import { message, notification } from 'ant-design-vue'

// ===== THEME MANAGER =====
/**
 * 主题管理：当前仅使用一套浅色主题 token，
 * applyTheme 把全部 CSS 变量写入 :root，
 * 让 App.vue 与 global.css 共用同一套色板。
 */

/** 默认主题色：蓝色 #0057c2 */
export const DEFAULT_THEME_COLOR = '#0057c2'

export const applyTheme = () => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  const color = DEFAULT_THEME_COLOR
  const r = 0, g = 87, b = 194  // #0057c2 的 RGB 解析结果

  root.style.setProperty('--color-primary', color)
  root.style.setProperty('--color-primary-hover', color)
  root.style.setProperty('--color-primary-light', `rgba(${r}, ${g}, ${b}, 0.1)`)
  root.style.setProperty('--color-primary-dim', color)

  root.style.setProperty('--color-surface', '#f9f9f9')
  root.style.setProperty('--color-surface-white', '#ffffff')
  root.style.setProperty('--color-surface-variant', '#e2e2e2')
  root.style.setProperty('--color-surface-container', '#eeeeee')
  root.style.setProperty('--color-surface-container-low', '#f3f3f3')
  root.style.setProperty('--color-surface-container-high', '#e8e8e8')
  root.style.setProperty('--color-surface-dim', '#dadada')
  root.style.setProperty('--color-surface-white-rgb', '255, 255, 255')
  root.style.setProperty('--color-surface-dark-rgb', '30, 30, 30')

  root.style.setProperty('--color-on-surface', '#1b1b1b')
  root.style.setProperty('--color-on-surface-variant', '#414755')
  root.style.setProperty('--color-secondary', '#5d5f5f')
  root.style.setProperty('--color-text-muted', '#595959')
  root.style.setProperty('--color-outline', '#727786')

  root.style.setProperty('--color-border-subtle', '#e5e5e5')
  root.style.setProperty('--color-outline-variant', '#c1c6d7')

  root.style.setProperty('--color-background', '#f5f5f5')
  root.style.setProperty('--color-notice-bg', `rgba(${r}, ${g}, ${b}, 0.1)`)
  root.style.setProperty('--color-notice-border', `rgba(${r}, ${g}, ${b}, 0.3)`)

  document.documentElement.classList.remove('dark')
}

/** 启动入口：保留命名以兼容 App.vue 的现有调用 */
export const initThemeFromLocalStorage = applyTheme

// ===== SETTINGS MANAGER =====

const STORAGE_KEY = 'app-settings'

/** 默认设置（被旧版本使用过的 key 也会被 loadSettings 清理） */
export const defaultSettings = {
  filenameFormat: 'song-artist',     // song-artist | artist-song | song
  writeMetadata: true,               // 自动写入元数据（产品需求：默认开启）
  selectedQuality: 'lossless',       // 默认音质
}

export const settings = reactive({ ...defaultSettings })

/** 任意字段变化都自动持久化到 localStorage */
watch(settings, () => saveSettings(), { deep: true })

/** 启动时加载并迁移旧字段（writeMetadata 强制为 true 以满足产品需求） */
export const loadSettings = () => {
  try {
    const saved = localStorage.getItem(STORAGE_KEY)
    if (saved) {
      const parsed = JSON.parse(saved)
      Object.assign(settings, { ...defaultSettings, ...parsed })

      // 旧版本 layoutMode / musicLine 字段已废弃
      if (parsed.layoutMode !== undefined) {
        delete settings.layoutMode
      }
      if (parsed.musicLine !== undefined) {
        delete settings.musicLine
      }
      // 旧版本强制 writeMetadata = true
      settings.writeMetadata = defaultSettings.writeMetadata
      // selectedQuality 兜底
      if (!settings.selectedQuality) settings.selectedQuality = defaultSettings.selectedQuality
    } else {
      Object.assign(settings, defaultSettings)
    }
    saveSettings()
  } catch {
    Object.assign(settings, defaultSettings)
  }
}

export const saveSettings = () => {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(settings))
  } catch { /* localStorage 写入失败时静默 */ }
}

// ===== DOWNLOAD HELPER =====

// Unified blob download helper with cross-browser fallbacks
// Ensures proper MIME type, defers URL revocation, and supports legacy Edge/IE
export function saveBlob(blob, filename) {
  if (!blob) return;

  const safeName = sanitizeFilename(filename || 'download');

  // Legacy Edge / IE fallback
  try {
    if (typeof window !== 'undefined' && window.navigator && typeof window.navigator.msSaveOrOpenBlob === 'function') {
      window.navigator.msSaveOrOpenBlob(blob, safeName);
      return;
    }
  } catch {
    // ignore
  }

  const isIOS = /iP(ad|hone|od)/.test(navigator.userAgent) || /Macintosh/.test(navigator.platform) && 'ontouchend' in document;
  const supportsDownloadAttr = 'download' in HTMLAnchorElement.prototype;

  // iOS Safari 对 blob URL 下载支持不一致，采用 dataURL 兜底
  if (isIOS && !supportsDownloadAttr) {
    try {
      const reader = new FileReader();
      reader.onload = () => {
        const url = reader.result;
        const a = document.createElement('a');
        a.href = url;
        a.download = safeName;
        a.rel = 'noopener';
        a.target = '_blank';
        a.style.display = 'none';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
      };
      reader.readAsDataURL(blob);
      return;
    } catch {
      // 继续走常规流程
    }
  }

  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = safeName;
  a.rel = 'noopener';
  a.target = '_self';
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);

  // Safari 等浏览器需要延迟撤销 URL，避免下载被中断
  setTimeout(() => {
    try { URL.revokeObjectURL(url); } catch { void 0 }
  }, 2000);
}

// Ensure blob has a desired MIME type if missing
export function ensureBlobType(blob, desiredType) {
  if (!blob) return blob;
  const type = blob.type || '';
  if (type && type === desiredType) return blob;
  if (!type && desiredType) {
    return new Blob([blob], { type: desiredType });
  }
  return blob;
}

// Map extension to MIME type
export function getMimeByExtension(ext) {
  switch ((ext || '').toLowerCase()) {
    case '.mp3': return 'audio/mpeg';
    case '.flac': return 'audio/flac';
    case '.m4a': return 'audio/mp4';
    case '.mp4': return 'audio/mp4';
    case '.eac3': return 'audio/eac3';
    case '.ec3': return 'audio/eac3';
    case '.lrc': return 'text/plain';
    case '.srt': return 'application/x-subrip';
    case '.zip': return 'application/zip';
    case '.jpg':
    case '.jpeg': return 'image/jpeg';
    case '.png': return 'image/png';
    default: return 'application/octet-stream';
  }
}

// Sanitize filename for cross-browser safety
export function sanitizeFilename(name) {
  return String(name)
    .replace(/[\\/:*?"<>|]/g, '-') // Windows 禁止字符
    .replace(/[\r\n]/g, ' ') // 移除换行
    .trim()
    .slice(0, 180); // 限制长度避免异常
}

// ===== CONFIG MANAGER =====
/** 统一配置管理
 *
 * 每次实时从后端 /config 获取，无缓存。
 * 后端不可用时只提供最小兜底（只有 platforms），其他功能降级。
 */

// 最小兜底（后端彻底不可用时只有平台列表，其他功能降级）
const FALLBACK = {
  version: '0.0.0-fallback',
  default_quality: 'lossless',
  platforms: [
    { id: 'netease', name: '网易云音乐', color: '#e72d2c', description: '网易云音乐平台' },
    { id: 'qq', name: 'QQ音乐', color: '#31c27c', description: 'QQ音乐平台' },
  ],
  qualities: [],
  filename_formats: [],
  platform_quality_support: {},
}

// 响应式配置对象（应用启动后由 loadConfig 填充）
export const config = ref(null)

let _loadingPromise = null

// ==================== 加载入口（每次实时请求） ====================
export const loadConfig = async () => {
  if (config.value !== null) return config.value
  if (_loadingPromise) return _loadingPromise

  _loadingPromise = (async () => {
    try {
      // 延迟 import：避免合并后的循环依赖
      const { getConfig } = await import('./services/musicApi.js')
      const data = await getConfig()
      if (data && data.platforms) {
        config.value = data
        return data
      }
      throw new Error('Invalid config response')
    } catch (err) {
      console.warn('[configManager] 后端 /config 不可用，使用兜底配置:', err.message)
      config.value = FALLBACK
      return FALLBACK
    } finally {
      _loadingPromise = null
    }
  })()

  return _loadingPromise
}

// ==================== 查询辅助函数 ====================

export const getPlatforms = () => {
  return config.value?.platforms || FALLBACK.platforms
}

export const getDefaultQuality = () => {
  return config.value?.default_quality || FALLBACK.default_quality
}

export const getQualities = () => {
  return config.value?.qualities || []
}

export const getFilenameFormats = () => {
  return config.value?.filename_formats || []
}

export const getPlatformQualityChain = (platformId, requested = 'lossless') => {
  const support = config.value?.platform_quality_support?.[platformId]
  if (!support) return [requested]
  const chain = support.fallback_chain
  if (requested && chain.includes(requested)) {
    return chain.slice(chain.indexOf(requested))
  }
  return [...chain]
}

export const getQualityByValue = (value) => {
  const list = config.value?.qualities || []
  return list.find(q => q.value === value) || null
}

export const getQualityLabel = (value) => {
  const q = getQualityByValue(value)
  return q ? q.label : value
}

export const getFilenameFormatLabel = (value) => {
  const list = config.value?.filename_formats || []
  const f = list.find(x => x.value === value)
  return f ? f.label : value
}

export const getFilenameFormatExample = (value) => {
  const list = config.value?.filename_formats || []
  const f = list.find(x => x.value === value)
  return f ? f.example : ''
}

// ===== PLATFORMS MANAGER =====
/** 平台列表管理（向后兼容层）
 *
 * 平台元数据统一在 configManager 中维护（来源：后端 /config）。
 * 这里保留旧的 `platforms` ref 和 `loadPlatforms` 入口，
 * 内部委托给 configManager。
 */

/** 平台列表（reactive ref，兼容老代码） */
export const platforms = computed(() => {
  return config.value?.platforms || null
})

/** 加载平台列表（已废弃，请改用 loadConfig） */
export const loadPlatforms = () => {
  return loadConfig().then(() => platforms.value)
}

/** 按 id 查找平台 */
export const getPlatformById = (id) => {
  if (!platforms.value) return null
  return platforms.value.find(p => p.id === id) || null
}

// ===== PARSE MANAGER =====
/**
 * 解析管理
 * 提供搜索/解析音乐的核心状态与函数，
 * 由 App.vue 与 SearchResult.vue 共同消费。
 */

// ==================== 状态 ====================

export const loading = ref(false)
export const searchResults = ref([])
/** 当前搜索结果类型：'song' 单曲 / 'playlist' 歌单 */
export const searchType = ref('song')
/** 歌单详情（仅 type='playlist' 时有值）：{name, creator, cover, trackCount} */
export const searchDetail = ref(null)

// ==================== 搜索/解析 ====================

const notifySearchResult = (count) => {
  notification.success({
    message: '搜索成功',
    description: `从网络获取 ${count} 条结果`
  })
}

/**
 * 统一搜索：URL 直接解析，单平台关键字搜索
 * @param {string} input 关键词或 URL
 * @param {string} source 数据源
 * @returns {Promise<{success: boolean, type?: string, detail?: object, count?: number}>}
 */
export const parseMusic = async (input, source, quality) => {
  if (!input?.trim()) {
    message.warning('请输入内容')
    return { success: false }
  }

  loading.value = true
  try {
    // 延迟 import：避免合并后的循环依赖
    const musicApiModule = await import('./services/musicApi.js')
    const musicApi = musicApiModule.default
    const result = await musicApi.unifiedSearch(input, [source || 'netease'], quality)
    if (!result.success) {
      searchResults.value = []
      searchType.value = 'song'
      searchDetail.value = null
      message.error(`搜索失败：${result.error}`)
      return { success: false }
    }

    const items = result.data || []
    searchResults.value = items
    searchType.value = result.type || 'song'
    searchDetail.value = result.detail || null

    if (items.length > 0) {
      notifySearchResult(items.length)
    } else if (result.error) {
      // 后端有明确错误（如歌单 URL 暂不支持）→ 友好提示用户
      message.warning(result.error)
    } else {
      message.warning('未找到相关结果')
    }

    return {
      success: items.length > 0,
      type: result.type || 'song',
      detail: result.detail || null,
      data: items,
      count: items.length,
    }
  } catch {
    searchResults.value = []
    searchType.value = 'song'
    searchDetail.value = null
    message.error('搜索失败，请稍后重试')
    return { success: false }
  } finally {
    loading.value = false
  }
}
