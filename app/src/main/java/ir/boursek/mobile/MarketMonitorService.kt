package ir.boursek.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.util.concurrent.Executors

class MarketMonitorService : Service() {
    private val worker = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    private var wakeLock: PowerManager.WakeLock? = null

    private val monitorCheck = object : Runnable {
        override fun run() {
            worker.execute {
                val active = try {
                    JSONObject(BoursekPython.call(this@MarketMonitorService, "monitor_active_json")).optBoolean("active")
                } catch (_: Exception) { false }
                handler.post {
                    if (active) handler.postDelayed(this, CHECK_INTERVAL_MS) else stopSelf()
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        startAsForeground(buildNotification("در حال آماده‌سازی موتور بورسک…"))
        val power = getSystemService(POWER_SERVICE) as PowerManager
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Boursek:MarketMonitor").apply {
            setReferenceCounted(false)
            acquire(MAX_SESSION_MS)
        }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(KEY_ACTIVE, false)
            .putString(KEY_MESSAGE, "در حال راه‌اندازی موتور پایش")
            .apply()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            worker.execute {
                runCatching { BoursekPython.call(this, "stop_monitor") }
                handler.post { stopSelf(startId) }
            }
            return START_NOT_STICKY
        }

        worker.execute {
            try {
                val credentials = AndroidSecretVault.load(this)
                    ?: throw IllegalStateException("کلید BRS ثبت نشده است؛ ابتدا از تنظیمات وارد کنید.")
                BoursekPython.configure(this, credentials)
                val result = JSONObject(BoursekPython.call(this, "start_monitor"))
                if (!result.optBoolean("ok")) {
                    val message = result.optString("message", "پایش شروع نشد؛ وضعیت بازار را بررسی کنید.")
                    getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                        .putBoolean(KEY_ACTIVE, false).putString(KEY_MESSAGE, message).apply()
                    handler.post { stopSelf(startId) }
                    return@execute
                }
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putBoolean(KEY_ACTIVE, true)
                    .putString(KEY_MESSAGE, "پایش بازار هر ۵ دقیقه؛ توقف خودکار پس از پایان بازار")
                    .apply()
                handler.post {
                    updateNotification("دریافت اطلاعات BRS هر ۵ دقیقه؛ توقف خودکار پس از بسته‌شدن بازار")
                    handler.postDelayed(monitorCheck, CHECK_INTERVAL_MS)
                    handler.postDelayed({ stopSelf() }, MAX_SESSION_MS)
                }
            } catch (e: Exception) {
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putBoolean(KEY_ACTIVE, false)
                    .putString(KEY_MESSAGE, "راه‌اندازی پایش ناموفق بود: ${e.message?.take(160) ?: e.javaClass.simpleName}")
                    .apply()
                handler.post { stopSelf(startId) }
            }
        }
        return START_NOT_STICKY
    }

    private fun startAsForeground(notification: Notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(CHANNEL_ID, getString(R.string.monitor_channel), NotificationManager.IMPORTANCE_LOW)
            (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).createNotificationChannel(channel)
        }
    }

    private fun buildNotification(message: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this, 1, Intent(this, MainActivity::class.java), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val stopIntent = PendingIntent.getService(
            this, 2, Intent(this, MarketMonitorService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_boursek)
            .setContentTitle("پایش بورسک فعال است")
            .setContentText(message)
            .setStyle(NotificationCompat.BigTextStyle().bigText(message))
            .setContentIntent(openIntent)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .addAction(0, "توقف پایش", stopIntent)
            .build()
    }

    private fun updateNotification(message: String) {
        (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFICATION_ID, buildNotification(message))
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        // Android 15+ dataSync budget callback. Stop promptly; the Python loop is signalled in onDestroy.
        stopSelf(startId)
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        worker.execute { runCatching { BoursekPython.call(this, "stop_monitor") } }
        wakeLock?.let { if (it.isHeld) it.release() }
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putBoolean(KEY_ACTIVE, false)
            .apply()
        worker.shutdown()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val ACTION_START = "ir.boursek.mobile.action.START_MONITOR"
        const val ACTION_STOP = "ir.boursek.mobile.action.STOP_MONITOR"
        const val PREFS = "boursek_runtime"
        const val KEY_ACTIVE = "monitor_active"
        const val KEY_MESSAGE = "monitor_message"
        private const val CHANNEL_ID = "boursek_market_monitor"
        private const val NOTIFICATION_ID = 5101
        private const val CHECK_INTERVAL_MS = 30_000L
        // Iran market session is 09:00–12:15 Tehran. 4h15 is below Android 15's 6h/day dataSync cap.
        private const val MAX_SESSION_MS = 4L * 60L * 60L * 1000L + 15L * 60L * 1000L

        fun start(context: android.content.Context) {
            val intent = Intent(context, MarketMonitorService::class.java).setAction(ACTION_START)
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: android.content.Context) {
            val intent = Intent(context, MarketMonitorService::class.java).setAction(ACTION_STOP)
            context.startService(intent)
        }
    }
}
