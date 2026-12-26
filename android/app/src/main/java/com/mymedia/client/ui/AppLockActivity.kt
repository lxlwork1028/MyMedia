package com.mymedia.client.ui

import android.os.Bundle
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import com.mymedia.client.MyMediaApp
import com.mymedia.client.databinding.ActivityAppLockBinding

class AppLockActivity : AppCompatActivity() {

    private lateinit var b: ActivityAppLockBinding
    private val app by lazy { MyMediaApp.instance }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Prevent screenshots/recent-apps thumbnail leakage while locked
        window.setFlags(
            WindowManager.LayoutParams.FLAG_SECURE,
            WindowManager.LayoutParams.FLAG_SECURE,
        )
        b = ActivityAppLockBinding.inflate(layoutInflater)
        setContentView(b.root)

        if (!app.prefs.appLockEnabled) {
            app.markUnlocked()
            finish()
            return
        }

        b.btnUnlock.setOnClickListener { tryUnlock() }
        b.etLockPassword.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                tryUnlock()
                true
            } else false
        }

        // Do not allow bypassing lock screen with Back button
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                moveTaskToBack(true)
            }
        })
    }

    private fun tryUnlock() {
        val pw = b.etLockPassword.text?.toString().orEmpty()
        if (pw.isEmpty()) {
            b.tvLockError.text = "请输入解锁密码"
            b.tvLockError.visibility = View.VISIBLE
            return
        }
        if (app.prefs.verifyAppLockPassword(pw)) {
            b.tvLockError.visibility = View.GONE
            app.markUnlocked()
            finish()
        } else {
            b.tvLockError.text = "密码错误，请重试"
            b.tvLockError.visibility = View.VISIBLE
            b.etLockPassword.setText("")
        }
    }
}
