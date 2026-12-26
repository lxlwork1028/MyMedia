package com.mymedia.client.data

import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class ApiException(val code: Int, message: String) : IOException(message)

class ApiClient(val prefs: Prefs) {
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private fun attachAuth(req: Request, includeBasic: Boolean = false): Request {
        val b = req.newBuilder()
        val cookie = prefs.sessionCookie
        if (cookie.isNotEmpty() && req.header("Cookie") == null) {
            b.header("Cookie", cookie)
        }
        if (includeBasic && prefs.username.isNotBlank() && prefs.password.isNotEmpty() && req.header("Authorization") == null) {
            val raw = "${prefs.username}:${prefs.password}".toByteArray(Charsets.UTF_8)
            val enc = Base64.encodeToString(raw, Base64.NO_WRAP)
            b.header("Authorization", "Basic $enc")
        }
        return b.build()
    }

    /** Fast client for probing whether LAN IP is reachable. */
    private val probeClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(1200, TimeUnit.MILLISECONDS)
        .readTimeout(1500, TimeUnit.MILLISECONDS)
        .build()

    val apiClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .addInterceptor { chain -> chain.proceed(attachAuth(chain.request(), includeBasic = false)) }
        .build()

    val imageClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .addInterceptor { chain -> chain.proceed(attachAuth(chain.request(), includeBasic = true)) }
        .build()

    val streamClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(45, TimeUnit.SECONDS)
        .addInterceptor { chain -> chain.proceed(attachAuth(chain.request(), includeBasic = true)) }
        .build()

    val downloadClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .addInterceptor { chain -> chain.proceed(attachAuth(chain.request(), includeBasic = true)) }
        .build()

    fun baseUrl(): String = prefs.effectiveBaseUrl()

    fun posterUrl(movie: Movie): String =
        "${baseUrl()}/api/image/poster/${movie.id}?v=${movie.lastScrapeAt}"

    fun fanartUrl(movie: Movie): String =
        "${baseUrl()}/api/image/fanart/${movie.id}?v=${movie.lastScrapeAt}"

    fun actorAvatarUrl(actorId: Int): String =
        "${baseUrl()}/api/image/actor/$actorId"

    fun streamUrl(movie: Movie): String {
        val enc = URLEncoder.encode(movie.fileName.ifBlank { "${movie.id}.mp4" }, "UTF-8").replace("+", "%20")
        return "${baseUrl()}/api/stream/${movie.id}/$enc"
    }

    fun hlsUrl(movieId: Int, quality: String, startSec: Double, sessionId: String): String {
        val startInt = startSec.toInt().coerceAtLeast(0)
        return "${baseUrl()}/api/hls/$movieId/playlist.m3u8?quality=${URLEncoder.encode(quality, "UTF-8")}&start=$startInt&sid=${URLEncoder.encode(sessionId, "UTF-8")}"
    }

    fun subtitleVttUrl(movie: Movie): String =
        "${baseUrl()}/api/subtitle/${movie.id}.vtt"

    fun subtitleSrtUrl(movie: Movie): String {
        val key = movie.infoKey.ifBlank { movie.code.ifBlank { movie.id.toString() } }
        val enc = URLEncoder.encode("$key.srt", "UTF-8").replace("+", "%20")
        return "${baseUrl()}/api/subtitle/${movie.id}/$enc"
    }

    fun basicAuthHeaderValue(): String? {
        if (prefs.username.isBlank() || prefs.password.isEmpty()) return null
        val raw = "${prefs.username}:${prefs.password}".toByteArray(Charsets.UTF_8)
        return "Basic " + Base64.encodeToString(raw, Base64.NO_WRAP)
    }

    suspend fun probeMyMediaHealth(url: String): Boolean = withContext(Dispatchers.IO) {
        val base = Prefs.normalizeUrl(url)
        if (base.isEmpty() || base.toHttpUrlOrNull() == null) return@withContext false
        try {
            val req = Request.Builder().url("$base/api/health").get().build()
            probeClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@withContext false
                val text = resp.body?.string().orEmpty()
                val obj = JSONObject(text)
                obj.optString("app") == "MyMedia"
            }
        } catch (_: Exception) {
            false
        }
    }

    /**
     * Resolves best route according to prefs.routeMode ("auto" | "lan" | "wan").
     * Returns Pair(chosenUrl, chosenRoute "lan"|"wan").
     */
    suspend fun resolveBestRoute(
        lanUrl: String = prefs.lanUrl,
        wanUrl: String = prefs.wanUrl,
        mode: String = prefs.routeMode,
    ): Pair<String, String> = withContext(Dispatchers.IO) {
        val lan = Prefs.normalizeUrl(lanUrl)
        val wan = Prefs.normalizeUrl(wanUrl)
        when (mode) {
            "lan" -> {
                if (lan.isNotBlank()) {
                    prefs.activeRoute = "lan"
                    return@withContext lan to "lan"
                }
                prefs.activeRoute = "wan"
                wan to "wan"
            }
            "wan" -> {
                if (wan.isNotBlank()) {
                    prefs.activeRoute = "wan"
                    return@withContext wan to "wan"
                }
                prefs.activeRoute = "lan"
                lan to "lan"
            }
            else -> {
                // Auto: prefer LAN if fast health probe succeeds (<1.5s), otherwise WAN
                if (lan.isNotBlank() && probeMyMediaHealth(lan)) {
                    prefs.activeRoute = "lan"
                    return@withContext lan to "lan"
                }
                if (wan.isNotBlank()) {
                    prefs.activeRoute = "wan"
                    return@withContext wan to "wan"
                }
                prefs.activeRoute = "lan"
                lan to "lan"
            }
        }
    }

    suspend fun health(serverUrlOverride: String? = null): HealthInfo = withContext(Dispatchers.IO) {
        val base = Prefs.normalizeUrl(serverUrlOverride ?: baseUrl())
        if (base.isEmpty() || base.toHttpUrlOrNull() == null) {
            throw ApiException(0, "服务器地址格式不正确")
        }
        val req = Request.Builder().url("$base/api/health").get().build()
        apiClient.newCall(req).execute().use { resp ->
            val text = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw ApiException(resp.code, "无法连接服务器（HTTP ${resp.code}）")
            val obj = JSONObject(text)
            HealthInfo(
                version = obj.optString("version", "?"),
                initialized = obj.optBoolean("initialized", true),
                authEnabled = obj.optBoolean("auth_enabled", false),
            )
        }
    }

    suspend fun login(serverUrl: String, username: String, password: String): String =
        withContext(Dispatchers.IO) {
            val base = Prefs.normalizeUrl(serverUrl)
            val bodyJson = JSONObject()
                .put("username", username.trim())
                .put("password", password)
            val req = Request.Builder()
                .url("$base/api/login")
                .post(bodyJson.toString().toRequestBody(jsonType))
                .build()
            apiClient.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    val msg = try {
                        JSONObject(text).optString("error")
                    } catch (_: Exception) {
                        ""
                    }
                    throw ApiException(resp.code, msg.ifBlank { "登录失败（HTTP ${resp.code}）" })
                }
                resp.headers("Set-Cookie")
                    .firstOrNull { it.startsWith("mm_session=") }
                    ?.substringBefore(";")
                    .orEmpty()
            }
        }

    private suspend fun executeJson(
        pathAndQuery: String,
        method: String = "GET",
        jsonBody: JSONObject? = null,
        retryOnAuth: Boolean = true,
        retryOnFailover: Boolean = true,
    ): JSONObject = withContext(Dispatchers.IO) {
        val base = baseUrl()
        if (base.isEmpty()) throw ApiException(401, "请先配置服务器地址")
        val builder = Request.Builder().url("$base$pathAndQuery")
        if (method == "POST") {
            val body = (jsonBody ?: JSONObject()).toString().toRequestBody(jsonType)
            builder.post(body)
        } else {
            builder.get()
        }
        try {
            apiClient.newCall(builder.build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (resp.code == 401 && retryOnAuth && prefs.rememberLogin && prefs.username.isNotBlank()) {
                    val cookie = try {
                        login(base, prefs.username, prefs.password)
                    } catch (_: Exception) {
                        ""
                    }
                    if (cookie.isNotEmpty()) {
                        prefs.sessionCookie = cookie
                        return@withContext executeJson(pathAndQuery, method, jsonBody, retryOnAuth = false, retryOnFailover = retryOnFailover)
                    }
                }
                if (!resp.isSuccessful) {
                    val msg = try {
                        JSONObject(text).optString("error")
                    } catch (_: Exception) {
                        ""
                    }
                    throw ApiException(resp.code, msg.ifBlank { "请求失败（HTTP ${resp.code}）" })
                }
                if (text.isBlank()) JSONObject() else JSONObject(text)
            }
        } catch (io: IOException) {
            if (io is ApiException) throw io
            // Auto-failover between LAN and WAN when user switches Wi-Fi <-> 5G!
            if (retryOnFailover && prefs.routeMode == "auto") {
                val lan = Prefs.normalizeUrl(prefs.lanUrl)
                val wan = Prefs.normalizeUrl(prefs.wanUrl)
                val alt = if (base == lan) wan else lan
                val altRoute = if (base == lan) "wan" else "lan"
                if (alt.isNotBlank() && alt != base && probeMyMediaHealth(alt)) {
                    prefs.activeRoute = altRoute
                    if (prefs.rememberLogin && prefs.username.isNotBlank()) {
                        try {
                            val ck = login(alt, prefs.username, prefs.password)
                            if (ck.isNotEmpty()) prefs.sessionCookie = ck
                        } catch (_: Exception) {
                        }
                    }
                    return@withContext executeJson(pathAndQuery, method, jsonBody, retryOnAuth = retryOnAuth, retryOnFailover = false)
                }
            }
            throw io
        }
    }

    suspend fun fetchStatus(): Pair<String, LibraryStats> {
        val obj = executeJson("/api/status")
        val ver = obj.optString("version", "?")
        val tc = obj.optJSONObject("transcode")
        if (tc != null) {
            prefs.serverFfmpegAvailable = tc.optBoolean("ffmpeg_available", false)
            prefs.serverEncoderLabel = tc.optString("encoder_label", "")
        } else {
            prefs.serverFfmpegAvailable = false
            prefs.serverEncoderLabel = ""
        }
        val s = obj.optJSONObject("stats") ?: JSONObject()
        val stats = LibraryStats(
            total = s.optInt("total"),
            scraped = s.optInt("scraped"),
            unscraped = s.optInt("unscraped"),
            sub = s.optInt("sub"),
            favorites = s.optInt("favorites"),
            actors = s.optInt("actors"),
            totalBytes = s.optLong("total_bytes"),
        )
        return ver to stats
    }

    suspend fun fetchFacets(): Facets {
        val obj = executeJson("/api/facets")
        val s = obj.optJSONObject("stats") ?: JSONObject()
        fun parseList(key: String): List<FacetItem> {
            val arr = obj.optJSONArray(key) ?: JSONArray()
            return buildList {
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    add(FacetItem(o.optString("name"), o.optInt("count")))
                }
            }
        }
        return Facets(
            stats = LibraryStats(
                total = s.optInt("total"),
                scraped = s.optInt("scraped"),
                unscraped = s.optInt("unscraped"),
                sub = s.optInt("sub"),
                favorites = s.optInt("favorites"),
                actors = s.optInt("actors"),
                totalBytes = s.optLong("total_bytes"),
            ),
            makers = parseList("makers"),
            series = parseList("series"),
            genres = parseList("genres"),
        )
    }

    suspend fun fetchActors(q: String = ""): List<Actor> {
        val enc = URLEncoder.encode(q, "UTF-8")
        val obj = executeJson("/api/actors?q=$enc&sort=count_desc")
        val arr = obj.optJSONArray("actors") ?: JSONArray()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val alArr = o.optJSONArray("aliases") ?: JSONArray()
                val aliases = buildList {
                    for (j in 0 until alArr.length()) add(alArr.optString(j))
                }
                add(
                    Actor(
                        id = o.optInt("id"),
                        name = o.optString("name"),
                        movieCount = o.optInt("movie_count"),
                        hasAvatar = o.optBoolean("has_avatar"),
                        aliases = aliases,
                    )
                )
            }
        }
    }

    suspend fun fetchMovies(
        q: String = "",
        actor: String = "",
        maker: String = "",
        series: String = "",
        genre: String = "",
        filterMode: String = "",
        sort: String = "added_desc",
        limit: Int = 300,
    ): Pair<List<Movie>, Int> {
        val params = mutableListOf("limit=$limit", "sort=${URLEncoder.encode(sort, "UTF-8")}")
        if (q.isNotBlank()) params.add("q=${URLEncoder.encode(q, "UTF-8")}")
        if (actor.isNotBlank()) params.add("actor=${URLEncoder.encode(actor, "UTF-8")}")
        if (maker.isNotBlank()) params.add("maker=${URLEncoder.encode(maker, "UTF-8")}")
        if (series.isNotBlank()) params.add("series=${URLEncoder.encode(series, "UTF-8")}")
        if (genre.isNotBlank()) params.add("genre=${URLEncoder.encode(genre, "UTF-8")}")
        if (filterMode.isNotBlank()) params.add("filter=${URLEncoder.encode(filterMode, "UTF-8")}")
        val obj = executeJson("/api/movies?${params.joinToString("&")}")
        val arr = obj.optJSONArray("items") ?: JSONArray()
        val items = buildList {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                add(Movie.fromJson(o))
            }
        }
        return items to obj.optInt("total", items.size)
    }

    suspend fun fetchMovieDetail(movieId: Int): Movie {
        val obj = executeJson("/api/movies/$movieId")
        return Movie.fromJson(obj.getJSONObject("movie"))
    }

    suspend fun markPlayed(movieId: Int) {
        try {
            executeJson("/api/movies/$movieId/played", method = "POST", retryOnFailover = false)
        } catch (_: Exception) {
        }
    }

    suspend fun toggleFavorite(movieId: Int, favorite: Boolean? = null): Boolean {
        val body = JSONObject()
        if (favorite != null) body.put("favorite", favorite)
        val obj = executeJson("/api/movies/$movieId/favorite", method = "POST", jsonBody = body)
        return obj.optBoolean("is_favorite", false)
    }

    suspend fun updateProgress(movieId: Int, positionSec: Double, durationSec: Double) {
        try {
            val body = JSONObject()
                .put("position", positionSec)
                .put("duration", durationSec)
            executeJson("/api/movies/$movieId/progress", method = "POST", jsonBody = body, retryOnFailover = false)
        } catch (_: Exception) {
        }
    }

    suspend fun stopTranscode(sessionId: String) {
        if (sessionId.isBlank()) return
        try {
            val body = JSONObject().put("session_id", sessionId)
            executeJson("/api/transcode/stop", method = "POST", jsonBody = body, retryOnFailover = false)
        } catch (_: Exception) {
        }
    }

    suspend fun logout() {
        try {
            executeJson("/api/logout", method = "POST", retryOnAuth = false, retryOnFailover = false)
        } catch (_: Exception) {
        }
    }
}
