# LiveStream API

基于 GitHub Actions + GitHub Pages 的静态直播源解析与发布项目。Actions 每 10 分钟运行一次，解析配置的频道，验证 HLS 播放列表，并更新 JSON / URL 文本 / M3U 文件。

> 请只配置你有权访问、使用和再分发的官方或获授权直播源。此项目不提供盗播源，也不绕过登录、付费、地域限制、DRM 或其他访问控制。页面能解析出 URL 不代表该 URL 可以公开再分发。

## 功能

- CCTV 官方页面解析：提取页面中的 HLS 地址；若页面包含 CNTV `pid/guid`，尝试调用公开的视频调度接口读取 `hls_url`。
- 通用网页解析：从公开页面 HTML / JavaScript 中提取 `.m3u8`。
- M3U 导入：可添加自己维护且有权使用的远程 M3U 列表。
- HLS 校验：请求播放列表并检查 `#EXTM3U`。
- 失败回退：解析失败时保留上一轮有效地址，状态标记为 `stale`。
- 输出 JSON、单频道 URL 文本和 M3U 播放列表。

## 快速部署

1. 在 GitHub 新建一个空仓库，例如 `LiveStream-API`。
2. 将本项目全部文件上传到仓库根目录。
3. 打开仓库 **Settings → Pages → Build and deployment**，将 Source 设为 **GitHub Actions**。
4. 打开 **Settings → Actions → General → Workflow permissions**，允许工作流读写仓库内容（若组织策略允许）。
5. 打开 **Actions**，运行 `Update live stream API`，检查日志和 `api/status.json`。
6. 成功部署后，Pages 地址通常为 `https://<用户名>.github.io/<仓库名>/`。

定时任务使用 UTC 的 `*/10 * * * *`，即每 10 分钟触发。GitHub Actions 定时任务可能排队或延迟，不是严格实时 SLA；首次运行建议手动触发。

## API 路径

假设 Pages 根地址为 `https://<用户名>.github.io/LiveStream-API`：

| 地址                     | 内容            |
| ---------------------- | ------------- |
| `/live.json`           | 全部频道 JSON     |
| `/channels/cctv1.json` | 单频道 JSON      |
| `/url/cctv1.txt`       | 纯文本 M3U8 URL  |
| `/live.m3u`            | M3U 播放列表      |
| `/status.json`         | 最近一次更新状态与失败清单 |

GitHub Pages 是静态托管，因此这里的 API 是静态文件 API，不是实时执行解析的 HTTP 服务。

## 添加卫视 / 其他频道

编辑 `config/channels.json` 的 `channels` 数组。支持三类：

### 1. 直接直播地址

```json
{
  "id": "hunan-tv",
  "name": "湖南卫视",
  "group": "卫视频道",
  "kind": "direct",
  "url": "https://your-authorized-host.example/live/index.m3u8"
}
```

### 2. 可公开访问的网页中嵌入 M3U8

```json
{
  "id": "example-tv",
  "name": "示例频道",
  "group": "其他频道",
  "kind": "page",
  "page_url": "https://example.org/live-page"
}
```

### 3. 导入自己维护的 M3U 列表

在 `m3u_sources` 数组添加：

```json
{
  "id": "my-authorized-list",
  "group": "卫视频道",
  "url": "https://example.org/my-authorized-list.m3u"
}
```

导入列表中的每个频道会生成 `my-authorized-list-1` 等 ID。若需要稳定且自定义的频道 ID，建议改用 `channels` 中的 `direct` 配置。

## 本地运行

```bash
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python parser/update.py
```

## 重要限制

- CCTV 各频道页面结构、播放器脚本和播放策略可能不同；配置中的页面 URL 是解析入口，不保证每个频道都能在 GitHub Actions 网络环境下返回可播放流。
- 某些地址带短期 token、地区限制、Referer / Cookie 要求，或者 DRM；这类源可能在 Actions 中验证失败或无法在你的播放器中播放。
- Actions 的运行出口网络与用户所在地区不同，验证成功也不代表所有地区都能播放。
- 当前校验只确认 HTTP 可访问且响应像 HLS 播放列表，不保证后续 TS/fMP4 分片都能播放。
- 如果解析失败，检查 `api/status.json` 和 Actions 日志。不要把失败频道标记为可用。
- 公共 GitHub 仓库中的 JSON 会公开直播地址；不要将私有 token、Cookie 或账号凭据写入配置或提交记录。

## CCTV-1 单频道验证（建议先执行）

仓库上传后，打开 GitHub 仓库的 **Actions → Test CCTV-1 resolver → Run workflow**。  
这个工作流只请求 CCTV-1 官方直播页面，尝试提取页面内的 HLS 地址，并实际请求  
M3U8 内容验证 `#EXTM3U`。验证失败时会在日志中显示失败原因，不会部署或覆盖正式 API。
