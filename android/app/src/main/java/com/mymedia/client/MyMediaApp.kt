package com.mymedia.client

import android.app.Activity
import android.app.Application
import android.content.Intent
import android.os.Bundle
import coil.ImageLoader
import coil.ImageLoaderFactory
import com.mymedia.client.data.ApiClient
import com.mymedia.client.data.OfflineDownloadManager
import com.mymedia.client.data.Prefs
import com.mymedia.client.ui.AppLockActivity

class MyMediaApp : Application(), ImageLoaderFactory {
    lateinit var prefs: Prefs
        private set
    lateinit var api: ApiClient
        private set
    lateinit var downloads: OfflineDownloadManager
        private set

    @Volatile
    private var unlockedInSession: Boolean = false
    private var startedActivities: Int = 0
    private var lastBackgroundAt: Long = 0L

    override fun onCreate() {
        super.onCreate()
        instance = this
        prefs = Prefs(this)
        api = ApiClient(prefs)
        downloads = OfflineDownloadManager(this, api)
        unlockedInSession = !prefs.appLockEnabled

        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) {}

            override fun onActivityStarted(activity: Activity) {
                if (startedActivities == 0 && lastBackgroundAt > 0L) {
                    val elapsed = System.currentTimeMillis() - lastBackgroundAt
                    if (prefs.appLockEnabled && prefs.appLockAutoBg && elapsed >= 15_000L) {
                        unlockedInSession = false
                    }
                }
                startedActivities++
            }

            override fun onActivityResumed(activity: Activity) {
                if (activity is AppLockActivity) return
                if (prefs.appLockEnabled && !unlockedInSession) {
                    val i = Intent(activity, AppLockActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    activity.startActivity(i)
                }
            }

            override fun onActivityPaused(activity: Activity) {}

            override fun onActivityStopped(activity: Activity) {
                startedActivities = (startedActivities - 1).coerceAtLeast(0)
                if (startedActivities == 0) {
                    lastBackgroundAt = System.currentTimeMillis()
                }
            }

            override fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) {}
            override fun onActivityDestroyed(activity: Activity) {}
        })
    }

    fun markUnlocked() {
        unlockedInSession = true
        lastBackgroundAt = 0L
    }

    fun lockNow(from: Activity) {
        if (!prefs.appLockEnabled) return
        unlockedInSession = false
        val i = Intent(from, AppLockActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        from.startActivity(i)
    }

    override fun newImageLoader(): ImageLoader {
        return ImageLoader.Builder(this)
            .okHttpClient(api.imageClient)
            .crossfade(true)
            .build()
    }

    companion object {
        lateinit var instance: MyMediaApp
            private set
    }
}
