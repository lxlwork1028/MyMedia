package com.mymedia.client.ui

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.graphics.Color
import android.media.AudioManager
import android.net.TrafficStats
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.view.GestureDetector
import android.view.MotionEvent
import android.view.View
import android.widget.PopupMenu
import android.widget.SeekBar
import android.widget.Toast
import androidx.annotation.OptIn
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.CaptionStyleCompat
import com.mymedia.client.MyMediaApp
import com.mymedia.client.R
import com.mymedia.client.data.Formatters
import com.mymedia.client.databinding.ActivityPlayerBinding
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import java.util.UUID
import kotlin.math.abs

@OptIn(UnstableApi::class)
class PlayerActivity : AppCompatActivity() {

    private lateinit var b: ActivityPlayerBinding
    private val app by lazy { MyMediaApp.instance }
    private var player: ExoPlayer? = null

    private var movieId = 0
    private var movieTitle = ""
    private var movieCode = ""
    private var streamUrl = ""
    private var hasSubtitle = false
    private var subVttUrl = ""
    private var subSrtUrl = ""
    private var resumePosSec = 0.0
    private var totalDurationHintSec = 0.0
    private var isOffline = false

    private var currentQuality = "direct"
    private var hlsSessionId = ""
    private var hlsOffsetSec = 0.0
    private var isBuffering = true
    private var lastRxBytes = 0L
    private var lastRxAtMs = 0L
    private var currentSpeedBps = 0L

    private var subtitleOn = true
    private var currentSpeed = 1.0f
    private var resizeIdx = 0
    private val resizeModes = listOf(
        AspectRatioFrameLayout.RESIZE_MODE_FIT to "适应",
        AspectRatioFrameLayout.RESIZE_MODE_ZOOM to "裁剪",
        AspectRatioFrameLayout.RESIZE_MODE_FILL to "拉伸",
    )
    private var isLandscape = true
    private var isLocked = false
    private var controlsVisible = true
    private var seekDoneOnStart = false
    private var isUserSeeking = false

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var audioManager: AudioManager
    private var maxVolume = 15

    // Gesture tracking
    private var dragMode = 0 // 0=none, 1=seek, 2=brightness, 3=volume
    private var downX = 0f
    private var downY = 0f
    private var startBrightness = 0.5f
    private var startVolume = 0
    private var startSeekMs = 0L
    private var targetSeekMs = 0L

    private val hideCtrlRunnable = Runnable { setControlsVisible(false) }
    private val hideHudRunnable = Runnable { b.tvHud.visibility = View.GONE }
    private val tickRunnable = object : Runnable {
        override fun run() {
            updateProgressUi()
            handler.postDelayed(this, 500)
        }
    }
    private val syncProgressRunnable = object : Runnable {
        override fun run() {
            pushProgress()
            handler.postDelayed(this, 10_000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityPlayerBinding.inflate(layoutInflater)
        setContentView(b.root)

        movieId = intent.getIntExtra("movie_id", 0)
        movieTitle = intent.getStringExtra("title").orEmpty()
        movieCode = intent.getStringExtra("code").orEmpty()
        streamUrl = intent.getStringExtra("stream_url").orEmpty()
        hasSubtitle = intent.getBooleanExtra("has_subtitle", false)
        subVttUrl = intent.getStringExtra("sub_vtt_url").orEmpty()
        subSrtUrl = intent.getStringExtra("sub_srt_url").orEmpty()
        resumePosSec = intent.getDoubleExtra("last_position_sec", 0.0)
        totalDurationHintSec = intent.getDoubleExtra("duration_sec", 0.0)
        isOffline = intent.getBooleanExtra("is_offline", false)

        currentQuality = if (isOffline) {
            "direct"
        } else {
            val want = if (app.prefs.activeRoute == "wan") app.prefs.defaultQualityWan else app.prefs.defaultQualityLan
            if (want != "direct" && app.prefs.serverFfmpegAvailable) want else "direct"
        }

        subtitleOn = app.prefs.defaultSubtitleOn && hasSubtitle
        currentSpeed = app.prefs.defaultSpeed
        isLandscape = app.prefs.autoLandscape

        audioManager = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        maxVolume = audioManager.getStreamMaxVolume(AudioManager.STREAM_MUSIC).coerceAtLeast(1)

        requestedOrientation = if (isLandscape) {
            ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        } else {
            ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
        }

        enterImmersive()
        setupUi()
        initPlayer()
        setupGestures()
    }

    private fun enterImmersive() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, b.root).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
    }

    private fun setupUi() {
        b.tvPlayerTitle.text = if (movieCode.isNotBlank()) "[$movieCode] $movieTitle" else movieTitle
        b.btnSubtitle.visibility = if (hasSubtitle) View.VISIBLE else View.GONE
        b.btnSubtitle.text = if (subtitleOn) "字幕:开" else "字幕:关"
        b.btnQuality.visibility = if (isOffline) View.GONE else View.VISIBLE
        b.btnQuality.text = if (currentQuality == "direct") "原画" else currentQuality
        b.btnSpeed.text = if (currentSpeed == 1.0f) "1.0x" else "${currentSpeed}x"
        b.btnRotate.text = if (isLandscape) "竖屏" else "横屏"

        b.btnPlayerBack.setOnClickListener { finish() }
        b.btnQuality.setOnClickListener { showQualityMenu() }
        b.btnPlayPause.setOnClickListener {
            player?.let { p ->
                if (p.isPlaying) p.pause() else p.play()
                resetAutoHide()
            }
        }
        b.btnRewind30.setOnClickListener { skipBy(-30_000L) }
        b.btnRewind10.setOnClickListener { skipBy(-10_000L) }
        b.btnForward10.setOnClickListener { skipBy(10_000L) }
        b.btnForward30.setOnClickListener { skipBy(30_000L) }

        // Keep bottom panel & seekbar safely above gesture navigation bar and away from cutouts
        val dp = resources.displayMetrics.density
        val minBottomPx = (26f * dp).toInt()
        val minSidePx = (20f * dp).toInt()
        ViewCompat.setOnApplyWindowInsetsListener(b.bottomCtrlBar) { v, insets ->
            val bars = insets.getInsetsIgnoringVisibility(
                WindowInsetsCompat.Type.navigationBars() or WindowInsetsCompat.Type.displayCutout()
            )
            v.setPadding(
                maxOf(minSidePx, bars.left + (10f * dp).toInt()),
                (18f * dp).toInt(),
                maxOf(minSidePx, bars.right + (10f * dp).toInt()),
                maxOf(minBottomPx, bars.bottom + (16f * dp).toInt()),
            )
            insets
        }
        ViewCompat.setOnApplyWindowInsetsListener(b.topCtrlBar) { v, insets ->
            val bars = insets.getInsetsIgnoringVisibility(
                WindowInsetsCompat.Type.statusBars() or WindowInsetsCompat.Type.displayCutout()
            )
            v.setPadding(
                maxOf((12f * dp).toInt(), bars.left + (8f * dp).toInt()),
                maxOf((12f * dp).toInt(), bars.top),
                maxOf((12f * dp).toInt(), bars.right + (8f * dp).toInt()),
                (18f * dp).toInt(),
            )
            insets
        }
        b.btnSubtitle.setOnClickListener {
            subtitleOn = !subtitleOn
            applySubtitleToggle()
            b.btnSubtitle.text = if (subtitleOn) "字幕:开" else "字幕:关"
            showHud(if (subtitleOn) "已开启中文字幕" else "已关闭字幕")
            resetAutoHide()
        }
        b.btnSpeed.setOnClickListener { showSpeedMenu() }
        b.btnResize.setOnClickListener {
            resizeIdx = (resizeIdx + 1) % resizeModes.size
            val (mode, label) = resizeModes[resizeIdx]
            b.playerView.resizeMode = mode
            b.btnResize.text = label
            showHud("画面：$label")
            resetAutoHide()
        }
        b.btnRotate.setOnClickListener {
            isLandscape = !isLandscape
            requestedOrientation = if (isLandscape) {
                ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            } else {
                ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
            }
            b.btnRotate.text = if (isLandscape) "竖屏" else "横屏"
            enterImmersive()
            resetAutoHide()
        }
        b.btnExternal.setOnClickListener { openExternal() }

        b.btnLock.setOnClickListener {
            isLocked = true
            setControlsVisible(false)
            b.btnUnlockFloat.visibility = View.VISIBLE
            showHud("屏幕已锁定")
        }
        b.btnUnlockFloat.setOnClickListener {
            isLocked = false
            b.btnUnlockFloat.visibility = View.GONE
            setControlsVisible(true)
            showHud("已解除锁定")
        }

        b.seekBar.max = 1000
        b.seekBar.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(sb: SeekBar?, progress: Int, fromUser: Boolean) {
                if (fromUser) {
                    val dur = player?.duration ?: 0L
                    if (dur > 0) {
                        val pos = (dur * progress.toLong()) / 1000L + (hlsOffsetSec * 1000.0).toLong()
                        b.tvCurTime.text = Formatters.timeMs(pos)
                        val displayDur = if (currentQuality != "direct" && totalDurationHintSec > 1.0) (totalDurationHintSec * 1000.0).toLong() else dur
                        showHud("${Formatters.timeMs(pos)} / ${Formatters.timeMs(displayDur)}", sticky = true)
                    }
                }
            }
            override fun onStartTrackingTouch(sb: SeekBar?) {
                isUserSeeking = true
                handler.removeCallbacks(hideCtrlRunnable)
            }
            override fun onStopTrackingTouch(sb: SeekBar?) {
                isUserSeeking = false
                val dur = player?.duration ?: 0L
                val p = (sb?.progress ?: 0).toLong()
                if (dur > 0) {
                    player?.seekTo((dur * p) / 1000L)
                }
                handler.removeCallbacks(hideHudRunnable)
                handler.postDelayed(hideHudRunnable, 600)
                resetAutoHide()
            }
        })

        // Crisp readable subtitle style
        b.playerView.subtitleView?.apply {
            setStyle(
                CaptionStyleCompat(
                    Color.WHITE,
                    Color.parseColor("#88000000"),
                    Color.TRANSPARENT,
                    CaptionStyleCompat.EDGE_TYPE_OUTLINE,
                    Color.BLACK,
                    null,
                )
            )
            setFractionalTextSize(0.055f)
        }
    }

    private fun initPlayer() {
        val loadControl = DefaultLoadControl.Builder()
            .setBufferDurationsMs(15_000, 60_000, 1_500, 3_000)
            .build()

        val httpFactory = OkHttpDataSource.Factory(app.api.streamClient)
            .setUserAgent("MyMediaAndroid/1.1 ExoPlayer")
        // DefaultDataSource wraps OkHttp so both http(s):// streams and local file:// offline videos work!
        val dsFactory = DefaultDataSource.Factory(this, httpFactory)

        val exo = ExoPlayer.Builder(this)
            .setMediaSourceFactory(DefaultMediaSourceFactory(dsFactory))
            .setLoadControl(loadControl)
            .build()
        player = exo
        b.playerView.player = exo
        exo.playbackParameters = PlaybackParameters(currentSpeed)

        lastRxBytes = TrafficStats.getUidRxBytes(Process.myUid()).coerceAtLeast(0L)
        lastRxAtMs = System.currentTimeMillis()
        applySubtitleToggle()
        loadMediaSource(currentQuality, resumePosSec)

        exo.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) {
                isBuffering = (state == Player.STATE_BUFFERING)
                b.bufferingBox.visibility = if (isBuffering) View.VISIBLE else View.GONE
                if (isBuffering) updateBufferInfoText()
                if (state == Player.STATE_READY && !seekDoneOnStart) {
                    seekDoneOnStart = true
                    if (currentQuality == "direct") {
                        val durMs = exo.duration
                        if (resumePosSec > 10.0 && (durMs <= 0 || resumePosSec * 1000.0 < durMs - 15_000)) {
                            exo.seekTo((resumePosSec * 1000.0).toLong())
                            showHud("从 ${Formatters.timeSec(resumePosSec)} 继续播放")
                        }
                    } else if (hlsOffsetSec > 10.0) {
                        showHud("从 ${Formatters.timeSec(hlsOffsetSec)} 继续播放（$currentQuality）")
                    }
                }
            }

            override fun onIsPlayingChanged(isPlaying: Boolean) {
                b.btnPlayPause.setImageResource(if (isPlaying) R.drawable.ic_pause else R.drawable.ic_play)
            }

            override fun onPlayerError(error: PlaybackException) {
                isBuffering = false
                b.bufferingBox.visibility = View.GONE
                val tip = if (currentQuality != "direct") {
                    "转码播放失败（${error.errorCodeName}），可点右上角画质切回「原画」或「外播」"
                } else {
                    "播放失败（${error.errorCodeName}），可点右上角画质切换「720p」转码或「外播」"
                }
                Toast.makeText(this@PlayerActivity, tip, Toast.LENGTH_LONG).show()
                setControlsVisible(true)
            }
        })

        if (!isOffline) {
            lifecycleScope.launch { app.api.markPlayed(movieId) }
        }
        handler.post(tickRunnable)
        handler.postDelayed(syncProgressRunnable, 10_000)
        resetAutoHide()
    }

    private fun loadMediaSource(quality: String, startSec: Double) {
        val exo = player ?: return
        val oldSid = hlsSessionId
        hlsSessionId = ""
        if (oldSid.isNotBlank()) {
            CoroutineScope(Dispatchers.IO).launch { app.api.stopTranscode(oldSid) }
        }

        currentQuality = quality
        b.btnQuality.text = if (quality == "direct") "原画" else quality
        isBuffering = true
        b.bufferingBox.visibility = View.VISIBLE

        val itemBuilder = if (quality == "direct" || isOffline) {
            hlsOffsetSec = 0.0
            resumePosSec = startSec
            seekDoneOnStart = false
            MediaItem.Builder().setUri(Uri.parse(streamUrl))
        } else {
            val sid = "a" + UUID.randomUUID().toString().replace("-", "").take(12)
            hlsSessionId = sid
            hlsOffsetSec = startSec.coerceAtLeast(0.0)
            resumePosSec = hlsOffsetSec
            seekDoneOnStart = false
            val url = app.api.hlsUrl(movieId, quality, hlsOffsetSec, sid)
            MediaItem.Builder()
                .setUri(Uri.parse(url))
                .setMimeType(MimeTypes.APPLICATION_M3U8)
        }

        if (hasSubtitle && subVttUrl.isNotBlank()) {
            val subCfg = MediaItem.SubtitleConfiguration.Builder(Uri.parse(subVttUrl))
                .setMimeType(MimeTypes.TEXT_VTT)
                .setLanguage("zh")
                .setLabel("中文字幕")
                .setSelectionFlags(C.SELECTION_FLAG_DEFAULT)
                .build()
            itemBuilder.setSubtitleConfigurations(listOf(subCfg))
        }

        updateBufferInfoText()
        exo.setMediaItem(itemBuilder.build())
        exo.prepare()
        exo.playWhenReady = true
    }

    private fun skipBy(deltaMs: Long) {
        val exo = player ?: return
        val dur = exo.duration
        val next = if (dur > 0) {
            (exo.currentPosition + deltaMs).coerceIn(0L, dur)
        } else {
            (exo.currentPosition + deltaMs).coerceAtLeast(0L)
        }
        exo.seekTo(next)
        val absMs = next + (hlsOffsetSec * 1000.0).toLong()
        b.tvCurTime.text = Formatters.timeMs(absMs)
        if (dur > 0) {
            b.seekBar.progress = ((next * 1000L) / dur).toInt().coerceIn(0, 1000)
        }
        val secLabel = kotlin.math.abs(deltaMs / 1000L)
        val prefix = if (deltaMs < 0) "快退 ${secLabel} 秒" else "快进 ${secLabel} 秒"
        showHud("$prefix · ${Formatters.timeMs(absMs)}")
        resetAutoHide()
    }

    private fun showQualityMenu() {
        val opts = listOf(
            "direct" to "原画 (直链)",
            "1080p" to "1080p (转码)",
            "720p" to "720p (转码·推荐)",
            "480p" to "480p (转码)",
            "360p" to "360p (转码)",
        )
        val pm = PopupMenu(this, b.btnQuality)
        opts.forEachIndexed { idx, p -> pm.menu.add(0, idx, idx, p.second) }
        pm.setOnMenuItemClickListener { item ->
            val q = opts[item.itemId].first
            if (q == currentQuality) return@setOnMenuItemClickListener true
            val curAbs = hlsOffsetSec + ((player?.currentPosition ?: 0L) / 1000.0)
            if (q != "direct" && !app.prefs.serverFfmpegAvailable) {
                // Re-check server status live instead of blocking on a stale local cache!
                showHud("正在检测服务端转码...", sticky = true)
                lifecycleScope.launch {
                    try {
                        app.api.fetchStatus()
                    } catch (_: Exception) {
                    }
                    if (!app.prefs.serverFfmpegAvailable) {
                        Toast.makeText(this@PlayerActivity, "服务端未检测到 FFmpeg，请确认 tools\\ffmpeg.exe 已部署并重启服务端", Toast.LENGTH_LONG).show()
                        handler.post(hideHudRunnable)
                    } else {
                        loadMediaSource(q, curAbs)
                        showHud("正在切换：$q 转码...")
                    }
                }
                resetAutoHide()
                return@setOnMenuItemClickListener true
            }
            loadMediaSource(q, curAbs)
            showHud(if (q == "direct") "已切换：原画直链" else "正在切换：$q 转码...")
            resetAutoHide()
            true
        }
        pm.show()
    }

    private fun updateBufferInfoText() {
        val qLabel = if (currentQuality == "direct") "原画" else "$currentQuality 转码"
        val stage = if (currentQuality != "direct" && (player?.currentPosition ?: 0L) < 1000L) {
            "正在启动转码"
        } else {
            "正在缓冲"
        }
        val spd = Formatters.bytes(currentSpeedBps) + "/s"
        b.tvBufferInfo.text = "$stage（$qLabel）· $spd"
    }

    private fun applySubtitleToggle() {
        val exo = player ?: return
        val params = exo.trackSelectionParameters.buildUpon()
            .setTrackTypeDisabled(C.TRACK_TYPE_TEXT, !subtitleOn)
        if (subtitleOn) {
            params.setPreferredTextLanguage("zh")
        }
        exo.trackSelectionParameters = params.build()
    }

    private fun showSpeedMenu() {
        val speeds = listOf(0.75f, 1.0f, 1.25f, 1.5f, 2.0f)
        val pm = PopupMenu(this, b.btnSpeed)
        speeds.forEachIndexed { idx, sp -> pm.menu.add(0, idx, idx, "${sp}x") }
        pm.setOnMenuItemClickListener { item ->
            currentSpeed = speeds[item.itemId]
            player?.playbackParameters = PlaybackParameters(currentSpeed)
            b.btnSpeed.text = "${currentSpeed}x"
            showHud("倍速：${currentSpeed}x")
            resetAutoHide()
            true
        }
        pm.show()
    }

    private fun openExternal() {
        try {
            val i = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(Uri.parse(streamUrl), "video/*")
                putExtra("title", if (movieCode.isNotBlank()) "[$movieCode] $movieTitle" else movieTitle)
                if (hasSubtitle && subSrtUrl.isNotBlank()) {
                    val subUri = Uri.parse(subSrtUrl)
                    putExtra("subs", arrayOf(subUri))
                    putExtra("subtitles_location", subUri.toString())
                }
            }
            startActivity(Intent.createChooser(i, "选择外部播放器"))
        } catch (_: Exception) {
            Toast.makeText(this, "未找到外部视频播放器", Toast.LENGTH_SHORT).show()
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun setupGestures() {
        val detector = GestureDetector(this, object : GestureDetector.SimpleOnGestureListener() {
            override fun onSingleTapConfirmed(e: MotionEvent): Boolean {
                if (isLocked) {
                    b.btnUnlockFloat.visibility = if (b.btnUnlockFloat.visibility == View.VISIBLE) View.GONE else View.VISIBLE
                } else {
                    setControlsVisible(!controlsVisible)
                }
                return true
            }

            override fun onDoubleTap(e: MotionEvent): Boolean {
                if (isLocked) return true
                val exo = player ?: return true
                val w = b.gestureOverlay.width.coerceAtLeast(1)
                if (e.x < w * 0.35f) {
                    val next = (exo.currentPosition - 10_000L).coerceAtLeast(0L)
                    exo.seekTo(next)
                    showHud("快退 10 秒")
                } else if (e.x > w * 0.65f) {
                    val dur = if (exo.duration > 0) exo.duration else Long.MAX_VALUE
                    val next = (exo.currentPosition + 10_000L).coerceAtMost(dur)
                    exo.seekTo(next)
                    showHud("快进 10 秒")
                } else {
                    if (exo.isPlaying) exo.pause() else exo.play()
                }
                return true
            }
        })

        b.gestureOverlay.setOnTouchListener { _, ev ->
            if (isLocked) {
                detector.onTouchEvent(ev)
                return@setOnTouchListener true
            }
            detector.onTouchEvent(ev)
            val exo = player ?: return@setOnTouchListener true
            val w = b.gestureOverlay.width.coerceAtLeast(1).toFloat()
            val h = b.gestureOverlay.height.coerceAtLeast(1).toFloat()

            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    dragMode = 0
                    downX = ev.x
                    downY = ev.y
                    startBrightness = window.attributes.screenBrightness.let { if (it < 0f) 0.5f else it }
                    startVolume = audioManager.getStreamVolume(AudioManager.STREAM_MUSIC)
                    startSeekMs = exo.currentPosition
                    targetSeekMs = startSeekMs
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = ev.x - downX
                    val dy = ev.y - downY
                    if (dragMode == 0 && (abs(dx) > 28f || abs(dy) > 28f)) {
                        dragMode = if (abs(dx) > abs(dy)) 1 else if (downX < w * 0.5f) 2 else 3
                    }
                    when (dragMode) {
                        1 -> {
                            val dur = exo.duration
                            if (dur > 0) {
                                val deltaMs = ((dx / w) * 120_000f).toLong()
                                targetSeekMs = (startSeekMs + deltaMs).coerceIn(0L, dur)
                                val sign = if (deltaMs >= 0) "+" else "-"
                                showHud("${Formatters.timeMs(targetSeekMs)} / ${Formatters.timeMs(dur)} ($sign${Formatters.timeMs(abs(deltaMs))})", sticky = true)
                            }
                        }
                        2 -> {
                            val next = (startBrightness + (-dy / h) * 1.2f).coerceIn(0.05f, 1.0f)
                            val lp = window.attributes
                            lp.screenBrightness = next
                            window.attributes = lp
                            showHud("亮度 ${(next * 100).toInt()}%", sticky = true)
                        }
                        3 -> {
                            val delta = ((-dy / h) * maxVolume * 1.2f).toInt()
                            val next = (startVolume + delta).coerceIn(0, maxVolume)
                            audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, next, 0)
                            showHud("音量 ${(next * 100 / maxVolume)}%", sticky = true)
                        }
                    }
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (dragMode == 1 && exo.duration > 0) {
                        exo.seekTo(targetSeekMs)
                    }
                    if (dragMode != 0) {
                        handler.removeCallbacks(hideHudRunnable)
                        handler.postDelayed(hideHudRunnable, 700)
                    }
                    dragMode = 0
                }
            }
            true
        }
    }

    private fun setControlsVisible(show: Boolean) {
        controlsVisible = show
        b.controlsOverlay.visibility = if (show) View.VISIBLE else View.GONE
        handler.removeCallbacks(hideCtrlRunnable)
        if (show) {
            handler.postDelayed(hideCtrlRunnable, 4500)
        }
    }

    private fun resetAutoHide() {
        handler.removeCallbacks(hideCtrlRunnable)
        if (controlsVisible) {
            handler.postDelayed(hideCtrlRunnable, 4500)
        }
    }

    private fun showHud(text: String, sticky: Boolean = false) {
        b.tvHud.text = text
        b.tvHud.visibility = View.VISIBLE
        handler.removeCallbacks(hideHudRunnable)
        if (!sticky) {
            handler.postDelayed(hideHudRunnable, 1100)
        }
    }

    private fun updateProgressUi() {
        val now = System.currentTimeMillis()
        val rx = TrafficStats.getUidRxBytes(Process.myUid()).coerceAtLeast(0L)
        val dt = now - lastRxAtMs
        if (dt >= 900L && lastRxBytes > 0L && rx >= lastRxBytes) {
            currentSpeedBps = ((rx - lastRxBytes) * 1000L) / dt
            lastRxBytes = rx
            lastRxAtMs = now
        } else if (lastRxBytes == 0L) {
            lastRxBytes = rx
            lastRxAtMs = now
        }
        if (isBuffering) {
            updateBufferInfoText()
        }

        val exo = player ?: return
        val dur = exo.duration
        val pos = exo.currentPosition
        val buf = exo.bufferedPosition
        if (dur > 0) {
            if (!isUserSeeking) {
                b.tvCurTime.text = Formatters.timeMs(pos + (hlsOffsetSec * 1000.0).toLong())
                b.seekBar.progress = ((pos * 1000L) / dur).toInt().coerceIn(0, 1000)
            }
            val displayDur = if (currentQuality != "direct" && totalDurationHintSec > 1.0) {
                (totalDurationHintSec * 1000.0).toLong()
            } else {
                dur
            }
            b.tvTotalTime.text = Formatters.timeMs(displayDur)
            b.seekBar.secondaryProgress = ((buf * 1000L) / dur).toInt().coerceIn(0, 1000)
        }
    }

    private fun pushProgress() {
        val exo = player ?: return
        val posSec = hlsOffsetSec + (exo.currentPosition / 1000.0)
        val durSec = if (currentQuality != "direct" && totalDurationHintSec > 1.0) {
            totalDurationHintSec
        } else if (exo.duration > 0) {
            exo.duration / 1000.0
        } else {
            0.0
        }
        if (movieId > 0 && posSec > 1.0) {
            app.downloads.updateLocalProgress(movieId, posSec, durSec)
            if (!isOffline) {
                lifecycleScope.launch { app.api.updateProgress(movieId, posSec, durSec) }
            }
        }
    }

    override fun onPause() {
        super.onPause()
        pushProgress()
        player?.pause()
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        pushProgress()
        val oldSid = hlsSessionId
        hlsSessionId = ""
        if (oldSid.isNotBlank()) {
            CoroutineScope(Dispatchers.IO).launch { app.api.stopTranscode(oldSid) }
        }
        player?.release()
        player = null
        super.onDestroy()
    }
}
