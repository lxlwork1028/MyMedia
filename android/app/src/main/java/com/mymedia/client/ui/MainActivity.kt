package com.mymedia.client.ui

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Parcelable
import android.provider.Settings
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.PopupMenu
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.GridLayoutManager
import androidx.recyclerview.widget.LinearLayoutManager
import coil.annotation.ExperimentalCoilApi
import coil.imageLoader
import coil.load
import coil.transform.RoundedCornersTransformation
import com.mymedia.client.MyMediaApp
import com.mymedia.client.R
import com.mymedia.client.data.Actor
import com.mymedia.client.data.ApiException
import com.mymedia.client.data.DownloadItem
import com.mymedia.client.data.Facets
import com.mymedia.client.data.Formatters
import com.mymedia.client.databinding.ActivityMainBinding
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import java.io.File

class MainActivity : AppCompatActivity() {

    private lateinit var b: ActivityMainBinding
    private val app by lazy { MyMediaApp.instance }

    private lateinit var movieAdapter: MovieAdapter
    private lateinit var actorAdapter: ActorAdapter
    private lateinit var facetAdapter: FacetAdapter
    private lateinit var downloadAdapter: DownloadAdapter

    private var currentTab: Int = R.id.tab_movies
    private var catKind: String = "makers" // makers | series | genres
    private var sortKey: String = "added_desc"
    private var sortLabel: String = "最新入库"
    private var query: String = ""

    private var filterActor: String = ""
    private var filterActorId: Int = 0
    private var filterMaker: String = ""
    private var filterSeries: String = ""
    private var filterGenre: String = ""
    private var filterMode: String = "" // "" | sub | unscraped | favorite

    private var cachedFacets: Facets? = null
    private var searchJob: Job? = null
    private var loadJob: Job? = null
    private var offlineMode: Boolean = false

    // Scroll state preservation so returning from DetailActivity never jumps back to top!
    private var activeListKind: String = ""
    private var activeSpanCount: Int = 0
    private var lastMovieQueryKey: String = ""
    private var lastOpenedMovieId: Int = 0
    private val savedScrollStates = mutableMapOf<Int, Parcelable?>()

    private val legacyStoragePermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        app.downloads.refreshStorageAndReload()
        updateStorageBanner()
        if (currentTab == R.id.tab_downloads) loadDownloads()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        b = ActivityMainBinding.inflate(layoutInflater)
        setContentView(b.root)

        movieAdapter = MovieAdapter(app.api) { m ->
            lastOpenedMovieId = m.id
            saveCurrentScrollState()
            startActivity(Intent(this, DetailActivity::class.java).putExtra("movie_id", m.id))
        }
        actorAdapter = ActorAdapter(app.api) { a ->
            saveCurrentScrollState()
            applyActorFilter(a)
        }
        facetAdapter = FacetAdapter { it ->
            saveCurrentScrollState()
            clearFilters()
            when (catKind) {
                "makers" -> filterMaker = it.name
                "series" -> filterSeries = it.name
                "genres" -> filterGenre = it.name
            }
            currentTab = R.id.tab_movies
            b.bottomNav.selectedItemId = R.id.tab_movies
            renderCurrentTab(resetScroll = true)
        }
        downloadAdapter = DownloadAdapter(
            onPrimaryAction = { d -> handleDownloadPrimaryAction(d) },
            onDelete = { d -> confirmDeleteDownload(d) },
        )

        offlineMode = intent.getBooleanExtra("offline_mode", false)
        val openTab = intent.getIntExtra("open_tab", 0)
        if (openTab != 0) {
            currentTab = openTab
        }

        handleIncomingFilter(intent)
        setupListeners()
        observeDownloads()
        updateRoutePill()
        updateAppLockUi()

        if (currentTab != R.id.tab_movies) {
            b.bottomNav.selectedItemId = currentTab
        }

        if (!offlineMode) {
            lifecycleScope.launch {
                if (app.prefs.routeMode == "auto" && app.prefs.lanUrl.isNotBlank()) {
                    val (url, _) = app.api.resolveBestRoute()
                    updateRoutePill()
                    if (app.prefs.rememberLogin && app.prefs.username.isNotBlank() && url.isNotBlank()) {
                        try {
                            val ck = app.api.login(url, app.prefs.username, app.prefs.password)
                            if (ck.isNotEmpty()) app.prefs.sessionCookie = ck
                        } catch (_: Exception) {
                        }
                    }
                }
                // Always sync server transcode/FFmpeg capability on launch
                try {
                    app.api.fetchStatus()
                    updateQualityButtons()
                } catch (_: Exception) {
                }
                if (currentTab == R.id.tab_movies && movieAdapter.itemCount == 0) {
                    loadMovies(resetScroll = false)
                } else if (currentTab == R.id.tab_settings) {
                    loadSettingsStatus()
                }
            }
        }
        renderCurrentTab(resetScroll = false)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val openTab = intent.getIntExtra("open_tab", 0)
        if (openTab != 0) {
            saveCurrentScrollState()
            currentTab = openTab
            b.bottomNav.selectedItemId = openTab
            renderCurrentTab(resetScroll = false)
            return
        }
        if (handleIncomingFilter(intent)) {
            saveCurrentScrollState()
            currentTab = R.id.tab_movies
            b.bottomNav.selectedItemId = R.id.tab_movies
            renderCurrentTab(resetScroll = true)
        }
    }

    private fun handleIncomingFilter(intent: Intent?): Boolean {
        if (intent == null) return false
        val actor = intent.getStringExtra("filter_actor").orEmpty()
        val maker = intent.getStringExtra("filter_maker").orEmpty()
        val series = intent.getStringExtra("filter_series").orEmpty()
        val genre = intent.getStringExtra("filter_genre").orEmpty()
        if (actor.isNotEmpty() || maker.isNotEmpty() || series.isNotEmpty() || genre.isNotEmpty()) {
            clearFilters()
            filterActor = actor
            filterActorId = intent.getIntExtra("filter_actor_id", 0)
            filterMaker = maker
            filterSeries = series
            filterGenre = genre
            return true
        }
        return false
    }

    private fun observeDownloads() {
        lifecycleScope.launch {
            app.downloads.itemsFlow.collectLatest { list ->
                if (currentTab == R.id.tab_downloads) {
                    downloadAdapter.submit(list)
                    updateDownloadsHeader(list)
                }
            }
        }
    }

    override fun onPause() {
        saveCurrentScrollState()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        updateRoutePill()
        updateAppLockUi()
        // Re-check persistent storage permission after returning from Android Settings
        if (app.downloads.hasPersistentStorageAccess()) {
            app.downloads.refreshStorageAndReload()
        }
        updateStorageBanner()

        if (currentTab == R.id.tab_movies && !offlineMode) {
            if (movieAdapter.itemCount > 0 && lastMovieQueryKey == currentMovieQueryKey()) {
                // Keep exact scroll position! Gently refresh only the movie we just viewed.
                ensureListAdapter("movies", movieSpanCount())
                restoreScrollState(R.id.tab_movies)
                if (lastOpenedMovieId > 0) {
                    val mid = lastOpenedMovieId
                    lifecycleScope.launch {
                        try {
                            val updated = app.api.fetchMovieDetail(mid)
                            movieAdapter.updateSingle(updated)
                        } catch (_: Exception) {
                        }
                    }
                }
            } else {
                loadMovies(resetScroll = false)
            }
        } else if (currentTab == R.id.tab_downloads) {
            val list = app.downloads.itemsFlow.value
            ensureListAdapter("downloads", 1)
            downloadAdapter.submit(list)
            updateDownloadsHeader(list)
            restoreScrollState(R.id.tab_downloads)
        }
    }

    private fun currentMovieQueryKey(): String =
        "$query|$filterActor|$filterMaker|$filterSeries|$filterGenre|$filterMode|$sortKey"

    private fun saveCurrentScrollState() {
        if (activeListKind.isNotEmpty() && b.listContainer.visibility == View.VISIBLE) {
            savedScrollStates[currentTab] = b.recyclerView.layoutManager?.onSaveInstanceState()
        }
    }

    private fun restoreScrollState(tabId: Int) {
        val state = savedScrollStates[tabId] ?: return
        b.recyclerView.post {
            b.recyclerView.layoutManager?.onRestoreInstanceState(state)
        }
    }

    private fun ensureListAdapter(kind: String, spanCount: Int) {
        if (activeListKind == kind && activeSpanCount == spanCount) return
        activeListKind = kind
        activeSpanCount = spanCount
        when (kind) {
            "movies" -> {
                b.recyclerView.layoutManager = GridLayoutManager(this, spanCount)
                b.recyclerView.adapter = movieAdapter
            }
            "actors" -> {
                b.recyclerView.layoutManager = GridLayoutManager(this, spanCount)
                b.recyclerView.adapter = actorAdapter
            }
            "categories" -> {
                b.recyclerView.layoutManager = LinearLayoutManager(this)
                b.recyclerView.adapter = facetAdapter
            }
            "downloads" -> {
                b.recyclerView.layoutManager = LinearLayoutManager(this)
                b.recyclerView.adapter = downloadAdapter
            }
        }
    }

    private fun setupListeners() {
        b.bottomNav.setOnItemSelectedListener { item ->
            if (currentTab != item.itemId) {
                saveCurrentScrollState()
                currentTab = item.itemId
                renderCurrentTab(resetScroll = false)
            }
            true
        }

        b.swipeRefresh.setOnRefreshListener {
            renderCurrentTab(forceFacets = true, resetScroll = false, forceReloadMovies = true)
        }

        b.btnRoutePill.setOnClickListener { showRouteModeMenu(b.btnRoutePill) }
        b.btnSetRouteMode.setOnClickListener { showRouteModeMenu(b.btnSetRouteMode) }
        b.btnReprobeRoute.setOnClickListener { reprobeAndRefresh() }
        b.btnSort.setOnClickListener { showSortMenu() }
        b.btnGrantStorage.setOnClickListener { requestPersistentStorage() }

        b.btnClearFilter.setOnClickListener {
            clearFilters()
            renderCurrentTab(resetScroll = true, forceReloadMovies = true)
        }

        b.etSearch.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(s: Editable?) {
                val txt = s?.toString().orEmpty().trim()
                if (txt == query) return
                query = txt
                searchJob?.cancel()
                searchJob = lifecycleScope.launch {
                    delay(280)
                    renderCurrentTab(resetScroll = true, forceReloadMovies = true)
                }
            }
        })

        // Category quick chips
        b.catFav.setOnClickListener {
            clearFilters()
            filterMode = "favorite"
            currentTab = R.id.tab_movies
            b.bottomNav.selectedItemId = R.id.tab_movies
            renderCurrentTab(resetScroll = true, forceReloadMovies = true)
        }
        b.catSub.setOnClickListener {
            clearFilters()
            filterMode = "sub"
            currentTab = R.id.tab_movies
            b.bottomNav.selectedItemId = R.id.tab_movies
            renderCurrentTab(resetScroll = true, forceReloadMovies = true)
        }
        b.catUnscraped.setOnClickListener {
            clearFilters()
            filterMode = "unscraped"
            currentTab = R.id.tab_movies
            b.bottomNav.selectedItemId = R.id.tab_movies
            renderCurrentTab(resetScroll = true, forceReloadMovies = true)
        }
        b.catMakers.setOnClickListener { catKind = "makers"; loadCategories() }
        b.catSeries.setOnClickListener { catKind = "series"; loadCategories() }
        b.catGenres.setOnClickListener { catKind = "genres"; loadCategories() }

        // Settings controls
        b.swDefaultSub.isChecked = app.prefs.defaultSubtitleOn
        b.swDefaultSub.setOnCheckedChangeListener { _, checked ->
            app.prefs.defaultSubtitleOn = checked
        }
        b.swAutoLandscape.isChecked = app.prefs.autoLandscape
        b.swAutoLandscape.setOnCheckedChangeListener { _, checked ->
            app.prefs.autoLandscape = checked
        }
        b.btnDefaultSpeed.text = formatSpeed(app.prefs.defaultSpeed)
        b.btnDefaultSpeed.setOnClickListener { showSpeedMenu() }
        updateQualityButtons()
        b.btnQualityLan.setOnClickListener { showQualityMenu(isWan = false) }
        b.btnQualityWan.setOnClickListener { showQualityMenu(isWan = true) }

        // Local Privacy App Lock
        b.swAutoLockBg.isChecked = app.prefs.appLockAutoBg
        b.swAutoLockBg.setOnCheckedChangeListener { _, checked ->
            app.prefs.appLockAutoBg = checked
        }
        b.btnConfigAppLock.setOnClickListener { showAppLockDialog() }
        b.btnLockNow.setOnClickListener { app.lockNow(this) }

        b.btnClearCache.setOnClickListener { clearImageCache() }
        b.btnSwitchServer.setOnClickListener {
            lifecycleScope.launch {
                app.api.logout()
                app.prefs.clearSession()
                startActivity(Intent(this@MainActivity, LoginActivity::class.java).putExtra("force_show", true))
                finish()
            }
        }
    }

    private fun updateAppLockUi() {
        val enabled = app.prefs.appLockEnabled
        b.tvAppLockStatus.text = if (enabled) "已开启（启动与后台返回需解锁）" else "未开启"
        b.btnConfigAppLock.text = if (enabled) "修改 / 关闭" else "设置密码"
        b.btnLockNow.visibility = if (enabled) View.VISIBLE else View.GONE
        b.swAutoLockBg.isEnabled = enabled
    }

    private fun showAppLockDialog() {
        if (!app.prefs.appLockEnabled) {
            showSetPasswordDialog(requireOld = false)
        } else {
            val opts = arrayOf("修改解锁密码", "关闭隐私锁")
            AlertDialog.Builder(this)
                .setTitle("本地隐私锁")
                .setItems(opts) { _, which ->
                    if (which == 0) showSetPasswordDialog(requireOld = true)
                    else showDisableLockDialog()
                }
                .show()
        }
    }

    private fun showSetPasswordDialog(requireOld: Boolean) {
        val wrap = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(56, 24, 56, 8)
        }
        val etOld = if (requireOld) EditText(this).apply {
            hint = "当前解锁密码"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        } else null
        val etNew = EditText(this).apply {
            hint = "新密码（至少 4 位，支持数字或字母）"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        val etConfirm = EditText(this).apply {
            hint = "再次输入新密码"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        if (etOld != null) wrap.addView(etOld)
        wrap.addView(etNew)
        wrap.addView(etConfirm)

        AlertDialog.Builder(this)
            .setTitle(if (requireOld) "修改本地解锁密码" else "设置本地解锁密码")
            .setView(wrap)
            .setPositiveButton("保存") { _, _ ->
                if (requireOld && !app.prefs.verifyAppLockPassword(etOld?.text?.toString().orEmpty())) {
                    Toast.makeText(this, "当前密码不正确", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                val p1 = etNew.text?.toString().orEmpty()
                val p2 = etConfirm.text?.toString().orEmpty()
                if (p1.length < 4) {
                    Toast.makeText(this, "密码长度至少 4 位", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                if (p1 != p2) {
                    Toast.makeText(this, "两次输入的密码不一致", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                app.prefs.setAppLockPassword(p1)
                app.markUnlocked()
                updateAppLockUi()
                Toast.makeText(this, "已开启本地隐私锁", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun showDisableLockDialog() {
        val wrap = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(56, 24, 56, 8)
        }
        val etOld = EditText(this).apply {
            hint = "输入当前解锁密码以关闭"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        wrap.addView(etOld)
        AlertDialog.Builder(this)
            .setTitle("关闭本地隐私锁")
            .setView(wrap)
            .setPositiveButton("确认关闭") { _, _ ->
                if (!app.prefs.verifyAppLockPassword(etOld.text?.toString().orEmpty())) {
                    Toast.makeText(this, "密码错误，未关闭", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                app.prefs.disableAppLock()
                updateAppLockUi()
                Toast.makeText(this, "已关闭本地隐私锁", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun requestPersistentStorage() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            try {
                val i = Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION).apply {
                    data = Uri.parse("package:$packageName")
                }
                startActivity(i)
            } catch (_: Exception) {
                startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
            }
        } else {
            legacyStoragePermLauncher.launch(
                arrayOf(
                    Manifest.permission.WRITE_EXTERNAL_STORAGE,
                    Manifest.permission.READ_EXTERNAL_STORAGE,
                )
            )
        }
    }

    private fun updateStorageBanner() {
        if (currentTab != R.id.tab_downloads) {
            b.storageBanner.visibility = View.GONE
            return
        }
        if (app.downloads.isUsingPersistentStorage()) {
            b.storageBanner.visibility = View.VISIBLE
            b.tvStorageBanner.text = "缓存位置：/Movies/MyMedia/（已隐藏相册，升级/卸载均保留）"
            b.btnGrantStorage.visibility = View.GONE
        } else {
            b.storageBanner.visibility = View.VISIBLE
            b.tvStorageBanner.text = "当前使用应用私有目录（卸载会清除）。开启权限后可保存至 /Movies/MyMedia/ 永久保留。"
            b.btnGrantStorage.visibility = View.VISIBLE
        }
    }

    private fun routeModeLabel(mode: String): String = when (mode) {
        "lan" -> "仅局域网"
        "wan" -> "仅外网"
        else -> "自动"
    }

    private fun updateRoutePill() {
        val label = if (app.prefs.effectiveBaseUrl().isBlank()) "未连接" else {
            if (app.prefs.activeRoute == "lan" && app.prefs.lanUrl.isNotBlank()) "局域网" else "外网"
        }
        b.btnRoutePill.text = "$label ▾"
        b.btnRoutePill.setTextColor(
            getColor(if (label == "局域网") R.color.emerald else R.color.accent_cyan)
        )
        b.btnSetRouteMode.text = "线路模式：${routeModeLabel(app.prefs.routeMode)} ▾"
    }

    private fun showRouteModeMenu(anchor: View) {
        val modes = listOf(
            "auto" to "自动优先局域网",
            "lan" to "强制局域网 IP",
            "wan" to "强制外网 DDNS",
        )
        val pm = PopupMenu(this, anchor)
        modes.forEachIndexed { idx, p -> pm.menu.add(0, idx, idx, p.second) }
        pm.setOnMenuItemClickListener { item ->
            val chosen = modes[item.itemId].first
            if (chosen == "lan" && app.prefs.lanUrl.isBlank()) {
                Toast.makeText(this, "尚未配置局域网地址，请在「切换服务器」中填写", Toast.LENGTH_SHORT).show()
                return@setOnMenuItemClickListener true
            }
            if (chosen == "wan" && app.prefs.wanUrl.isBlank()) {
                Toast.makeText(this, "尚未配置外网地址，请在「切换服务器」中填写", Toast.LENGTH_SHORT).show()
                return@setOnMenuItemClickListener true
            }
            app.prefs.routeMode = chosen
            reprobeAndRefresh()
            true
        }
        pm.show()
    }

    private fun reprobeAndRefresh() {
        lifecycleScope.launch {
            Toast.makeText(this@MainActivity, "正在探测最佳线路...", Toast.LENGTH_SHORT).show()
            val (url, route) = app.api.resolveBestRoute()
            updateRoutePill()
            if (url.isNotBlank() && app.prefs.rememberLogin && app.prefs.username.isNotBlank()) {
                try {
                    val ck = app.api.login(url, app.prefs.username, app.prefs.password)
                    if (ck.isNotEmpty()) app.prefs.sessionCookie = ck
                } catch (_: Exception) {
                }
            }
            val desc = if (route == "lan") "局域网直连 ($url)" else "外网线路 ($url)"
            Toast.makeText(this@MainActivity, "当前线路：$desc", Toast.LENGTH_SHORT).show()
            offlineMode = false
            try {
                app.api.fetchStatus()
            } catch (_: Exception) {
            }
            updateQualityButtons()
            if (currentTab == R.id.tab_settings) {
                loadSettingsStatus()
            } else {
                renderCurrentTab(forceFacets = true, resetScroll = false, forceReloadMovies = true)
            }
        }
    }

    private fun clearFilters() {
        filterActor = ""
        filterActorId = 0
        filterMaker = ""
        filterSeries = ""
        filterGenre = ""
        filterMode = ""
    }

    private fun applyActorFilter(a: Actor) {
        clearFilters()
        filterActor = a.name
        filterActorId = a.id
        currentTab = R.id.tab_movies
        b.bottomNav.selectedItemId = R.id.tab_movies
        renderCurrentTab(resetScroll = true, forceReloadMovies = true)
    }

    private fun showSortMenu() {
        val opts = listOf(
            "added_desc" to "最新入库",
            "date_desc" to "发行日期 ↓",
            "date_asc" to "发行日期 ↑",
            "code_asc" to "番号 A-Z",
            "score_desc" to "评分最高",
            "played_desc" to "最近观看",
            "size_desc" to "文件大小 ↓",
        )
        val pm = PopupMenu(this, b.btnSort)
        opts.forEachIndexed { idx, pair -> pm.menu.add(0, idx, idx, pair.second) }
        pm.setOnMenuItemClickListener { item ->
            val chosen = opts[item.itemId]
            sortKey = chosen.first
            sortLabel = chosen.second
            b.btnSort.text = "$sortLabel ▾"
            loadMovies(resetScroll = true)
            true
        }
        pm.show()
    }

    private fun showSpeedMenu() {
        val speeds = listOf(0.75f, 1.0f, 1.25f, 1.5f, 2.0f)
        val pm = PopupMenu(this, b.btnDefaultSpeed)
        speeds.forEachIndexed { idx, sp -> pm.menu.add(0, idx, idx, formatSpeed(sp)) }
        pm.setOnMenuItemClickListener { item ->
            val sp = speeds[item.itemId]
            app.prefs.defaultSpeed = sp
            b.btnDefaultSpeed.text = formatSpeed(sp)
            true
        }
        pm.show()
    }

    private fun formatSpeed(sp: Float): String = if (sp == 1.0f) "1.0x" else "${sp}x"

    private fun qualityLabel(q: String): String = if (q == "direct") "原画" else q

    private fun updateQualityButtons() {
        b.btnQualityLan.text = "${qualityLabel(app.prefs.defaultQualityLan)} ▾"
        b.btnQualityWan.text = "${qualityLabel(app.prefs.defaultQualityWan)} ▾"
    }

    private fun showQualityMenu(isWan: Boolean) {
        val opts = listOf(
            "direct" to "原画 (直链)",
            "1080p" to "1080p (转码)",
            "720p" to "720p (转码·推荐)",
            "480p" to "480p (转码)",
            "360p" to "360p (转码)",
        )
        val anchor = if (isWan) b.btnQualityWan else b.btnQualityLan
        val pm = PopupMenu(this, anchor)
        opts.forEachIndexed { idx, p -> pm.menu.add(0, idx, idx, p.second) }
        pm.setOnMenuItemClickListener { item ->
            val q = opts[item.itemId].first
            if (isWan) app.prefs.defaultQualityWan = q else app.prefs.defaultQualityLan = q
            updateQualityButtons()
            true
        }
        pm.show()
    }

    @OptIn(ExperimentalCoilApi::class)
    private fun clearImageCache() {
        imageLoader.memoryCache?.clear()
        imageLoader.diskCache?.clear()
        Toast.makeText(this, "已清除封面缓存", Toast.LENGTH_SHORT).show()
    }

    private fun movieSpanCount(): Int {
        val widthDp = resources.configuration.screenWidthDp
        return (widthDp / 165).coerceIn(2, 6)
    }

    private fun actorSpanCount(): Int {
        val widthDp = resources.configuration.screenWidthDp
        return (widthDp / 120).coerceIn(3, 7)
    }

    private fun renderCurrentTab(
        forceFacets: Boolean = false,
        resetScroll: Boolean = false,
        forceReloadMovies: Boolean = false,
    ) {
        updateRoutePill()
        updateStorageBanner()
        when (currentTab) {
            R.id.tab_movies -> {
                b.settingsPane.visibility = View.GONE
                b.listContainer.visibility = View.VISIBLE
                b.etSearch.visibility = View.VISIBLE
                b.btnSort.visibility = View.VISIBLE
                b.btnRoutePill.visibility = View.VISIBLE
                b.catTabRow.visibility = View.GONE
                updateFilterBanner()
                if (!forceReloadMovies && !resetScroll && movieAdapter.itemCount > 0 && lastMovieQueryKey == currentMovieQueryKey()) {
                    ensureListAdapter("movies", movieSpanCount())
                    b.tvEmpty.visibility = View.GONE
                    restoreScrollState(R.id.tab_movies)
                } else {
                    loadMovies(resetScroll = resetScroll)
                }
            }
            R.id.tab_actors -> {
                b.settingsPane.visibility = View.GONE
                b.listContainer.visibility = View.VISIBLE
                b.etSearch.visibility = View.VISIBLE
                b.btnSort.visibility = View.GONE
                b.btnRoutePill.visibility = View.VISIBLE
                b.catTabRow.visibility = View.GONE
                b.filterBanner.visibility = View.GONE
                b.tvPageTitle.text = "按演员分类"
                loadActors()
            }
            R.id.tab_categories -> {
                b.settingsPane.visibility = View.GONE
                b.listContainer.visibility = View.VISIBLE
                b.etSearch.visibility = View.GONE
                b.btnSort.visibility = View.GONE
                b.btnRoutePill.visibility = View.VISIBLE
                b.catTabRow.visibility = View.VISIBLE
                b.filterBanner.visibility = View.GONE
                b.tvPageTitle.text = "分类浏览"
                loadCategories(force = forceFacets)
            }
            R.id.tab_downloads -> {
                b.settingsPane.visibility = View.GONE
                b.listContainer.visibility = View.VISIBLE
                b.etSearch.visibility = View.GONE
                b.btnSort.visibility = View.GONE
                b.btnRoutePill.visibility = View.GONE
                b.catTabRow.visibility = View.GONE
                b.filterBanner.visibility = View.GONE
                loadDownloads()
            }
            R.id.tab_settings -> {
                b.listContainer.visibility = View.GONE
                b.tvEmpty.visibility = View.GONE
                b.etSearch.visibility = View.GONE
                b.btnSort.visibility = View.GONE
                b.btnRoutePill.visibility = View.VISIBLE
                b.catTabRow.visibility = View.GONE
                b.filterBanner.visibility = View.GONE
                b.settingsPane.visibility = View.VISIBLE
                b.tvPageTitle.text = "设置"
                loadSettingsStatus()
            }
        }
    }

    private fun loadDownloads() {
        b.swipeRefresh.isRefreshing = false
        updateStorageBanner()
        val list = app.downloads.itemsFlow.value
        ensureListAdapter("downloads", 1)
        downloadAdapter.submit(list)
        updateDownloadsHeader(list)
        restoreScrollState(R.id.tab_downloads)
    }

    private fun updateDownloadsHeader(list: List<DownloadItem>) {
        val used = Formatters.bytes(app.downloads.totalUsedBytes())
        val free = Formatters.bytes(app.downloads.freeSpaceBytes())
        b.tvPageTitle.text = "已下载 (${list.size}) · 已用 $used"
        if (list.isEmpty()) {
            b.tvEmpty.visibility = View.VISIBLE
            b.tvEmpty.text = "还没有缓存下载的影片\n进入影片详情页点击「缓存下载」即可离线观看\n手机剩余可用空间：$free"
        } else {
            b.tvEmpty.visibility = View.GONE
        }
    }

    private fun handleDownloadPrimaryAction(d: DownloadItem) {
        when (d.status) {
            "completed" -> {
                val f = File(d.videoPath)
                if (!f.isFile) {
                    Toast.makeText(this, "本地文件不存在，请删除后重新下载", Toast.LENGTH_SHORT).show()
                    return
                }
                val hasLocalSub = d.subPath.isNotBlank() && File(d.subPath).isFile
                startActivity(
                    Intent(this, PlayerActivity::class.java)
                        .putExtra("movie_id", d.movieId)
                        .putExtra("title", d.title)
                        .putExtra("code", d.code)
                        .putExtra("stream_url", Uri.fromFile(f).toString())
                        .putExtra("has_subtitle", hasLocalSub)
                        .putExtra("sub_vtt_url", if (hasLocalSub) Uri.fromFile(File(d.subPath)).toString() else "")
                        .putExtra("sub_srt_url", "")
                        .putExtra("last_position_sec", d.lastPositionSec)
                        .putExtra("is_offline", true)
                )
            }
            "downloading", "queued" -> app.downloads.pause(d.movieId)
            else -> app.downloads.resume(d.movieId)
        }
    }

    private fun confirmDeleteDownload(d: DownloadItem) {
        AlertDialog.Builder(this)
            .setTitle("删除本地缓存")
            .setMessage("确定删除「${d.code.ifBlank { d.title }}」的离线缓存文件吗？")
            .setPositiveButton("删除") { _, _ ->
                app.downloads.delete(d.movieId)
                Toast.makeText(this, "已删除缓存", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun updateFilterBanner() {
        val hasFilter = filterActor.isNotEmpty() || filterMaker.isNotEmpty() ||
            filterSeries.isNotEmpty() || filterGenre.isNotEmpty() || filterMode.isNotEmpty()
        if (!hasFilter) {
            b.filterBanner.visibility = View.GONE
            b.tvPageTitle.text = "全部影片"
            return
        }
        b.filterBanner.visibility = View.VISIBLE
        if (filterActor.isNotEmpty()) {
            b.tvPageTitle.text = filterActor
            b.tvFilterTitle.text = "演员：$filterActor"
            b.tvFilterSub.text = "点击右侧可返回全部影片"
            if (filterActorId > 0) {
                b.ivFilterAvatar.visibility = View.VISIBLE
                b.ivFilterAvatar.load(app.api.actorAvatarUrl(filterActorId)) {
                    transformations(RoundedCornersTransformation(16f))
                }
            } else {
                b.ivFilterAvatar.visibility = View.GONE
            }
        } else {
            b.ivFilterAvatar.visibility = View.GONE
            val label = when {
                filterMaker.isNotEmpty() -> "片商：$filterMaker"
                filterSeries.isNotEmpty() -> "系列：$filterSeries"
                filterGenre.isNotEmpty() -> "标签：$filterGenre"
                filterMode == "favorite" -> "收藏影片"
                filterMode == "sub" -> "筛选：中文字幕"
                filterMode == "unscraped" -> "筛选：未刮削"
                else -> "筛选中"
            }
            b.tvPageTitle.text = label
            b.tvFilterTitle.text = label
            b.tvFilterSub.text = "点击右侧可清除筛选"
        }
    }

    private fun loadMovies(resetScroll: Boolean = false) {
        val qKey = currentMovieQueryKey()
        val prevState = if (resetScroll) null else (b.recyclerView.layoutManager?.onSaveInstanceState() ?: savedScrollStates[R.id.tab_movies])
        loadJob?.cancel()
        loadJob = lifecycleScope.launch {
            try {
                val (items, total) = app.api.fetchMovies(
                    q = query,
                    actor = filterActor,
                    maker = filterMaker,
                    series = filterSeries,
                    genre = filterGenre,
                    filterMode = filterMode,
                    sort = sortKey,
                )
                updateRoutePill()
                ensureListAdapter("movies", movieSpanCount())
                movieAdapter.submit(items)
                lastMovieQueryKey = qKey
                if (resetScroll) {
                    savedScrollStates.remove(R.id.tab_movies)
                    b.recyclerView.scrollToPosition(0)
                } else if (prevState != null) {
                    b.recyclerView.post {
                        b.recyclerView.layoutManager?.onRestoreInstanceState(prevState)
                    }
                }
                if (items.isEmpty()) {
                    b.tvEmpty.visibility = View.VISIBLE
                    b.tvEmpty.text = if (query.isNotBlank()) "未找到匹配「$query」的影片" else "暂无影片"
                } else {
                    b.tvEmpty.visibility = View.GONE
                }
                if (filterActor.isNotEmpty()) {
                    b.tvFilterSub.text = "共收录 $total 部作品"
                } else if (filterMaker.isEmpty() && filterSeries.isEmpty() && filterGenre.isEmpty() && filterMode.isEmpty()) {
                    b.tvPageTitle.text = "全部影片 ($total)"
                }
            } catch (e: ApiException) {
                handleApiError(e)
            } catch (e: Exception) {
                showEmptyError(e.message ?: "加载失败")
            } finally {
                b.swipeRefresh.isRefreshing = false
            }
        }
    }

    private fun loadActors() {
        loadJob?.cancel()
        loadJob = lifecycleScope.launch {
            try {
                val list = app.api.fetchActors(query)
                updateRoutePill()
                ensureListAdapter("actors", actorSpanCount())
                actorAdapter.submit(list)
                restoreScrollState(R.id.tab_actors)
                b.tvPageTitle.text = "按演员分类 (${list.size})"
                if (list.isEmpty()) {
                    b.tvEmpty.visibility = View.VISIBLE
                    b.tvEmpty.text = "暂无演员分类"
                } else {
                    b.tvEmpty.visibility = View.GONE
                }
            } catch (e: ApiException) {
                handleApiError(e)
            } catch (e: Exception) {
                showEmptyError(e.message ?: "加载演员失败")
            } finally {
                b.swipeRefresh.isRefreshing = false
            }
        }
    }

    private fun loadCategories(force: Boolean = false) {
        loadJob?.cancel()
        loadJob = lifecycleScope.launch {
            try {
                val facets = if (!force && cachedFacets != null) cachedFacets!! else app.api.fetchFacets().also { cachedFacets = it }
                val list = when (catKind) {
                    "series" -> facets.series
                    "genres" -> facets.genres
                    else -> facets.makers
                }
                b.catMakers.setBackgroundResource(if (catKind == "makers") R.drawable.bg_badge_hd else R.drawable.bg_pill)
                b.catSeries.setBackgroundResource(if (catKind == "series") R.drawable.bg_badge_hd else R.drawable.bg_pill)
                b.catGenres.setBackgroundResource(if (catKind == "genres") R.drawable.bg_badge_hd else R.drawable.bg_pill)
                ensureListAdapter("categories", 1)
                facetAdapter.submit(list)
                restoreScrollState(R.id.tab_categories)
                b.tvEmpty.visibility = if (list.isEmpty()) View.VISIBLE else View.GONE
                b.tvEmpty.text = "暂无该分类数据"
            } catch (e: ApiException) {
                handleApiError(e)
            } catch (e: Exception) {
                showEmptyError(e.message ?: "加载分类失败")
            } finally {
                b.swipeRefresh.isRefreshing = false
            }
        }
    }

    private fun loadSettingsStatus() {
        val routeDesc = app.prefs.activeRouteLabel()
        b.tvSetServer.text =
            "当前线路：$routeDesc（${app.prefs.effectiveBaseUrl()}）\n" +
            "局域网地址：${app.prefs.lanUrl.ifBlank { "未填写" }}\n" +
            "外网地址：${app.prefs.wanUrl.ifBlank { "未填写" }}\n" +
            "账号：${app.prefs.username}"
        b.tvSetStats.text = "正在获取媒体库信息..."
        lifecycleScope.launch {
            try {
                val (ver, stats) = app.api.fetchStatus()
                val used = Formatters.bytes(app.downloads.totalUsedBytes())
                val free = Formatters.bytes(app.downloads.freeSpaceBytes())
                b.tvSetStats.text =
                    "服务端版本：MyMedia v$ver\n" +
                    "影片总数：${stats.total} 部（已刮削 ${stats.scraped} / 未刮削 ${stats.unscraped}）\n" +
                    "收藏影片：${stats.favorites} 部 · 演员：${stats.actors} 位 · 中文字幕：${stats.sub} 部\n" +
                    "服务端总容量：${Formatters.bytes(stats.totalBytes)}\n" +
                    "服务端转码：${if (app.prefs.serverFfmpegAvailable) "已就绪（${app.prefs.serverEncoderLabel}）" else "未检测到 FFmpeg（仅原画）"}\n" +
                    "本机缓存：${app.downloads.storageLabel()}\n" +
                    "缓存已用：$used · 剩余空间：$free"
            } catch (e: ApiException) {
                handleApiError(e)
            } catch (e: Exception) {
                b.tvSetStats.text = "获取状态失败：${e.message}"
            }
        }
    }

    private fun showEmptyError(msg: String) {
        b.tvEmpty.visibility = View.VISIBLE
        b.tvEmpty.text = "加载出错：$msg\n下拉重试，或切换到「已下载」查看离线视频"
    }

    private fun handleApiError(e: ApiException) {
        if (e.code == 401) {
            Toast.makeText(this, "登录已过期，请重新登录", Toast.LENGTH_SHORT).show()
            app.prefs.clearSession()
            startActivity(Intent(this, LoginActivity::class.java).putExtra("force_show", true))
            finish()
        } else {
            showEmptyError(e.message ?: "HTTP ${e.code}")
        }
    }
}
