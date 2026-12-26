package com.mymedia.client.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import coil.load
import com.google.android.material.chip.Chip
import com.mymedia.client.MyMediaApp
import com.mymedia.client.R
import com.mymedia.client.data.DownloadItem
import com.mymedia.client.data.Formatters
import com.mymedia.client.data.Movie
import com.mymedia.client.databinding.ActivityDetailBinding
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import java.io.File

class DetailActivity : AppCompatActivity() {

    private lateinit var b: ActivityDetailBinding
    private val app by lazy { MyMediaApp.instance }
    private var movieId: Int = 0
    private var currentMovie: Movie? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityDetailBinding.inflate(layoutInflater)
        setContentView(b.root)

        movieId = intent.getIntExtra("movie_id", 0)
        b.btnBack.setOnClickListener { finish() }

        b.btnFavorite.setOnClickListener {
            val m = currentMovie ?: return@setOnClickListener
            b.btnFavorite.isEnabled = false
            lifecycleScope.launch {
                try {
                    val newState = app.api.toggleFavorite(m.id)
                    currentMovie = m.copy(isFavorite = newState)
                    updateFavoriteButton(newState)
                    Toast.makeText(
                        this@DetailActivity,
                        if (newState) "已加入收藏" else "已取消收藏",
                        Toast.LENGTH_SHORT
                    ).show()
                } catch (e: Exception) {
                    Toast.makeText(this@DetailActivity, "操作失败：${e.message}", Toast.LENGTH_SHORT).show()
                } finally {
                    b.btnFavorite.isEnabled = true
                }
            }
        }

        b.btnPlay.setOnClickListener {
            currentMovie?.let { m ->
                val dl = app.downloads.get(m.id)
                if (dl != null && dl.isVideoReady) {
                    val hasLocalSub = dl.subPath.isNotBlank() && File(dl.subPath).isFile
                    startActivity(
                        Intent(this, PlayerActivity::class.java)
                            .putExtra("movie_id", m.id)
                            .putExtra("title", m.displayTitle)
                            .putExtra("code", m.code)
                            .putExtra("stream_url", Uri.fromFile(File(dl.videoPath)).toString())
                            .putExtra("has_subtitle", hasLocalSub)
                            .putExtra("sub_vtt_url", if (hasLocalSub) Uri.fromFile(File(dl.subPath)).toString() else "")
                            .putExtra("sub_srt_url", "")
                            .putExtra("last_position_sec", maxOf(m.lastPosition, dl.lastPositionSec))
                            .putExtra("is_offline", true)
                    )
                } else {
                    startActivity(
                        Intent(this, PlayerActivity::class.java)
                            .putExtra("movie_id", m.id)
                            .putExtra("title", m.displayTitle)
                            .putExtra("code", m.code)
                            .putExtra("stream_url", app.api.streamUrl(m))
                            .putExtra("has_subtitle", m.hasSubtitle)
                            .putExtra("sub_vtt_url", if (m.hasSubtitle) app.api.subtitleVttUrl(m) else "")
                            .putExtra("sub_srt_url", if (m.hasSubtitle) app.api.subtitleSrtUrl(m) else "")
                            .putExtra("last_position_sec", m.lastPosition)
                            .putExtra("duration_sec", if (m.durationSec > 0) m.durationSec else m.runtime * 60.0)
                            .putExtra("is_offline", false)
                    )
                }
            }
        }

        b.btnCacheDownload.setOnClickListener {
            val m = currentMovie ?: return@setOnClickListener
            val dl = app.downloads.get(m.id)
            when (dl?.status) {
                "completed" -> {
                    startActivity(
                        Intent(this, MainActivity::class.java)
                            .putExtra("open_tab", R.id.tab_downloads)
                            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    )
                }
                "downloading", "queued" -> {
                    app.downloads.pause(m.id)
                    Toast.makeText(this, "已暂停下载", Toast.LENGTH_SHORT).show()
                }
                "paused", "failed" -> {
                    app.downloads.resume(m.id)
                    Toast.makeText(this, "已恢复下载", Toast.LENGTH_SHORT).show()
                }
                else -> {
                    if (!app.downloads.hasPersistentStorageAccess() && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                        AlertDialog.Builder(this)
                            .setTitle("保留离线缓存权限提示")
                            .setMessage("开启「所有文件访问权限」后，缓存的视频会保存到 /Movies/MyMedia/（不会出现在相册），以后升级或卸载重装 App 也不会丢失缓存。")
                            .setPositiveButton("去开启权限") { _, _ ->
                                try {
                                    startActivity(
                                        Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION).apply {
                                            data = Uri.parse("package:$packageName")
                                        }
                                    )
                                } catch (_: Exception) {
                                    startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
                                }
                            }
                            .setNeutralButton("暂存私有目录") { _, _ ->
                                app.downloads.enqueue(m)
                                Toast.makeText(this, "已加入下载队列（卸载会清除）", Toast.LENGTH_SHORT).show()
                            }
                            .setNegativeButton("取消", null)
                            .show()
                    } else {
                        app.downloads.enqueue(m)
                        Toast.makeText(this, "已加入离线缓存队列（可在「已下载」查看进度）", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        }

        lifecycleScope.launch {
            app.downloads.itemsFlow.collectLatest { list ->
                val dl = list.firstOrNull { it.movieId == movieId }
                updateDownloadButton(dl)
            }
        }

        b.btnExternalPlay.setOnClickListener {
            currentMovie?.let { openExternalPlayer(it) }
        }

        b.btnCopyUrl.setOnClickListener {
            currentMovie?.let { m ->
                val url = app.api.streamUrl(m)
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("MyMedia Stream", url))
                Toast.makeText(this, "已复制播放直链", Toast.LENGTH_SHORT).show()
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (app.downloads.hasPersistentStorageAccess()) {
            app.downloads.refreshStorageAndReload()
        }
        if (movieId > 0) loadDetail()
    }

    private fun loadDetail() {
        lifecycleScope.launch {
            try {
                val m = app.api.fetchMovieDetail(movieId)
                currentMovie = m
                bindMovie(m)
            } catch (e: Exception) {
                Toast.makeText(this@DetailActivity, "加载详情失败：${e.message}", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun bindMovie(m: Movie) {
        if (m.hasFanart) b.ivFanart.load(app.api.fanartUrl(m))
        else if (m.hasPoster) b.ivFanart.load(app.api.posterUrl(m))

        if (m.hasPoster) b.ivPoster.load(app.api.posterUrl(m))

        b.tvCode.text = m.code.ifBlank { "未识别番号" }
        b.tvTitle.text = m.displayTitle
        if (m.originalTitle.isNotBlank() && m.originalTitle != m.displayTitle) {
            b.tvOrigTitle.visibility = View.VISIBLE
            b.tvOrigTitle.text = "原名：${m.originalTitle}"
        } else {
            b.tvOrigTitle.visibility = View.GONE
        }

        b.badgeSub.visibility = if (m.showSubBadge) View.VISIBLE else View.GONE
        if (m.quality.isNotBlank()) {
            b.badgeQuality.visibility = View.VISIBLE
            b.badgeQuality.text = m.quality
        } else {
            b.badgeQuality.visibility = View.GONE
        }

        b.btnPlay.text = if (app.downloads.get(m.id)?.isVideoReady == true) {
            "离线播放（已缓存）"
        } else if (m.lastPosition > 10.0) {
            "继续播放 (${Formatters.timeSec(m.lastPosition)})"
        } else {
            "立即播放"
        }
        updateDownloadButton(app.downloads.get(m.id))
        updateFavoriteButton(m.isFavorite)

        val lines = mutableListOf<String>()
        if (m.releaseDate.isNotBlank()) lines.add("发行日期：${m.releaseDate}")
        if (m.runtime > 0) lines.add("时长：${m.runtime} 分钟")
        if (m.score > 0.0) lines.add("评分：★ ${String.format("%.1f", m.score)}")
        lines.add("文件大小：${Formatters.bytes(m.fileSize)}")
        if (m.maker.isNotBlank()) lines.add("片商：${m.maker}")
        if (m.series.isNotBlank()) lines.add("系列：${m.series}")
        if (m.director.isNotBlank()) lines.add("导演：${m.director}")
        if (m.hasSubtitle) lines.add("字幕：已挂载中文字幕${if (m.subtitleSource.isNotBlank()) "（${m.subtitleSource}）" else ""}")
        b.tvMeta.text = lines.joinToString("  ·  ")

        b.tvSummary.text = m.summary.ifBlank { "暂无简介" }

        b.cgActors.removeAllViews()
        if (m.actors.isEmpty()) {
            val c = Chip(this).apply {
                text = "暂无演员信息"
                isEnabled = false
            }
            b.cgActors.addView(c)
        } else {
            m.actors.forEach { a ->
                val chip = Chip(this).apply {
                    text = a.name
                    setChipBackgroundColorResource(R.color.surface_2)
                    setTextColor(getColor(R.color.text_primary))
                    setOnClickListener {
                        startActivity(
                            Intent(this@DetailActivity, MainActivity::class.java)
                                .putExtra("filter_actor", a.name)
                                .putExtra("filter_actor_id", a.id)
                                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                        )
                    }
                }
                b.cgActors.addView(chip)
            }
        }

        b.cgGenres.removeAllViews()
        if (m.genres.isEmpty()) {
            b.tvGenresLabel.visibility = View.GONE
            b.cgGenres.visibility = View.GONE
        } else {
            b.tvGenresLabel.visibility = View.VISIBLE
            b.cgGenres.visibility = View.VISIBLE
            m.genres.forEach { g ->
                val chip = Chip(this).apply {
                    text = g
                    setChipBackgroundColorResource(R.color.surface_2)
                    setTextColor(getColor(R.color.text_muted))
                    setOnClickListener {
                        startActivity(
                            Intent(this@DetailActivity, MainActivity::class.java)
                                .putExtra("filter_genre", g)
                                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                        )
                    }
                }
                b.cgGenres.addView(chip)
            }
        }

        b.tvFileInfo.text = "文件：${m.fileName}\n刮削来源：${m.provider.ifBlank { "-" }}"
    }

    private fun updateFavoriteButton(fav: Boolean) {
        if (fav) {
            b.btnFavorite.text = "♥ 已收藏"
            b.btnFavorite.setTextColor(android.graphics.Color.parseColor("#FDA4AF"))
            b.btnFavorite.strokeColor = android.content.res.ColorStateList.valueOf(android.graphics.Color.parseColor("#F43F5E"))
        } else {
            b.btnFavorite.text = "♡ 收藏"
            b.btnFavorite.setTextColor(getColor(R.color.text_primary))
            b.btnFavorite.strokeColor = android.content.res.ColorStateList.valueOf(getColor(R.color.border_strong))
        }
    }

    private fun updateDownloadButton(dl: DownloadItem?) {
        when (dl?.status) {
            "completed" -> b.btnCacheDownload.text = "已缓存"
            "downloading" -> b.btnCacheDownload.text = "下载中 ${dl.progressPercent}%"
            "queued" -> b.btnCacheDownload.text = "等待中"
            "paused" -> b.btnCacheDownload.text = "继续 ${dl.progressPercent}%"
            "failed" -> b.btnCacheDownload.text = "重试下载"
            else -> b.btnCacheDownload.text = "缓存下载"
        }
    }

    private fun openExternalPlayer(m: Movie) {
        try {
            val streamUri = Uri.parse(app.api.streamUrl(m))
            val i = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(streamUri, "video/*")
                putExtra("title", if (m.code.isNotBlank()) "[${m.code}] ${m.displayTitle}" else m.displayTitle)
                if (m.hasSubtitle) {
                    val subUri = Uri.parse(app.api.subtitleSrtUrl(m))
                    putExtra("subs", arrayOf(subUri))
                    putExtra("subtitles_location", subUri.toString())
                }
            }
            startActivity(Intent.createChooser(i, "选择外部播放器"))
        } catch (e: Exception) {
            Toast.makeText(this, "未找到可用的外部视频播放器", Toast.LENGTH_SHORT).show()
        }
    }
}
