package com.mymedia.client.ui

import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.mymedia.client.MyMediaApp
import com.mymedia.client.R
import com.mymedia.client.data.Prefs
import com.mymedia.client.data.SsdpDiscovery
import com.mymedia.client.databinding.ActivityLoginBinding
import kotlinx.coroutines.launch

class LoginActivity : AppCompatActivity() {

    private lateinit var b: ActivityLoginBinding
    private val app by lazy { MyMediaApp.instance }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val prefs = app.prefs
        val forceShow = intent.getBooleanExtra("force_show", false)
        if (!forceShow && prefs.loggedIn && prefs.rememberLogin && prefs.hasAnyServerUrl()) {
            // Silently resolve LAN vs WAN in background on MainActivity startup
            openMain()
            return
        }

        b = ActivityLoginBinding.inflate(layoutInflater)
        setContentView(b.root)

        b.etLanUrl.setText(prefs.lanUrl)
        b.etWanUrl.setText(prefs.wanUrl)
        b.etUsername.setText(prefs.username.ifBlank { "admin" })
        if (prefs.rememberLogin) {
            b.etPassword.setText(prefs.password)
        }
        b.cbRemember.isChecked = prefs.rememberLogin
        when (prefs.routeMode) {
            "lan" -> b.rbLan.isChecked = true
            "wan" -> b.rbWan.isChecked = true
            else -> b.rbAuto.isChecked = true
        }

        if (app.downloads.hasAnyDownloads()) {
            b.btnOfflineMode.visibility = View.VISIBLE
            b.btnOfflineMode.setOnClickListener {
                startActivity(
                    Intent(this, MainActivity::class.java)
                        .putExtra("open_tab", R.id.tab_downloads)
                        .putExtra("offline_mode", true)
                )
                finish()
            }
        }

        b.btnDiscoverLan.setOnClickListener { discoverLan() }
        b.btnLogin.setOnClickListener { attemptLogin() }
    }

    private fun discoverLan() {
        b.btnDiscoverLan.isEnabled = false
        b.btnDiscoverLan.text = "搜索中"
        lifecycleScope.launch {
            try {
                val found = SsdpDiscovery.discoverMyMediaServers(this@LoginActivity, app.api)
                when {
                    found.isEmpty() -> {
                        Toast.makeText(this@LoginActivity, "局域网内未发现 MyMedia，请确认在同一 Wi-Fi 且开启了 DLNA", Toast.LENGTH_SHORT).show()
                    }
                    found.size == 1 -> {
                        b.etLanUrl.setText(found[0])
                        Toast.makeText(this@LoginActivity, "已发现：${found[0]}", Toast.LENGTH_SHORT).show()
                    }
                    else -> {
                        AlertDialog.Builder(this@LoginActivity)
                            .setTitle("选择局域网媒体库")
                            .setItems(found.toTypedArray()) { _, which ->
                                b.etLanUrl.setText(found[which])
                            }
                            .show()
                    }
                }
            } finally {
                b.btnDiscoverLan.isEnabled = true
                b.btnDiscoverLan.text = "发现"
            }
        }
    }

    private fun attemptLogin() {
        val rawLan = Prefs.normalizeUrl(b.etLanUrl.text?.toString().orEmpty())
        val rawWan = Prefs.normalizeUrl(b.etWanUrl.text?.toString().orEmpty())
        val user = b.etUsername.text?.toString().orEmpty().trim()
        val pass = b.etPassword.text?.toString().orEmpty()
        val remember = b.cbRemember.isChecked
        val mode = when {
            b.rbLan.isChecked -> "lan"
            b.rbWan.isChecked -> "wan"
            else -> "auto"
        }

        if (rawLan.isEmpty() && rawWan.isEmpty()) {
            showError("请至少填写一个地址（局域网 IP 或外网 DDNS 域名）")
            return
        }
        if (mode == "lan" && rawLan.isEmpty()) {
            showError("已选择「局域网」线路，请填写局域网地址")
            return
        }
        if (mode == "wan" && rawWan.isEmpty()) {
            showError("已选择「外网域名」线路，请填写外网 DDNS/公网地址")
            return
        }
        if (user.isEmpty()) {
            showError("请填写用户名")
            return
        }

        b.tvError.visibility = View.GONE
        b.btnLogin.isEnabled = false
        b.btnLogin.text = "正在探测并登录..."

        lifecycleScope.launch {
            try {
                val (targetUrl, chosenRoute) = app.api.resolveBestRoute(rawLan, rawWan, mode)
                val health = app.api.health(targetUrl)
                if (!health.initialized) {
                    throw IllegalStateException("该媒体库尚未完成首次初始化，请先在电脑浏览器打开完成设置")
                }
                val cookie = if (health.authEnabled) {
                    app.api.login(targetUrl, user, pass)
                } else {
                    ""
                }
                app.prefs.apply {
                    lanUrl = rawLan
                    wanUrl = rawWan
                    routeMode = mode
                    activeRoute = chosenRoute
                    username = user
                    password = if (remember) pass else ""
                    rememberLogin = remember
                    sessionCookie = cookie
                    loggedIn = true
                }
                val label = if (chosenRoute == "lan") "局域网直连" else "外网线路"
                Toast.makeText(this@LoginActivity, "已连接（$label）", Toast.LENGTH_SHORT).show()
                openMain()
            } catch (e: Exception) {
                showError(e.message ?: "连接失败，请检查地址、端口、网络与账号密码")
                b.btnLogin.isEnabled = true
                b.btnLogin.text = "连接并登录"
            }
        }
    }

    private fun showError(msg: String) {
        b.tvError.text = msg
        b.tvError.visibility = View.VISIBLE
    }

    private fun openMain() {
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }
}
