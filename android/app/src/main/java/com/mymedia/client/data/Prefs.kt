package com.mymedia.client.data

import android.content.Context
import android.content.SharedPreferences
import java.security.MessageDigest
import java.security.SecureRandom

class Prefs(context: Context) {
    private val sp: SharedPreferences =
        context.getSharedPreferences("mymedia_prefs", Context.MODE_PRIVATE)

    var lanUrl: String
        get() = sp.getString("lan_url", "") ?: ""
        set(value) = sp.edit().putString("lan_url", normalizeUrl(value)).apply()

    var wanUrl: String
        get() = sp.getString("wan_url", sp.getString("server_url", "") ?: "") ?: ""
        set(value) = sp.edit().putString("wan_url", normalizeUrl(value)).apply()

    /** "auto" | "lan" | "wan" */
    var routeMode: String
        get() = sp.getString("route_mode", "auto") ?: "auto"
        set(value) = sp.edit().putString("route_mode", value.ifBlank { "auto" }).apply()

    /** "lan" | "wan" */
    var activeRoute: String
        get() = sp.getString("active_route", if (wanUrl.isNotBlank()) "wan" else "lan") ?: "wan"
        set(value) = sp.edit().putString("active_route", value).apply()

    /** Backward-compatible active base URL. */
    var serverUrl: String
        get() = effectiveBaseUrl()
        set(value) {
            val norm = normalizeUrl(value)
            sp.edit().putString("server_url", norm).apply()
            if (isLikelyLan(norm)) {
                lanUrl = norm
                activeRoute = "lan"
            } else {
                wanUrl = norm
                activeRoute = "wan"
            }
        }

    fun effectiveBaseUrl(): String {
        val lan = normalizeUrl(lanUrl)
        val wan = normalizeUrl(wanUrl)
        return when (routeMode) {
            "lan" -> lan.ifBlank { wan }
            "wan" -> wan.ifBlank { lan }
            else -> when {
                activeRoute == "lan" && lan.isNotBlank() -> lan
                wan.isNotBlank() -> wan
                else -> lan
            }
        }
    }

    fun activeRouteLabel(): String {
        val base = effectiveBaseUrl()
        if (base.isBlank()) return "未连接"
        return if (activeRoute == "lan" && base == normalizeUrl(lanUrl)) {
            "局域网直连"
        } else {
            "外网线路"
        }
    }

    fun hasAnyServerUrl(): Boolean = lanUrl.isNotBlank() || wanUrl.isNotBlank()

    var username: String
        get() = sp.getString("username", "admin") ?: "admin"
        set(value) = sp.edit().putString("username", value.trim()).apply()

    var password: String
        get() = sp.getString("password", "") ?: ""
        set(value) = sp.edit().putString("password", value).apply()

    var rememberLogin: Boolean
        get() = sp.getBoolean("remember_login", true)
        set(value) = sp.edit().putBoolean("remember_login", value).apply()

    var loggedIn: Boolean
        get() = sp.getBoolean("logged_in", false)
        set(value) = sp.edit().putBoolean("logged_in", value).apply()

    var sessionCookie: String
        get() = sp.getString("session_cookie", "") ?: ""
        set(value) = sp.edit().putString("session_cookie", value).apply()

    var defaultSubtitleOn: Boolean
        get() = sp.getBoolean("default_subtitle_on", true)
        set(value) = sp.edit().putBoolean("default_subtitle_on", value).apply()

    var defaultSpeed: Float
        get() = sp.getFloat("default_speed", 1.0f)
        set(value) = sp.edit().putFloat("default_speed", value).apply()

    var autoLandscape: Boolean
        get() = sp.getBoolean("auto_landscape", true)
        set(value) = sp.edit().putBoolean("auto_landscape", value).apply()

    // Playback quality: "direct" | "1080p" | "720p" | "480p" | "360p"
    var defaultQualityLan: String
        get() = sp.getString("default_quality_lan", "direct") ?: "direct"
        set(value) = sp.edit().putString("default_quality_lan", value.ifBlank { "direct" }).apply()

    var defaultQualityWan: String
        get() = sp.getString("default_quality_wan", "720p") ?: "720p"
        set(value) = sp.edit().putString("default_quality_wan", value.ifBlank { "720p" }).apply()

    var serverFfmpegAvailable: Boolean
        get() = sp.getBoolean("server_ffmpeg_available", false)
        set(value) = sp.edit().putBoolean("server_ffmpeg_available", value).apply()

    var serverEncoderLabel: String
        get() = sp.getString("server_encoder_label", "") ?: ""
        set(value) = sp.edit().putString("server_encoder_label", value).apply()

    // Local privacy app lock (salted SHA-256 hash stored only on this phone)
    val appLockEnabled: Boolean
        get() = sp.getString("app_lock_hash", "").orEmpty().isNotEmpty()

    var appLockAutoBg: Boolean
        get() = sp.getBoolean("app_lock_auto_bg", true)
        set(value) = sp.edit().putBoolean("app_lock_auto_bg", value).apply()

    fun setAppLockPassword(plain: String) {
        val salt = ByteArray(16).also { SecureRandom().nextBytes(it) }
        val saltHex = salt.joinToString("") { "%02x".format(it) }
        val hashHex = sha256Hex("$saltHex:$plain")
        sp.edit()
            .putString("app_lock_salt", saltHex)
            .putString("app_lock_hash", hashHex)
            .apply()
    }

    fun verifyAppLockPassword(plain: String): Boolean {
        val saltHex = sp.getString("app_lock_salt", "").orEmpty()
        val expected = sp.getString("app_lock_hash", "").orEmpty()
        if (saltHex.isEmpty() || expected.isEmpty()) return true
        val actual = sha256Hex("$saltHex:$plain")
        return MessageDigest.isEqual(
            actual.toByteArray(Charsets.UTF_8),
            expected.toByteArray(Charsets.UTF_8),
        )
    }

    fun disableAppLock() {
        sp.edit()
            .remove("app_lock_salt")
            .remove("app_lock_hash")
            .apply()
    }

    private fun sha256Hex(s: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(s.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    fun clearSession() {
        sp.edit()
            .putBoolean("logged_in", false)
            .putString("session_cookie", "")
            .apply()
    }

    companion object {
        fun normalizeUrl(raw: String): String {
            var s = raw.trim()
            if (s.isEmpty()) return ""
            if (!s.startsWith("http://", ignoreCase = true) &&
                !s.startsWith("https://", ignoreCase = true)
            ) {
                s = "http://$s"
            }
            return s.trimEnd('/')
        }

        fun isLikelyLan(url: String): Boolean {
            val low = url.lowercase()
            return low.contains("://192.168.") ||
                low.contains("://10.") ||
                low.contains("://172.16.") ||
                low.contains("://172.17.") ||
                low.contains("://172.18.") ||
                low.contains("://172.19.") ||
                low.contains("://172.2") ||
                low.contains("://172.30.") ||
                low.contains("://172.31.") ||
                low.contains("://127.") ||
                low.contains(".local")
        }
    }
}
