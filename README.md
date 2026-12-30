# MyMedia 私人影音库 小姐姐的完美大房子

便携、免安装的局域网/外网个人影音库，包含 **Windows 单文件服务端（v1.5.1）** 与 **原生 Android 客户端（v1.4.2）**。

## 目录结构

- `server/`：Python 服务端与 Web 前端源码（内置 `hls.min.js`，纯明文 `config.ini` 配置）
- `android/`：Kotlin + Material 3 + Media3 ExoPlayer 原生安卓客户端源码

## 核心功能

### 服务端（`server/`，v1.5.1）
- **免安装单文件运行**：所有配置明文存于运行目录 `config.ini`，首次启动引导设置账号密码与媒体目录。
- **临时用户与权限隔离**：在设置「临时用户」页签中可新增、编辑、启用/禁用、删除及一键 `+7天` 延期临时账号，支持随机密码、备注、复制分享信息与多种有效期预设（1 小时～30 天 / 自定义 / 永久）；所有信息明文存于 `config.ini` 的 `[temp_users]`。临时用户仅可浏览、播放、加载字幕与记录进度，管理接口严格返回 `403`，禁用或过期立即失效。
- **Web 媒体库与分类**：按演员（圆角方形头像、支持合并与别名记忆）、片商、系列、标签、收藏影片、中文字幕筛选；桌面端铺满宽屏，手机端侧栏可折叠并支持旋转全屏。
- **刮削与字幕**：对接 MetaTube（支持代理配置），刮削信息与海报统一存放于媒体目录 `/info/` 下；支持自动/手动导入与 ZIP 备份恢复、简体中文翻译、严格中文字幕校验刮削。
- **DLNA / UPnP 与鉴权**：可对接 Kodi / VLC 等播放器，支持可选 HTTP Basic Auth / Session Cookie 保护视频与字幕直链（`[dlna] require_auth`）。
- **FFmpeg 实时 HLS 转码与无损 `faststart`**：
  - 自动探测硬件编码器：`h264_qsv`（Intel QuickSync，适配 J4125 等核显）→ `h264_nvenc` → `h264_amf` → `libx264`。
  - 提供 `原画 (直链)` / `1080p` / `720p` / `480p` / `360p` 随时切换并保留进度，空闲 90 秒自动回收进程与切片。
  - 无损 MP4 `faststart` 检测与优化（单片 / 一键批量将 `moov` 移至文件头）。

### Android 客户端（`android/`，v1.4.2）
- **双线路自动切换**：支持局域网 IP、外网 DDNS 域名及 SSDP 局域网自动发现，`auto / lan / wan` 三模式切换。
- **ExoPlayer 播放**：支持 `原画` 与 HLS 转码画质切换、缓冲状态与实时网速显示、倍速、可见快退/快进按钮（`« 30s` / `‹ 10s` / `10s ›` / `30s »`）、抬高并加大触控热区的 `SeekBar` 进度条（适配底部手势条与刘海安全区）、手势快进/亮度/音量、中文字幕、外播（MX/VLC）。
- **离线缓存持久化**：保存于共享目录 `/Movies/MyMedia/`（含 `.nomedia`，升级或卸载重装不丢失缓存），支持断点续传。
- **本地隐私锁**：可选本机加盐 SHA-256 应用锁与防截屏，切回后台 15 秒自动锁定。

## 快速使用（Releases 下载）

前往本仓库 **Releases** 下载最新版本：
- **`MyMedia.exe`**（服务端 v1.5.1，已内置 MetaTube 与离线 `hls.min.js`）
- **`MyMedia-v1.4.2.apk`**（Android 客户端 v1.4.2）

### 启用 FFmpeg 转码与 faststart（可选）
因单文件体积超过 GitHub 100 MB 限制，请自行从官方下载 Windows 静态版 FFmpeg Essentials（<https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip>），解压出 `ffmpeg.exe` 与 `ffprobe.exe` 放入 `MyMedia.exe` 同目录的 `tools\` 文件夹下（`tools\ffmpeg.exe`、`tools\ffprobe.exe`），软件会自动识别。

## 从源码构建

### 服务端
1. 安装 Python 3.12 与 PyInstaller（`pip install pyinstaller`）。
2. 将 `metatube-server.exe` 放到 `server/bin/metatube-server.exe`。
3. 在 `server/` 目录执行：`pyinstaller --noconfirm --clean MyMedia.spec`。

### Android 客户端
1. 使用 JDK 17、Gradle 8.7、Android SDK 34（`compileSdk = 34`）。
2. 在 `android/` 目录配置 `local.properties`（指向你的 `sdk.dir`）后执行：`gradle assembleDebug`。

## 安全提示
请勿提交 `config.ini`、`data/`、`info/`、`local.properties` 或任何真实账号密码/域名到公开仓库。
