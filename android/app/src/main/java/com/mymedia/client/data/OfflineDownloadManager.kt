package com.mymedia.client.data

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Environment
import android.os.StatFs
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.ConcurrentHashMap

data class DownloadItem(
    val movieId: Int,
    val code: String,
    val title: String,
    val fileName: String,
    val videoPath: String,
    val subPath: String = "",
    val posterPath: String = "",
    val totalBytes: Long = 0L,
    val downloadedBytes: Long = 0L,
    val speedBps: Long = 0L,
    /** "queued" | "downloading" | "paused" | "completed" | "failed" */
    val status: String = "queued",
    val error: String = "",
    val hasSubtitle: Boolean = false,
    val releaseDate: String = "",
    val actorsLine: String = "",
    val runtime: Int = 0,
    val addedAt: Long = System.currentTimeMillis(),
    val lastPositionSec: Double = 0.0,
    val durationSec: Double = 0.0,
    val streamUrlHint: String = "",
    val subUrlHint: String = "",
    val posterUrlHint: String = "",
) {
    val progressPercent: Int
        get() = if (totalBytes > 0L) ((downloadedBytes * 100L) / totalBytes).toInt().coerceIn(0, 100) else 0

    val isVideoReady: Boolean
        get() = status == "completed" && videoPath.isNotBlank() && File(videoPath).isFile

    fun toJson(): JSONObject = JSONObject()
        .put("movie_id", movieId)
        .put("code", code)
        .put("title", title)
        .put("file_name", fileName)
        .put("video_path", videoPath)
        .put("sub_path", subPath)
        .put("poster_path", posterPath)
        .put("total_bytes", totalBytes)
        .put("downloaded_bytes", downloadedBytes)
        .put("status", status)
        .put("error", error)
        .put("has_subtitle", hasSubtitle)
        .put("release_date", releaseDate)
        .put("actors_line", actorsLine)
        .put("runtime", runtime)
        .put("added_at", addedAt)
        .put("last_position_sec", lastPositionSec)
        .put("duration_sec", durationSec)
        .put("stream_url_hint", streamUrlHint)
        .put("sub_url_hint", subUrlHint)
        .put("poster_url_hint", posterUrlHint)

    companion object {
        fun fromJson(o: JSONObject): DownloadItem = DownloadItem(
            movieId = o.optInt("movie_id"),
            code = o.optString("code"),
            title = o.optString("title"),
            fileName = o.optString("file_name"),
            videoPath = o.optString("video_path"),
            subPath = o.optString("sub_path"),
            posterPath = o.optString("poster_path"),
            totalBytes = o.optLong("total_bytes"),
            downloadedBytes = o.optLong("downloaded_bytes"),
            status = o.optString("status", "paused"),
            error = o.optString("error"),
            hasSubtitle = o.optBoolean("has_subtitle"),
            releaseDate = o.optString("release_date"),
            actorsLine = o.optString("actors_line"),
            runtime = o.optInt("runtime"),
            addedAt = o.optLong("added_at", System.currentTimeMillis()),
            lastPositionSec = o.optDouble("last_position_sec", 0.0),
            durationSec = o.optDouble("duration_sec", 0.0),
            streamUrlHint = o.optString("stream_url_hint"),
            subUrlHint = o.optString("sub_url_hint"),
            posterUrlHint = o.optString("poster_url_hint"),
        )
    }
}

class OfflineDownloadManager(
    private val context: Context,
    private val api: ApiClient,
) {
    private val legacyDir: File = File(context.getExternalFilesDir(null) ?: context.filesDir, "downloads").apply {
        mkdirs()
    }
    private val publicDir: File = File(
        Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MOVIES),
        "MyMedia",
    )

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Any()
    private val itemsMap = ConcurrentHashMap<Int, DownloadItem>()
    private var activeJob: Job? = null
    private var activeMovieId: Int = -1
    private var lastLoadedPersistent: Boolean = false

    private val _itemsFlow = MutableStateFlow<List<DownloadItem>>(emptyList())
    val itemsFlow: StateFlow<List<DownloadItem>> = _itemsFlow.asStateFlow()

    init {
        refreshStorageAndReload()
    }

    fun hasPersistentStorageAccess(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.WRITE_EXTERNAL_STORAGE,
            ) == PackageManager.PERMISSION_GRANTED
        }
    }

    fun isUsingPersistentStorage(): Boolean {
        if (!hasPersistentStorageAccess()) return false
        return try {
            if (!publicDir.exists()) publicDir.mkdirs()
            publicDir.isDirectory && publicDir.canWrite()
        } catch (_: Exception) {
            false
        }
    }

    fun activeDir(): File {
        return if (isUsingPersistentStorage()) {
            ensureNoMedia(publicDir)
            publicDir
        } else {
            legacyDir.apply { mkdirs() }
        }
    }

    fun storageLabel(): String {
        return if (isUsingPersistentStorage()) {
            "/Movies/MyMedia（升级/卸载均保留）"
        } else {
            "应用私有目录（卸载会清除，建议开启权限）"
        }
    }

    private fun ensureNoMedia(targetDir: File) {
        try {
            if (!targetDir.exists()) targetDir.mkdirs()
            val nomedia = File(targetDir, ".nomedia")
            if (!nomedia.exists()) nomedia.createNewFile()
        } catch (_: Exception) {
        }
    }

    /**
     * Reloads index from persistent /Movies/MyMedia (migrating any legacy /Android/data files
     * once permission is granted) so downloads survive both upgrades AND uninstall/reinstall.
     */
    fun refreshStorageAndReload() {
        val canPersist = isUsingPersistentStorage()
        if (canPersist) {
            ensureNoMedia(publicDir)
            migrateLegacyIntoPublic()
        }
        // Always load from whichever directory is active, and also merge any readable items from the other
        synchronized(lock) {
            val prevActiveId = activeMovieId
            val prevStatus = if (prevActiveId > 0) itemsMap[prevActiveId] else null

            val merged = LinkedHashMap<Int, DownloadItem>()
            if (canPersist) {
                loadFromDir(publicDir, merged, resetActive = (prevActiveId == -1))
                // Also surface any orphaned video files left in /Movies/MyMedia/ even without index.json
                recoverOrphanVideos(publicDir, merged)
            }
            loadFromDir(legacyDir, merged, resetActive = (prevActiveId == -1))

            if (prevStatus != null && (prevStatus.status == "downloading" || prevStatus.status == "queued")) {
                merged[prevStatus.movieId] = prevStatus
            }

            itemsMap.clear()
            itemsMap.putAll(merged)
            lastLoadedPersistent = canPersist
        }
        emitAndSave(save = canPersist)
    }

    private fun migrateLegacyIntoPublic() {
        try {
            val legacyIdx = File(legacyDir, "index.json")
            if (!legacyIdx.isFile) return
            val arr = JSONArray(legacyIdx.readText(Charsets.UTF_8))
            if (arr.length() == 0) return

            val pubIdx = File(publicDir, "index.json")
            val pubMap = LinkedHashMap<Int, DownloadItem>()
            if (pubIdx.isFile) {
                try {
                    val parr = JSONArray(pubIdx.readText(Charsets.UTF_8))
                    for (i in 0 until parr.length()) {
                        val o = parr.optJSONObject(i) ?: continue
                        val it = DownloadItem.fromJson(o)
                        pubMap[it.movieId] = it
                    }
                } catch (_: Exception) {
                }
            }

            var changed = false
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                var it = DownloadItem.fromJson(o)
                // Don't move a file that's actively downloading right now
                if (activeMovieId == it.movieId && activeJob?.isActive == true) continue

                val srcV = File(it.videoPath)
                if (srcV.isFile && srcV.parentFile?.absolutePath != publicDir.absolutePath) {
                    val dstV = File(publicDir, srcV.name)
                    if (!dstV.exists() && moveOrCopy(srcV, dstV)) {
                        it = it.copy(videoPath = dstV.absolutePath)
                        changed = true
                    } else if (dstV.isFile && dstV.length() == srcV.length()) {
                        srcV.delete()
                        it = it.copy(videoPath = dstV.absolutePath)
                        changed = true
                    }
                }
                if (it.subPath.isNotBlank()) {
                    val srcS = File(it.subPath)
                    if (srcS.isFile && srcS.parentFile?.absolutePath != publicDir.absolutePath) {
                        val dstS = File(publicDir, srcS.name)
                        if (moveOrCopy(srcS, dstS)) {
                            it = it.copy(subPath = dstS.absolutePath)
                            changed = true
                        }
                    }
                }
                if (it.posterPath.isNotBlank()) {
                    val srcP = File(it.posterPath)
                    if (srcP.isFile && srcP.parentFile?.absolutePath != publicDir.absolutePath) {
                        val dstP = File(publicDir, srcP.name)
                        if (moveOrCopy(srcP, dstP)) {
                            it = it.copy(posterPath = dstP.absolutePath)
                            changed = true
                        }
                    }
                }
                pubMap[it.movieId] = it
            }

            if (changed || !pubIdx.isFile) {
                val outArr = JSONArray()
                pubMap.values.sortedByDescending { it.addedAt }.forEach { outArr.put(it.toJson()) }
                val tmp = File(publicDir, "index.json.tmp")
                tmp.writeText(outArr.toString(), Charsets.UTF_8)
                if (pubIdx.exists()) pubIdx.delete()
                tmp.renameTo(pubIdx)
                // Clean old legacy index once everything moved cleanly
                val remainingVideos = legacyDir.listFiles()?.any {
                    it.isFile && it.name != "index.json" && it.name != "index.json.tmp" && !it.name.endsWith(".jpg") && !it.name.endsWith(".vtt")
                } ?: false
                if (!remainingVideos) legacyIdx.delete()
            }
        } catch (_: Exception) {
        }
    }

    private fun moveOrCopy(src: File, dst: File): Boolean {
        return try {
            if (src.renameTo(dst)) return true
            src.inputStream().use { inp ->
                dst.outputStream().use { out -> inp.copyTo(out, 256 * 1024) }
            }
            if (dst.length() == src.length()) {
                src.delete()
                true
            } else {
                dst.delete()
                false
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun loadFromDir(targetDir: File, out: MutableMap<Int, DownloadItem>, resetActive: Boolean) {
        try {
            val idxFile = File(targetDir, "index.json")
            if (!idxFile.isFile) return
            val arr = JSONArray(idxFile.readText(Charsets.UTF_8))
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                var item = DownloadItem.fromJson(obj)
                // Repair relative/stale file path after reinstall if matching file exists in targetDir
                var vf = File(item.videoPath)
                if (!vf.isFile) {
                    val alt = File(targetDir, vf.name)
                    if (alt.isFile) {
                        item = item.copy(videoPath = alt.absolutePath)
                        vf = alt
                    }
                }
                if (item.subPath.isNotBlank() && !File(item.subPath).isFile) {
                    val altS = File(targetDir, File(item.subPath).name)
                    if (altS.isFile) item = item.copy(subPath = altS.absolutePath, hasSubtitle = true)
                }
                if (item.posterPath.isNotBlank() && !File(item.posterPath).isFile) {
                    val altP = File(targetDir, File(item.posterPath).name)
                    if (altP.isFile) item = item.copy(posterPath = altP.absolutePath)
                }
                if (resetActive && (item.status == "downloading" || item.status == "queued")) {
                    item = item.copy(status = "paused", speedBps = 0L)
                }
                if (item.status == "completed" && !vf.isFile) {
                    continue
                }
                if (vf.isFile && item.status != "completed") {
                    item = item.copy(downloadedBytes = vf.length())
                }
                // Prefer completed item over partial duplicate
                val prev = out[item.movieId]
                if (prev == null || (item.isVideoReady && !prev.isVideoReady)) {
                    out[item.movieId] = item
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun recoverOrphanVideos(targetDir: File, out: MutableMap<Int, DownloadItem>) {
        val videoExts = setOf("mp4", "mkv", "avi", "mov", "wmv", "m4v", "webm", "ts")
        val knownPaths = out.values.map { File(it.videoPath).absolutePath }.toSet()
        targetDir.listFiles()?.forEach { f ->
            if (!f.isFile) return@forEach
            val ext = f.extension.lowercase()
            if (ext !in videoExts) return@forEach
            if (f.absolutePath in knownPaths) return@forEach
            val idGuess = f.nameWithoutExtension.toIntOrNull() ?: return@forEach
            if (out.containsKey(idGuess)) return@forEach
            val subF = File(targetDir, "$idGuess.vtt")
            val posF = File(targetDir, "$idGuess.jpg")
            out[idGuess] = DownloadItem(
                movieId = idGuess,
                code = "#$idGuess",
                title = f.name,
                fileName = f.name,
                videoPath = f.absolutePath,
                subPath = if (subF.isFile) subF.absolutePath else "",
                posterPath = if (posF.isFile) posF.absolutePath else "",
                totalBytes = f.length(),
                downloadedBytes = f.length(),
                status = "completed",
                hasSubtitle = subF.isFile,
                addedAt = f.lastModified(),
            )
        }
    }

    private fun saveIndex() {
        synchronized(lock) {
            try {
                val targetDir = activeDir()
                val arrPublic = JSONArray()
                val arrLegacy = JSONArray()
                itemsMap.values.sortedByDescending { it.addedAt }.forEach {
                    if (File(it.videoPath).parentFile?.absolutePath == publicDir.absolutePath || isUsingPersistentStorage()) {
                        arrPublic.put(it.toJson())
                    } else {
                        arrLegacy.put(it.toJson())
                    }
                }
                if (isUsingPersistentStorage()) {
                    val pubIdx = File(publicDir, "index.json")
                    val tmp = File(publicDir, "index.json.tmp")
                    tmp.writeText(arrPublic.toString(), Charsets.UTF_8)
                    if (pubIdx.exists()) pubIdx.delete()
                    tmp.renameTo(pubIdx)
                }
                if (arrLegacy.length() > 0 || !isUsingPersistentStorage()) {
                    val legIdx = File(legacyDir, "index.json")
                    val tmp = File(legacyDir, "index.json.tmp")
                    tmp.writeText((if (isUsingPersistentStorage()) arrLegacy else arrPublic).toString(), Charsets.UTF_8)
                    if (legIdx.exists()) legIdx.delete()
                    tmp.renameTo(legIdx)
                }
                // keep targetDir referenced
                if (!targetDir.exists()) targetDir.mkdirs()
            } catch (_: Exception) {
            }
        }
    }

    private fun emitAndSave(save: Boolean = true) {
        val sorted = itemsMap.values.sortedByDescending { it.addedAt }
        _itemsFlow.value = sorted
        if (save) saveIndex()
    }

    fun get(movieId: Int): DownloadItem? = itemsMap[movieId]

    fun hasAnyDownloads(): Boolean = itemsMap.isNotEmpty()

    fun totalUsedBytes(): Long = itemsMap.values.sumOf {
        val v = File(it.videoPath)
        val s = if (it.subPath.isNotBlank()) File(it.subPath) else null
        val p = if (it.posterPath.isNotBlank()) File(it.posterPath) else null
        (if (v.isFile) v.length() else 0L) +
            (if (s?.isFile == true) s.length() else 0L) +
            (if (p?.isFile == true) p.length() else 0L)
    }

    fun freeSpaceBytes(): Long {
        return try {
            val sf = StatFs(activeDir().absolutePath)
            sf.availableBytes
        } catch (_: Exception) {
            0L
        }
    }

    fun updateLocalProgress(movieId: Int, posSec: Double, durSec: Double) {
        val cur = itemsMap[movieId] ?: return
        itemsMap[movieId] = cur.copy(lastPositionSec = posSec, durationSec = if (durSec > 0) durSec else cur.durationSec)
        emitAndSave(save = true)
    }

    fun enqueue(movie: Movie) {
        val existing = itemsMap[movie.id]
        if (existing != null && (existing.status == "completed" && File(existing.videoPath).isFile)) {
            return
        }
        val targetDir = activeDir()
        val ext = movie.fileName.substringAfterLast('.', "mp4").lowercase().let {
            if (it.length in 2..5 && it.all { ch -> ch.isLetterOrDigit() }) it else "mp4"
        }
        val vFile = if (existing != null && File(existing.videoPath).isFile) File(existing.videoPath) else File(targetDir, "${movie.id}.$ext")
        val saveBase = vFile.parentFile ?: targetDir
        val item = DownloadItem(
            movieId = movie.id,
            code = movie.code,
            title = movie.displayTitle,
            fileName = movie.fileName,
            videoPath = vFile.absolutePath,
            subPath = if (movie.hasSubtitle) File(saveBase, "${movie.id}.vtt").absolutePath else "",
            posterPath = if (movie.hasPoster) File(saveBase, "${movie.id}.jpg").absolutePath else "",
            totalBytes = movie.fileSize,
            downloadedBytes = if (vFile.isFile) vFile.length() else 0L,
            status = "queued",
            error = "",
            hasSubtitle = movie.hasSubtitle,
            releaseDate = movie.releaseDate,
            actorsLine = movie.actorsLine,
            runtime = movie.runtime,
            addedAt = existing?.addedAt ?: System.currentTimeMillis(),
            lastPositionSec = movie.lastPosition,
            durationSec = movie.durationSec,
            streamUrlHint = api.streamUrl(movie),
            subUrlHint = if (movie.hasSubtitle) api.subtitleVttUrl(movie) else "",
            posterUrlHint = if (movie.hasPoster) api.posterUrl(movie) else "",
        )
        itemsMap[movie.id] = item
        emitAndSave(true)
        pumpQueue()
    }

    fun pause(movieId: Int) {
        val cur = itemsMap[movieId] ?: return
        if (activeMovieId == movieId) {
            activeJob?.cancel()
            activeJob = null
            activeMovieId = -1
        }
        if (cur.status != "completed") {
            val f = File(cur.videoPath)
            itemsMap[movieId] = cur.copy(
                status = "paused",
                speedBps = 0L,
                downloadedBytes = if (f.isFile) f.length() else cur.downloadedBytes,
            )
            emitAndSave(true)
        }
        pumpQueue()
    }

    fun resume(movieId: Int) {
        val cur = itemsMap[movieId] ?: return
        if (cur.status == "completed" && File(cur.videoPath).isFile) return
        itemsMap[movieId] = cur.copy(status = "queued", error = "", speedBps = 0L)
        emitAndSave(true)
        pumpQueue()
    }

    fun delete(movieId: Int) {
        val cur = itemsMap.remove(movieId)
        if (activeMovieId == movieId) {
            activeJob?.cancel()
            activeJob = null
            activeMovieId = -1
        }
        if (cur != null) {
            try { File(cur.videoPath).delete() } catch (_: Exception) {}
            if (cur.subPath.isNotBlank()) try { File(cur.subPath).delete() } catch (_: Exception) {}
            if (cur.posterPath.isNotBlank()) try { File(cur.posterPath).delete() } catch (_: Exception) {}
        }
        emitAndSave(true)
        pumpQueue()
    }

    private fun pumpQueue() {
        synchronized(lock) {
            if (activeJob?.isActive == true) return
            val next = itemsMap.values
                .filter { it.status == "queued" }
                .minByOrNull { it.addedAt }
                ?: return
            activeMovieId = next.movieId
            activeJob = scope.launch {
                runDownload(next.movieId)
            }
        }
    }

    private suspend fun runDownload(movieId: Int) {
        val startItem = itemsMap[movieId] ?: return
        try {
            val base = api.baseUrl().ifBlank {
                startItem.streamUrlHint.substringBefore("/api/")
            }
            val encName = java.net.URLEncoder.encode(
                startItem.fileName.ifBlank { "$movieId.mp4" }, "UTF-8"
            ).replace("+", "%20")
            val streamUrl = if (base.isNotBlank()) "$base/api/stream/$movieId/$encName" else startItem.streamUrlHint
            val subUrl = if (base.isNotBlank() && startItem.hasSubtitle) "$base/api/subtitle/$movieId.vtt" else startItem.subUrlHint
            val posterUrl = if (base.isNotBlank() && startItem.posterPath.isNotBlank()) "$base/api/image/poster/$movieId" else startItem.posterUrlHint

            if (posterUrl.isNotBlank() && startItem.posterPath.isNotBlank()) {
                fetchSmallFile(posterUrl, File(startItem.posterPath))
            }
            if (subUrl.isNotBlank() && startItem.subPath.isNotBlank()) {
                fetchSmallFile(subUrl, File(startItem.subPath))
            }

            val vFile = File(startItem.videoPath)
            vFile.parentFile?.mkdirs()
            var existingLen = if (vFile.isFile) vFile.length() else 0L
            itemsMap[movieId] = startItem.copy(status = "downloading", error = "", downloadedBytes = existingLen)
            emitAndSave(true)

            val reqBuilder = Request.Builder().url(streamUrl)
            if (existingLen > 0L) {
                reqBuilder.header("Range", "bytes=$existingLen-")
            }
            api.downloadClient.newCall(reqBuilder.build()).execute().use { resp ->
                if (resp.code == 416 && existingLen > 0L) {
                    itemsMap[movieId] = (itemsMap[movieId] ?: startItem).copy(
                        status = "completed",
                        downloadedBytes = existingLen,
                        totalBytes = existingLen,
                        speedBps = 0L,
                        error = "",
                    )
                    emitAndSave(true)
                    return
                }
                if (!resp.isSuccessful) {
                    throw RuntimeException("HTTP ${resp.code}")
                }
                val isPartial = resp.code == 206
                val contentLen = resp.body?.contentLength() ?: -1L
                val totalLen = when {
                    isPartial && contentLen > 0 -> existingLen + contentLen
                    !isPartial && contentLen > 0 -> contentLen
                    else -> startItem.totalBytes
                }
                if (!isPartial && existingLen > 0L) {
                    existingLen = 0L
                }

                val body = resp.body ?: throw RuntimeException("空响应体")
                var downloaded = existingLen
                var lastTickMs = System.currentTimeMillis()
                var bytesSinceTick = 0L

                FileOutputStream(vFile, isPartial).use { out ->
                    val buf = ByteArray(64 * 1024)
                    body.byteStream().use { inp ->
                        while (true) {
                            val read = inp.read(buf)
                            if (read < 0) break
                            out.write(buf, 0, read)
                            downloaded += read
                            bytesSinceTick += read

                            val now = System.currentTimeMillis()
                            if (now - lastTickMs >= 600L) {
                                val speed = (bytesSinceTick * 1000L) / (now - lastTickMs).coerceAtLeast(1L)
                                lastTickMs = now
                                bytesSinceTick = 0L
                                val cur = itemsMap[movieId]
                                if (cur != null) {
                                    itemsMap[movieId] = cur.copy(
                                        downloadedBytes = downloaded,
                                        totalBytes = if (totalLen > 0) totalLen else cur.totalBytes,
                                        speedBps = speed,
                                        status = "downloading",
                                    )
                                    emitAndSave(save = false)
                                }
                            }
                        }
                    }
                }

                val finalItem = itemsMap[movieId]
                if (finalItem != null) {
                    itemsMap[movieId] = finalItem.copy(
                        downloadedBytes = downloaded,
                        totalBytes = if (totalLen > 0) totalLen else downloaded,
                        speedBps = 0L,
                        status = "completed",
                        error = "",
                    )
                    emitAndSave(true)
                }
            }
        } catch (_: CancellationException) {
            val cur = itemsMap[movieId]
            if (cur != null && cur.status != "completed") {
                val f = File(cur.videoPath)
                itemsMap[movieId] = cur.copy(
                    status = "paused",
                    speedBps = 0L,
                    downloadedBytes = if (f.isFile) f.length() else cur.downloadedBytes,
                )
                emitAndSave(true)
            }
        } catch (e: Exception) {
            val cur = itemsMap[movieId]
            if (cur != null) {
                val f = File(cur.videoPath)
                itemsMap[movieId] = cur.copy(
                    status = "failed",
                    speedBps = 0L,
                    downloadedBytes = if (f.isFile) f.length() else cur.downloadedBytes,
                    error = e.message ?: "下载失败",
                )
                emitAndSave(true)
            }
        } finally {
            synchronized(lock) {
                if (activeMovieId == movieId) {
                    activeMovieId = -1
                    activeJob = null
                }
            }
            pumpQueue()
        }
    }

    private fun fetchSmallFile(url: String, dest: File) {
        try {
            if (dest.isFile && dest.length() > 100) return
            dest.parentFile?.mkdirs()
            val req = Request.Builder().url(url).get().build()
            api.downloadClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return
                val bytes = resp.body?.bytes() ?: return
                if (bytes.isNotEmpty()) {
                    dest.writeBytes(bytes)
                }
            }
        } catch (_: Exception) {
        }
    }
}
