package com.mymedia.client.data

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

data class ActorRef(
    val id: Int,
    val name: String,
    val hasAvatar: Boolean,
)

data class Actor(
    val id: Int,
    val name: String,
    val movieCount: Int,
    val hasAvatar: Boolean,
    val aliases: List<String>,
)

data class FacetItem(
    val name: String,
    val count: Int,
)

data class LibraryStats(
    val total: Int,
    val scraped: Int,
    val unscraped: Int,
    val sub: Int,
    val favorites: Int,
    val actors: Int,
    val totalBytes: Long,
)

data class Facets(
    val stats: LibraryStats,
    val makers: List<FacetItem>,
    val series: List<FacetItem>,
    val genres: List<FacetItem>,
)

data class HealthInfo(
    val version: String,
    val initialized: Boolean,
    val authEnabled: Boolean,
)

data class Movie(
    val id: Int,
    val fileName: String,
    val fileSize: Long,
    val code: String,
    val infoKey: String,
    val title: String,
    val originalTitle: String,
    val summary: String,
    val director: String,
    val maker: String,
    val label: String,
    val series: String,
    val releaseDate: String,
    val runtime: Int,
    val score: Double,
    val provider: String,
    val hasPoster: Boolean,
    val hasFanart: Boolean,
    val hasSubtitle: Boolean,
    val hasSubFlag: Boolean,
    val isFavorite: Boolean,
    val subtitleSource: String,
    val quality: String,
    val scraped: Boolean,
    val lastPosition: Double,
    val durationSec: Double,
    val lastScrapeAt: Long,
    val actors: List<ActorRef>,
    val genres: List<String>,
) {
    val displayTitle: String get() = title.ifBlank { fileName }
    val showSubBadge: Boolean get() = hasSubFlag || hasSubtitle
    val watchPercent: Int
        get() = if (durationSec > 1.0 && lastPosition > 1.0) {
            ((lastPosition / durationSec) * 100.0).toInt().coerceIn(0, 100)
        } else 0
    val actorsLine: String get() = actors.joinToString(" / ") { it.name }

    companion object {
        fun fromJson(obj: JSONObject): Movie {
            val actorsArr = obj.optJSONArray("actors") ?: JSONArray()
            val actors = buildList {
                for (i in 0 until actorsArr.length()) {
                    val a = actorsArr.optJSONObject(i) ?: continue
                    add(
                        ActorRef(
                            id = a.optInt("id"),
                            name = a.optString("name"),
                            hasAvatar = a.optBoolean("has_avatar"),
                        )
                    )
                }
            }
            val genresArr = obj.optJSONArray("genres") ?: JSONArray()
            val genres = buildList {
                for (i in 0 until genresArr.length()) {
                    val g = genresArr.optString(i).trim()
                    if (g.isNotEmpty()) add(g)
                }
            }
            return Movie(
                id = obj.optInt("id"),
                fileName = obj.optString("file_name"),
                fileSize = obj.optLong("file_size"),
                code = obj.optString("code"),
                infoKey = obj.optString("info_key"),
                title = obj.optString("title"),
                originalTitle = obj.optString("original_title"),
                summary = obj.optString("summary"),
                director = obj.optString("director"),
                maker = obj.optString("maker"),
                label = obj.optString("label"),
                series = obj.optString("series"),
                releaseDate = obj.optString("release_date"),
                runtime = obj.optInt("runtime"),
                score = obj.optDouble("score", 0.0),
                provider = obj.optString("provider"),
                hasPoster = obj.optBoolean("has_poster"),
                hasFanart = obj.optBoolean("has_fanart"),
                hasSubtitle = obj.optBoolean("has_subtitle"),
                hasSubFlag = obj.optBoolean("has_sub"),
                isFavorite = obj.optBoolean("is_favorite"),
                subtitleSource = obj.optString("subtitle_source"),
                quality = obj.optString("quality"),
                scraped = obj.optBoolean("scraped"),
                lastPosition = obj.optDouble("last_position", 0.0),
                durationSec = obj.optDouble("duration_sec", 0.0),
                lastScrapeAt = obj.optLong("last_scrape_at", 0L),
                actors = actors,
                genres = genres,
            )
        }
    }
}

object Formatters {
    fun bytes(n: Long): String {
        if (n <= 0) return "-"
        val units = arrayOf("B", "KB", "MB", "GB", "TB")
        var v = n.toDouble()
        var i = 0
        while (v >= 1024.0 && i < units.lastIndex) {
            v /= 1024.0
            i++
        }
        return if (i == 0) "$n B" else String.format(Locale.US, if (v >= 100) "%.0f %s" else "%.1f %s", v, units[i])
    }

    fun timeSec(secRaw: Double): String {
        val total = secRaw.toLong().coerceAtLeast(0L)
        val h = total / 3600
        val m = (total % 3600) / 60
        val s = total % 60
        return if (h > 0) String.format(Locale.US, "%d:%02d:%02d", h, m, s)
        else String.format(Locale.US, "%02d:%02d", m, s)
    }

    fun timeMs(ms: Long): String = timeSec(ms / 1000.0)
}
