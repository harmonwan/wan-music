# Backend API

> Wan Music 后端 API 参考手册

项目总览见根目录 [README.md](../README.md)。本文档只列出**前端实际使用**的接口。

## 端口

| 环境 | 端口 | 配置 |
|------|------|------|
| dev（Flask dev server） | 5005 | 硬编码（`utils.resolve_port`，可用环境变量 `PORT` 覆盖） |
| prod（Docker / gunicorn） | 6005 | Dockerfile `gunicorn -b` 硬编码 |

---

## API 文档

> 本文档只列出**前端实际使用**的接口。删除/调整前请确认前端调用。

### 基础信息

- **数据格式**: JSON
- **统一响应格式**: `{success, message, data}`

```json
// 成功
{ "success": true, "message": "success", "data": { /* 响应数据 */ } }
// 失败
{ "success": false, "message": "错误信息", "data": null }
```

### 错误码

| 错误码 | 说明 |
|--------|------|
| 400 | 请求参数错误 |
| 403 | 版权限制，无法获取播放链接 |
| 404 | 资源未找到 |
| 500 | 服务器内部错误 |

### 支持的平台

| value | 说明 |
|-------|------|
| `netease` | 网易云（支持搜索歌曲/歌单、下载，需 cookie 解锁 VIP 音质） |
| `qq` | QQ音乐（支持搜索歌曲/歌单、下载） |

### 音质等级

| 值 | 说明 |
|----|------|
| `standard` | 标准 (128kbps) |
| `exhigh` | 极高音质 (320kbps) |
| `lossless` | 无损 (FLAC) |
| `hires` | Hi-Res 音质 (FLAC 24bit) |
| `sky` | 沉浸环绕声 |
| `jyeffect` | 高清臻音 |
| `jymaster` | 超清母带 |
| `jysurround` | 超清环绕声 |
| `dolby` | 杜比全景声 |

---

## 接口列表

### 1. 健康检查

**`GET /health`**

```bash
curl http://localhost:5005/health
# {"status": "healthy"}
```

### 2. 获取平台列表

**`GET /platforms`**

返回后端支持的音乐平台元数据（id / name / color / description），前端从该接口读取并动态渲染下拉选项，避免硬编码平台列表。

```bash
curl http://localhost:5005/platforms
```

```json
{
  "success": true,
  "data": [
    {"id": "netease", "name": "网易云音乐",   "color": "#e72d2c", "description": "网易云音乐平台"},
    {"id": "qq",      "name": "QQ音乐",  "color": "#31c27c", "description": "QQ音乐平台"},
    {"id": "kugou",   "name": "酷狗音乐", "color": "#2a8eff", "description": "酷狗音乐平台"},
    {"id": "kuwo",    "name": "酷我音乐", "color": "#ff6600", "description": "酷我音乐平台"}
  ]
}
```

### 3. 统一搜索

**`POST /search`**

支持两种模式：
- **关键词搜索**：仅搜歌曲
- **URL 解析**：粘贴歌曲或歌单链接直接获取详情

> **歌单支持范围**：全站仅搜索模块支持歌单，且**仅限 URL 解析**（传歌单链接）。
> 关键词搜歌单、独立 /playlist 接口均已移除；`/song`、`/lyric`、下载接口仅处理单曲。

**请求参数**（JSON）：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| keyword | string | 是 | - | 搜索关键词 或 完整 URL（歌曲/歌单） |
| source | string | 否 | null | 平台过滤，null=全部 |
| quality | string | 否 | lossless | 音质偏好 |
| limit | int | 否 | 50 | 返回数量（仅关键词搜索生效） |

**响应 data**（关键词搜索，type="song"）：

```json
{
  "type": "song",
  "data": [
    {
      "_type": "song",
      "id": "123",
      "name": "有没有人告诉你",
      "artists": "陈楚生",
      "album": "快乐男声",
      "picUrl": "https://...",
      "duration": 245000,
      "source": "netease"
    }
  ],
  "warnings": []
}
```

**响应 data**（歌单 URL 解析，type="playlist"）：

```json
{
  "type": "playlist",
  "data": [ /* 曲目列表，结构与上面单曲元素相同 */ ],
  "detail": {
    "name": "歌单名",
    "creator": "创建者",
    "cover": "https://...",
    "trackCount": 50
  },
  "warnings": []
}
```

> 部分歌单（已下架 / 隐私 / 官方限制）可能返回 `trackCount` 正常但 `data` 为空，
> 这是平台官方接口的数据限制，不是解析失败。

### 4. 获取歌曲信息

**`POST /song`**

获取歌曲完整信息：**基本信息 + 播放/下载地址 + 歌词**，前端播放、悬浮球歌词展示、下载均基于此接口的返回数据。

后端 `/download/batch/start` 内部也复用 `music_service.get_song_info` 拉取同样数据来写元数据，前端不需要为下载额外传 metadata。

支持**传链接**（推荐）或**传 ID**。

**请求体**（JSON 或 form）：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| url | string | 否 | - | 完整歌曲链接（推荐，自动解析平台和 ID） |
| id / ids | string | 否 | - | 歌曲 ID |
| source | string | 否 | - | 平台（不传则从 URL 推断） |
| level | string | 否 | lossless | 音质等级 |

**响应 data**：

```json
{
  "id": "123456",
  "name": "有没有人告诉你",
  "artist": "陈楚生",
  "album": "快乐男声",
  "cover": "https://...",
  "duration": 245000,
  "url": "https://example.com/song.flac",
  "level": "lossless",
  "fileType": "flac",
  "source": "netease",
  "available": true,
  "lyric": "[00:00.00]歌词内容\n[00:05.00]..."
}
```

`available=false` 表示该歌曲因版权问题无法播放。**仅支持歌曲，不支持歌单链接**。

#### 4.1 完整响应字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` / `name` / `artist` / `album` / `cover` / `duration` | 基础 | 歌名/歌手/专辑/封面/时长（ms） |
| `url` | string | 可下载的音频 URL |
| `level` | string | **实际**拿到的音质（可能与请求音质不同） |
| `requested_level` | string | 用户请求的音质（`level` 参数原值） |
| `level_fallback` | bool | 仅当降级时为 true（实际音质 < 请求音质） |
| `fileType` | string | 文件类型（mp3 / flac / m4a） |
| `size` | int | 文件大小（字节） |
| `source` | string | 平台（netease / qq） |
| `api_source` | string | URL 数据来源（`cookie_official_eapi` / `musicdl` 等，调试用） |
| `available` | bool | 是否可播放 |
| `lyric` | string | LRC 歌词 |

#### 4.2 qualityMap 入参（可选）

`qualityMap` 是**请求参数**（非响应字段）：把搜索阶段拿到的各音质 `{quality: {br, size}}`
映射传回后端，供其选择实际可用的最佳音质。允许传 dict 或 JSON 字符串，缺省时后端直接
按 `level` 请求。

### 5. 批量下载（异步 + SSE 进度）

支持并发下载 6 首歌曲，完成后打包成 ZIP（单曲则直接返回音频文件）。
单首下载也走同一异步流程，前端不再需要单独的同步下载接口。

#### 5.1 启动任务

**`POST /download/batch/start`**

```json
{
  "items": [
    {
      "id": "123",
      "quality": "lossless",
      "source": "netease",
      "name": "歌曲名",
      "artist": "歌手",
      "album": "专辑",
      "qualityMap": { "lossless": { "size": 12345 } }
    }
  ],
  "name": "我的歌单",
  "settings": {
    "writeMetadata": true,
    "filenameFormat": "song-artist"
  }
}
```

**响应**：

```json
{
  "data": { "task_id": "task_abc123", "total": 38, "file_size": 12345678 }
}
```

#### 5.2 任务列表

**`GET /download/batch/list`** — 返回所有任务（按创建时间倒序）

#### 5.3 SSE 实时进度

**`GET /download/batch/progress/<task_id>`**

```bash
curl -N http://localhost:5005/download/batch/progress/<task_id>
```

每 0.3s 推一条：

```
data: {"status":"running","total":38,"completed":15,"failed":1,"current":"歌名","file_size":12345}
```

status 取值：`running` / `done` / `error` / `cancelled`

#### 5.4 下载完成文件

**`GET /download/batch/file/<task_id>`**

- 单曲：直接返回音频文件
- 多首：返回 ZIP 压缩包

响应头会包含 `X-Actual-Quality` / `X-Quality-Downgraded` / `X-Actual-FileType` 用于前端展示真实音质。

#### 5.5 取消/删除任务

**`DELETE /download/batch/<task_id>`**

取消进行中的任务或清理已完成的文件。

---

## HTTP 方法说明

| 方法 | 用途 | 接口 |
|------|------|------|
| GET | 只读 + 文件下载（浏览器要求） | `/health`, `/download/batch/list`, `/download/batch/progress`, `/download/batch/file` |
| POST | 复杂请求体 / 表单 | `/search`, `/song`, `/lyric`, `/download/batch/start` |
| DELETE | 资源删除 | `/download/batch/<task_id>` |


---

## 许可证

MIT
