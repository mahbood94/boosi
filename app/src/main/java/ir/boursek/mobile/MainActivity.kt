package ir.boursek.mobile

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AccountBalanceWallet
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.AutoGraph
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Save
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.ShowChart
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Divider
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.DecimalFormat

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { BoursekRoot() }
    }
}

private val BoursekColors = lightColorScheme(
    primary = Color(0xFF0F766E),
    onPrimary = Color.White,
    secondary = Color(0xFF0284C7),
    background = Color(0xFFF3F6FA),
    surface = Color.White,
    onSurface = Color(0xFF152331),
    onSurfaceVariant = Color(0xFF526273),
    error = Color(0xFFB91C1C)
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun BoursekRoot() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var configured by rememberSaveable { mutableStateOf(AndroidSecretVault.hasCredentials(context)) }
    var activeTab by rememberSaveable { mutableStateOf("home") }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var summaryText by remember { mutableStateOf("{}") }
    var symbolsText by remember { mutableStateOf("[]") }
    var detailText by remember { mutableStateOf("{}") }
    var opportunitiesText by remember { mutableStateOf("[]") }
    var portfolioText by remember { mutableStateOf("{}") }
    var searchText by rememberSaveable { mutableStateOf("") }
    var brsInput by rememberSaveable { mutableStateOf("") }
    var fundaiInput by rememberSaveable { mutableStateOf("") }
    var apiSymbolInput by rememberSaveable { mutableStateOf("فولاد") }
    var apiDateInput by rememberSaveable { mutableStateOf("") }
    var apiDateStartInput by rememberSaveable { mutableStateOf("") }
    var apiTitleInput by rememberSaveable { mutableStateOf("") }
    var apiCompanyInput by rememberSaveable { mutableStateOf("") }
    var apiDateEndInput by rememberSaveable { mutableStateOf("") }
    var apiPageInput by rememberSaveable { mutableStateOf("1") }
    var apiDateFieldInput by rememberSaveable { mutableStateOf("date_send") }
    var apiResultText by remember { mutableStateOf("{}") }
    var apiUsageText by remember { mutableStateOf("{}") }
    var editingKeys by rememberSaveable { mutableStateOf(false) }
    var serviceActive by remember { mutableStateOf(context.getSharedPreferences(MarketMonitorService.PREFS, Context.MODE_PRIVATE).getBoolean(MarketMonitorService.KEY_ACTIVE, false)) }
    var serviceMessage by remember { mutableStateOf(context.getSharedPreferences(MarketMonitorService.PREFS, Context.MODE_PRIVATE).getString(MarketMonitorService.KEY_MESSAGE, "") ?: "") }
    var pendingFileAction by remember { mutableStateOf("backup") }

    suspend fun callPython(function: String, vararg args: Any?): String = withContext(Dispatchers.IO) {
        BoursekPython.call(context, function, *args)
    }

    suspend fun configureFromVault() {
        val credentials = AndroidSecretVault.load(context) ?: throw IllegalStateException("کلید BRS در گوشی ثبت نشده است.")
        callPython("configure", context.filesDir.resolve("Boursek").absolutePath, credentials.brsKey, credentials.fundaiKey)
    }

    suspend fun refreshAll() {
        busy = true
        try {
            val result = withContext(Dispatchers.IO) {
                val summary = BoursekPython.call(context, "summary_json")
                val symbols = BoursekPython.call(context, "symbols_json", "", 150)
                val opportunities = BoursekPython.call(context, "opportunities_json", 40)
                val portfolio = BoursekPython.call(context, "portfolio_json", "")
                listOf(summary, symbols, opportunities, portfolio)
            }
            summaryText = result[0]
            symbolsText = result[1]
            opportunitiesText = result[2]
            portfolioText = result[3]
            // The live Python thread is the source of truth. SharedPreferences alone can
            // remain stale if Android kills the process without calling Service.onDestroy.
            serviceActive = runCatching {
                JSONObject(BoursekPython.call(context, "monitor_active_json")).optBoolean("active", false)
            }.getOrDefault(false)
            val runtimePrefs = context.getSharedPreferences(MarketMonitorService.PREFS, Context.MODE_PRIVATE)
            runtimePrefs.edit().putBoolean(MarketMonitorService.KEY_ACTIVE, serviceActive).apply()
            serviceMessage = runtimePrefs.getString(MarketMonitorService.KEY_MESSAGE, "") ?: ""
            if (message.isBlank()) message = "اطلاعات محلی بورسک به‌روز شد."
        } catch (e: Exception) {
            message = "خطا در خواندن اطلاعات بورسک: ${e.message?.take(180) ?: e.javaClass.simpleName}"
        } finally {
            busy = false
        }
    }

    suspend fun refreshApiUsage() {
        apiUsageText = callPython("brs_api_usage_json")
    }

    suspend fun fetchBRS(dataset: String) {
        busy = true
        message = "در حال دریافت ${dataset} از BRS…"
        try {
            val result = if (dataset == "all_symbols") {
                callPython("sync_brs_market_json")
            } else {
                callPython(
                    "brs_api_fetch_json", dataset, apiSymbolInput, apiDateInput,
                    apiDateStartInput, apiDateEndInput, apiPageInput.toIntOrNull()?.coerceIn(1, 100000) ?: 1,
                    apiTitleInput, apiCompanyInput, apiDateFieldInput, 300
                )
            }
            apiResultText = result
            val obj = JSONObject(result)
            if (obj.optBoolean("ok")) {
                val rows = obj.optInt("row_count", obj.optInt("stored_instruments", 0))
                val latency = obj.optDouble("latency_ms", -1.0)
                message = if (obj.optBoolean("no_data")) "درخواست موفق بود، اما داده‌ای برای این فیلتر وجود نداشت."
                    else "دریافت موفق: ${rows} ردیف${if (latency >= 0) "، ${latency.toInt()} میلی‌ثانیه" else ""}."
                refreshApiUsage()
                if (dataset == "all_symbols") refreshAll()
            } else {
                obj.optJSONObject("quota")?.let { rejectedQuota ->
                    val latestUsage = runCatching { JSONObject(apiUsageText).optInt("snapshot_count", 0) }.getOrDefault(0)
                    apiUsageText = JSONObject().put("quota", rejectedQuota).put("snapshot_count", latestUsage).toString()
                }
                val http = obj.optInt("http_status", 0).let { if (it > 0) " (HTTP $it)" else "" }
                message = "دریافت ناموفق$http: ${obj.optString("error", "خطای نامشخص")}" 
            }
        } catch (e: Exception) {
            message = "خطای اتصال BRS: ${e.message ?: e.javaClass.simpleName}"
        } finally {
            busy = false
        }
    }

    LaunchedEffect(configured) {
        if (configured) {
            try {
                configureFromVault()
                refreshAll()
                refreshApiUsage()
            } catch (e: Exception) {
                message = "بازیابی کلیدها ناموفق بود؛ کلید BRS را دوباره ثبت کنید. ${e.message ?: ""}"
                editingKeys = true
            }
        }
    }

    LaunchedEffect(configured) {
        if (configured) {
            while (true) {
                delay(8_000)
                serviceActive = context.getSharedPreferences(MarketMonitorService.PREFS, Context.MODE_PRIVATE)
                    .getBoolean(MarketMonitorService.KEY_ACTIVE, false)
                serviceMessage = context.getSharedPreferences(MarketMonitorService.PREFS, Context.MODE_PRIVATE)
                    .getString(MarketMonitorService.KEY_MESSAGE, "") ?: ""
            }
        }
    }

    val createDocument = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri: Uri? ->
        if (uri != null) {
            scope.launch {
                busy = true
                try {
                    val isBackup = pendingFileAction == "backup"
                    val temp = File(context.cacheDir, if (isBackup) "boursek_backup.sqlite3" else "boursek_report.zip")
                    withContext(Dispatchers.IO) {
                        if (isBackup) BoursekPython.call(context, "backup_database", temp.absolutePath)
                        else BoursekPython.call(context, "export_report", temp.absolutePath, 30)
                        context.contentResolver.openOutputStream(uri, "w")!!.use { output -> temp.inputStream().use { input -> input.copyTo(output) } }
                    }
                    temp.delete()
                    message = if (isBackup) "پشتیبان دیتابیس ساخته شد؛ کلیدهای API در فایل پشتیبان نیستند." else "گزارش عملکرد بورسک صادر شد؛ کلیدهای API در گزارش نیستند."
                } catch (e: Exception) {
                    message = "ساخت فایل ناموفق بود: ${e.message ?: e.javaClass.simpleName}"
                } finally { busy = false }
            }
        }
    }

    val openDocument = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) {
            scope.launch {
                busy = true
                try {
                    val temp = File(context.cacheDir, "boursek_restore.sqlite3")
                    withContext(Dispatchers.IO) {
                        context.contentResolver.openInputStream(uri)!!.use { input -> temp.outputStream().use { output -> input.copyTo(output) } }
                        BoursekPython.call(context, "restore_database", temp.absolutePath)
                    }
                    temp.delete()
                    message = "بازیابی دیتابیس با موفقیت انجام شد."
                    refreshAll()
                } catch (e: Exception) {
                    message = "بازیابی انجام نشد: ${e.message ?: e.javaClass.simpleName}"
                } finally { busy = false }
            }
        }
    }

    val startMonitorAfterPermission = {
        try {
            MarketMonitorService.start(context)
            message = "درخواست شروع پایش ارسال شد؛ وضعیت بازار و اعلان پایش را بررسی کنید."
        } catch (e: Exception) {
            message = "شروع سرویس پایش ناموفق بود: ${e.message ?: e.javaClass.simpleName}"
        }
    }
    val notificationPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) startMonitorAfterPermission() else message = "برای نمایش اعلان دائمی پایش، مجوز اعلان را فعال کنید."
    }

    MaterialTheme(colorScheme = BoursekColors) {
        CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Rtl) {
        Surface(modifier = Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            if (!configured || editingKeys) {
                SetupScreen(
                    initial = !configured,
                    brsValue = brsInput,
                    fundaiValue = fundaiInput,
                    onBrsChange = { brsInput = it },
                    onFundaiChange = { fundaiInput = it },
                    busy = busy,
                    message = message,
                    onSave = {
                        scope.launch {
                            busy = true
                            try {
                                AndroidSecretVault.save(context, brsInput, fundaiInput)
                                configureFromVault()
                                configured = true
                                editingKeys = false
                                brsInput = ""
                                fundaiInput = ""
                                message = "کلید BRS به‌شکل رمزگذاری‌شده روی گوشی ثبت شد و برای همه سرویس‌های حساب قابل استفاده است."
                                refreshAll()
                            } catch (e: Exception) {
                                message = "ثبت تنظیمات ناموفق بود: ${e.message ?: e.javaClass.simpleName}"
                            } finally { busy = false }
                        }
                    },
                    onCancel = { editingKeys = false; brsInput = ""; fundaiInput = "" }
                )
            } else {
                Scaffold(
                    topBar = {
                        TopAppBar(
                            title = {
                                Column {
                                    Text("بورسک", fontWeight = FontWeight.Bold)
                                    Text("نسخه مستقل اندروید ۰.۶.۱", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            },
                            navigationIcon = {
                                if (activeTab == "detail" || activeTab == "data") {
                                    IconButton(onClick = { activeTab = if (activeTab == "detail") "market" else "ideas" }) { Icon(Icons.Filled.ArrowBack, contentDescription = "بازگشت") }
                                }
                            },
                            actions = {
                                IconButtonCompat(onClick = { scope.launch { refreshAll() } }, enabled = !busy)
                            }
                        )
                    },
                    bottomBar = {
                        NavigationBar {
                            NavItem("home", "خانه", Icons.Filled.Home, activeTab) { activeTab = it }
                            NavItem("market", "بازار", Icons.Filled.ShowChart, activeTab) { activeTab = it }
                            NavItem("ideas", "فرصت‌ها", Icons.Filled.AutoGraph, activeTab) { activeTab = it }
                            NavItem("portfolio", "پرتفوی", Icons.Filled.AccountBalanceWallet, activeTab) { activeTab = it }
                            NavItem("settings", "تنظیمات", Icons.Filled.Settings, activeTab) { activeTab = it }
                        }
                    }
                ) { padding ->
                    when (activeTab) {
                        "home" -> HomeScreen(
                            Modifier.padding(padding), summaryText, serviceActive, serviceMessage, busy, message,
                            onRefresh = { scope.launch { refreshAll() } },
                            onSync = {
                                scope.launch {
                                    busy = true
                                    message = "دریافت اطلاعات و اجرای تحلیل آغاز شد…"
                                    try {
                                        val r = JSONObject(callPython("sync_and_analyze_json"))
                                        message = if (r.optBoolean("ok")) "دریافت و تحلیل بازار با موفقیت تمام شد." else "دریافت بازار کامل نشد."
                                        refreshAll()
                                    } catch (e: Exception) { message = "خطای دریافت/تحلیل: ${e.message ?: e.javaClass.simpleName}" }
                                    finally { busy = false }
                                }
                            },
                            onStart = {
                                if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                                    notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
                                } else startMonitorAfterPermission()
                            },
                            onStop = { MarketMonitorService.stop(context); message = "درخواست توقف پایش ارسال شد." }
                        )
                        "market" -> MarketScreen(Modifier.padding(padding), symbolsText, searchText, { searchText = it }, {
                            scope.launch {
                                busy = true
                                try { symbolsText = callPython("symbols_json", searchText, 250) }
                                catch (e: Exception) { message = "جست‌وجو ناموفق بود: ${e.message}" }
                                finally { busy = false }
                            }
                        }, busy, onSelect = { symbol ->
                            scope.launch {
                                busy = true
                                try {
                                    detailText = callPython("symbol_detail_json", symbol)
                                    activeTab = "detail"
                                } catch (e: Exception) { message = "جزئیات نماد دریافت نشد: ${e.message}" }
                                finally { busy = false }
                            }
                        })
                        "detail" -> SymbolDetailScreen(Modifier.padding(padding), detailText)
                        "ideas" -> OpportunitiesScreen(
                            Modifier.padding(padding), opportunitiesText,
                            onOpenData = { activeTab = "data" }
                        )
                        "data" -> BRSDataScreen(
                            Modifier.padding(padding), apiSymbolInput, { apiSymbolInput = it },
                            apiDateInput, { apiDateInput = it },
                            apiDateStartInput, { apiDateStartInput = it },
                            apiDateEndInput, { apiDateEndInput = it },
                            apiTitleInput, { apiTitleInput = it },
                            apiCompanyInput, { apiCompanyInput = it },
                            apiPageInput, { apiPageInput = it },
                            apiDateFieldInput, { apiDateFieldInput = it },
                            apiResultText, apiUsageText, busy, message,
                            onFetch = { id -> scope.launch { fetchBRS(id) } },
                            onRefreshUsage = { scope.launch { refreshApiUsage() } }
                        )
                        "portfolio" -> PortfolioScreen(Modifier.padding(padding), portfolioText)
                        else -> SettingsScreen(
                            Modifier.padding(padding), serviceActive, serviceMessage, busy, message,
                            onEditKeys = {
                                val c = runCatching { AndroidSecretVault.load(context) }.getOrNull()
                                brsInput = ""
                                fundaiInput = c?.fundaiKey.orEmpty()
                                editingKeys = true
                            },
                            onBackup = { pendingFileAction = "backup"; createDocument.launch("Boursek-Backup.sqlite3") },
                            onRestore = { openDocument.launch(arrayOf("application/octet-stream", "application/x-sqlite3", "*/*")) },
                            onReport = { pendingFileAction = "report"; createDocument.launch("Boursek-Performance-Report.zip") },
                            onRefresh = { scope.launch { refreshAll() } }
                        )
                    }
                }
            }
        }
        }
    }
}

@Composable
private fun NavItem(key: String, label: String, icon: androidx.compose.ui.graphics.vector.ImageVector, selected: String, onSelect: (String) -> Unit) {
    NavigationBarItem(
        selected = selected == key,
        onClick = { onSelect(key) },
        icon = { Icon(icon, contentDescription = label) },
        label = { Text(label, style = MaterialTheme.typography.labelSmall) }
    )
}

@Composable
private fun SetupScreen(
    initial: Boolean, brsValue: String, fundaiValue: String,
    onBrsChange: (String) -> Unit, onFundaiChange: (String) -> Unit,
    busy: Boolean, message: String, onSave: () -> Unit, onCancel: () -> Unit
) {
    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(22.dp),
        verticalArrangement = Arrangement.Center
    ) {
        Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(24.dp)) {
            Column(Modifier.fillMaxWidth().padding(22.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
                Text("بورسک", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                Text("نسخه مستقل اندروید", style = MaterialTheme.typography.titleMedium)
                Text(
                    if (initial) "برای راه‌اندازی، یک کلید حساب BRS وارد کنید؛ همین کلید برای سرویس‌های TSETMC، کدال و بورس کالا کافی است. نیازی به Termux، F-Droid یا VPS نیست."
                    else "برای تغییر کلید BRS، کلید جدید را وارد کنید. کلید Fundai اختیاری است.",
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                OutlinedTextField(
                    value = brsValue, onValueChange = onBrsChange,
                    modifier = Modifier.fillMaxWidth(), label = { Text("کلید API سرویس BRS") },
                    singleLine = true, visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password)
                )
                OutlinedTextField(
                    value = fundaiValue, onValueChange = onFundaiChange,
                    modifier = Modifier.fillMaxWidth(), label = { Text("کلید Fundai (اختیاری)") },
                    singleLine = true, visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password)
                )
                Text("کلید BRS برای همه سرویس‌های این حساب مشترک است. کلیدها با AES-GCM و Android Keystore محافظت می‌شوند و در دیتابیس یا فایل پشتیبان قرار نمی‌گیرند. APK را عمومی منتشر نکنید؛ این نسخه برای استفاده شخصی است.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (message.isNotBlank()) Text(message, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                Button(onClick = onSave, enabled = !busy && brsValue.trim().length >= 8, modifier = Modifier.fillMaxWidth()) {
                    if (busy) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp) else Icon(Icons.Filled.Save, null)
                    Spacer(Modifier.width(8.dp)); Text("ذخیره امن و راه‌اندازی")
                }
                if (!initial) TextButton(onClick = onCancel, modifier = Modifier.fillMaxWidth()) { Text("انصراف") }
            }
        }
    }
}

@Composable
private fun HomeScreen(
    modifier: Modifier, summaryText: String, serviceActive: Boolean, serviceMessage: String,
    busy: Boolean, message: String, onRefresh: () -> Unit, onSync: () -> Unit,
    onStart: () -> Unit, onStop: () -> Unit
) {
    val summary = remember(summaryText) { runCatching { JSONObject(summaryText) }.getOrElse { JSONObject() } }
    val counts = summary.optJSONObject("counts") ?: JSONObject()
    val breadth = summary.optJSONObject("breadth") ?: JSONObject()
    val monitor = summary.optJSONObject("monitor")?.optJSONObject("runtime") ?: JSONObject()
    LazyColumn(modifier = modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFFE5F5F2))) {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("موتور محلی بورسک", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleLarge)
                        Spacer(Modifier.weight(1f))
                        StatusPill(if (serviceActive || monitor.optBoolean("is_running")) "پایش فعال" else "پایش متوقف", serviceActive || monitor.optBoolean("is_running"))
                    }
                    Text("تمام پردازش‌ها و دیتابیس در حافظه خصوصی همین گوشی قرار دارند.", style = MaterialTheme.typography.bodySmall)
                    if (serviceMessage.isNotBlank()) Text(serviceMessage, style = MaterialTheme.typography.bodySmall)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = onStart, enabled = !busy && !serviceActive, modifier = Modifier.weight(1f)) {
                            Icon(Icons.Filled.PlayArrow, null); Spacer(Modifier.width(4.dp)); Text("شروع پایش")
                        }
                        OutlinedButton(onClick = onStop, enabled = serviceActive, modifier = Modifier.weight(1f)) {
                            Icon(Icons.Filled.Stop, null); Spacer(Modifier.width(4.dp)); Text("توقف")
                        }
                    }
                }
            }
        }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                MetricCard("نمادها", fmt(counts.opt("instruments")), Modifier.weight(1f))
                MetricCard("داده‌های قیمت", fmt(counts.opt("quote_snapshots")), Modifier.weight(1f))
                MetricCard("تاریخچه", fmt(counts.opt("daily_bars")), Modifier.weight(1f))
            }
        }
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("نبض بازار", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        MetricInline("مثبت", fmt(breadth.opt("advancers")), Color(0xFF15803D), Modifier.weight(1f))
                        MetricInline("منفی", fmt(breadth.opt("decliners")), Color(0xFFB91C1C), Modifier.weight(1f))
                        MetricInline("بدون تغییر", fmt(breadth.opt("unchanged")), Color(0xFF64748B), Modifier.weight(1f))
                    }
                    Text("آخرین دریافت: ${summary.optString("latest_quote_fetch", "ثبت نشده")}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("عملیات", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                    Button(onClick = onSync, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                        Icon(Icons.Filled.Refresh, null); Spacer(Modifier.width(8.dp)); Text("دریافت اطلاعات و تحلیل بازار")
                    }
                    OutlinedButton(onClick = onRefresh, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("به‌روزرسانی داشبورد") }
                    if (busy) Row(verticalAlignment = Alignment.CenterVertically) { CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp); Spacer(Modifier.width(8.dp)); Text("در حال پردازش…") }
                    if (message.isNotBlank()) Text(message, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFFFFF7E6))) {
                Row(Modifier.padding(14.dp), verticalAlignment = Alignment.Top) {
                    Icon(Icons.Filled.Info, null, tint = Color(0xFFB45309))
                    Spacer(Modifier.width(8.dp))
                    Text("نسخه Native سفارش کارگزاری ارسال نمی‌کند. پایش پس‌زمینه با اعلان دائمی اجرا می‌شود و در پایان بازار خودکار متوقف خواهد شد.", style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}

@Composable
private fun MarketScreen(modifier: Modifier, symbolsText: String, query: String, onQuery: (String) -> Unit, onSearch: () -> Unit, busy: Boolean, onSelect: (String) -> Unit) {
    val symbols = remember(symbolsText) { runCatching { JSONArray(symbolsText) }.getOrElse { JSONArray() } }
    Column(modifier = modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(query, onQuery, modifier = Modifier.weight(1f), singleLine = true, label = { Text("جست‌وجوی نماد") })
            Spacer(Modifier.width(8.dp))
            Button(onClick = onSearch, enabled = !busy) { Icon(Icons.Filled.Search, null) }
        }
        Text("نمادهای ذخیره‌شده در دیتابیس گوشی", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            items((0 until symbols.length()).map { symbols.optJSONObject(it) ?: JSONObject() }, key = { it.optString("instrument_id") + it.optString("symbol") }) { item ->
                Card(Modifier.fillMaxWidth().clickable { onSelect(item.optString("symbol")) }) {
                    Row(Modifier.fillMaxWidth().padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(item.optString("symbol", "—"), fontWeight = FontWeight.Bold)
                            Text(item.optString("name", ""), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Column(horizontalAlignment = Alignment.End) {
                            Text(fmt(item.opt("last_price")), fontWeight = FontWeight.SemiBold)
                            Text("حجم ${fmt(item.opt("volume"))}", style = MaterialTheme.typography.labelSmall)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SymbolDetailScreen(modifier: Modifier, detailText: String) {
    val root = remember(detailText) { runCatching { JSONObject(detailText) }.getOrElse { JSONObject() } }
    val instrument = root.optJSONObject("instrument") ?: JSONObject()
    val quote = root.optJSONObject("quote") ?: JSONObject()
    val marketMetrics = root.optJSONObject("market_metrics") ?: JSONObject()
    val history = root.optJSONArray("history") ?: JSONArray()
    val orderbook = root.optJSONArray("orderbook") ?: JSONArray()
    LazyColumn(modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    Text(instrument.optString("symbol", "نماد"), style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                    Text(instrument.optString("name", ""), color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text("آخرین قیمت: ${fmt(quote.opt("last_price"))}", style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                    Text("قیمت پایانی: ${fmt(quote.opt("close_price"))}   |   قیمت قبلی: ${fmt(quote.opt("previous_close"))}")
                    Text("حجم: ${fmt(quote.opt("volume"))}   |   ارزش معامله: ${fmt(quote.opt("traded_value"))}")
                    Text("زمان داده: ${quote.optString("source_time_text", quote.optString("fetched_at", "—"))}", style = MaterialTheme.typography.bodySmall)
                }
            }
        }
        if (marketMetrics.length() > 0) {
            item {
                Card {
                    Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text("اطلاعات ارزشی و بنیادی از BRS", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text("EPS: ${fmt(marketMetrics.opt("eps_native"))}")
                            Text("P/E: ${fmt(marketMetrics.opt("pe_ratio"))}")
                        }
                        Text("ارزش بازار: ${fmt(marketMetrics.opt("market_value_native"))} (واحد ارائه‌دهنده؛ تأییدنشده)")
                        Text("تعداد سهام: ${fmt(marketMetrics.opt("shares_outstanding"))} · حجم مبنا: ${fmt(marketMetrics.opt("base_volume"))}")
                        Text("تغییر آخرین قیمت: ${fmt(marketMetrics.opt("last_price_change"))} (${fmt(marketMetrics.opt("last_price_change_pct"))}٪)")
                        Text("تغییر قیمت پایانی: ${fmt(marketMetrics.opt("close_price_change"))} (${fmt(marketMetrics.opt("close_price_change_pct"))}٪)")
                        Text("دامنه قیمت مجاز: ${fmt(marketMetrics.opt("allowed_min_price"))} تا ${fmt(marketMetrics.opt("allowed_max_price"))}")
                        Text("واحد ارزش و قیمت تا زمان تطبیق مستقل تأیید نشده است.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
        val client = root.optJSONObject("client_type") ?: JSONObject()
        if (client.has("individual_buyer_power") && !client.isNull("individual_buyer_power")) {
            item { Text("قدرت خریدار حقیقی (حجم سرانه)", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            item { Text(fmt(client.opt("individual_buyer_power")), style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.primary) }
        }
        item { Text("عمق سفارش ثبت‌شده", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        if (orderbook.length() == 0) item { EmptyCard("اطلاعات عمق سفارش برای این snapshot در دسترس نیست.") }
        items((0 until orderbook.length()).take(10).map { orderbook.optJSONObject(it) ?: JSONObject() }) { level ->
            Card {
                Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(if (level.optString("side") == "buy") "خرید" else "فروش", fontWeight = FontWeight.SemiBold)
                    Text("سطح ${fmt(level.opt("level"))}")
                    Text("قیمت ${fmt(level.opt("price"))}")
                    Text("حجم ${fmt(level.opt("quantity"))}")
                }
            }
        }
        item { Text("تاریخچه قیمت ثبت‌شده", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        if (history.length() == 0) item { EmptyCard("تاریخچه‌ای برای این نماد ثبت نشده است.") }
        items((0 until history.length()).take(60).map { history.optJSONObject(it) ?: JSONObject() }) { bar ->
            Card {
                Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    Text(bar.optString("trade_date", "—"), style = MaterialTheme.typography.bodySmall)
                    Text("پایانی ${fmt(bar.opt("close_price"))}", fontWeight = FontWeight.SemiBold)
                    Text("حجم ${fmt(bar.opt("volume"))}", style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}

@Composable
private fun OpportunitiesScreen(modifier: Modifier, opportunitiesText: String, onOpenData: () -> Unit) {
    val rows = remember(opportunitiesText) { runCatching { JSONArray(opportunitiesText) }.getOrElse { JSONArray() } }
    LazyColumn(modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("مرکز داده و اتصال API بورس", fontWeight = FontWeight.Bold)
                    Text("اتصال مستقیم از گوشی به سرویس‌های TSETMC، کدال و بورس کالا؛ بدون نیاز به VPS.", style = MaterialTheme.typography.bodySmall)
                    Button(onClick = onOpenData, modifier = Modifier.fillMaxWidth()) { Text("ورود به مرکز داده‌ها") }
                }
            }
        }
        item { Text("آخرین تصمیم‌های ثبت‌شده موتور", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        if (rows.length() == 0) item { EmptyCard("هنوز فرصتی در دیتابیس ثبت نشده است. ابتدا دریافت و تحلیل بازار را اجرا کنید.") }
        items((0 until rows.length()).map { rows.optJSONObject(it) ?: JSONObject() }, key = { it.optString("decision_id") }) { row ->
            Card {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(row.optString("symbol", "—"), fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                        Spacer(Modifier.weight(1f))
                        Text("امتیاز ${fmt(row.opt("score"))}", color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
                    }
                    Text(decisionLabel(row.optString("decision_type")), style = MaterialTheme.typography.bodyMedium)
                    Text("وضعیت: ${row.optString("action_status", "ثبت‌شده")}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(row.optString("decision_at", ""), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}


@Composable
private fun BRSDataScreen(
    modifier: Modifier,
    symbol: String, onSymbol: (String) -> Unit,
    date: String, onDate: (String) -> Unit,
    dateStart: String, onDateStart: (String) -> Unit,
    dateEnd: String, onDateEnd: (String) -> Unit,
    titleFilter: String, onTitleFilter: (String) -> Unit,
    companyFilter: String, onCompanyFilter: (String) -> Unit,
    page: String, onPage: (String) -> Unit,
    dateField: String, onDateField: (String) -> Unit,
    resultText: String, usageText: String, busy: Boolean, message: String,
    onFetch: (String) -> Unit, onRefreshUsage: () -> Unit
) {
    val result = remember(resultText) { runCatching { JSONObject(resultText) }.getOrElse { JSONObject() } }
    val usage = remember(usageText) { runCatching { JSONObject(usageText) }.getOrElse { JSONObject() } }
    val rows = result.optJSONArray("rows") ?: JSONArray()
    val quota = usage.optJSONObject("quota") ?: result.optJSONObject("quota") ?: JSONObject()
    LazyColumn(modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFFE7F4F2))) {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("مرکز داده‌های بورسک", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleLarge)
                    Text("یک کلید حساب BRS برای سرویس‌های TSETMC، کدال و IME کافی است. کلید فقط در فضای امن گوشی نگهداری می‌شود.", style = MaterialTheme.typography.bodySmall)
                    Text("درخواست‌ها به‌صورت سریالی با فاصله محافظه‌کارانه ارسال می‌شوند؛ از اجرای مکرر دکمه‌ها خودداری کنید.", style = MaterialTheme.typography.bodySmall)
                }
            }
        }
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("پارامترهای درخواست", fontWeight = FontWeight.Bold)
                    OutlinedTextField(value = symbol, onValueChange = onSymbol, label = { Text("نماد (مثلاً فولاد یا شتران)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(value = date, onValueChange = onDate, label = { Text("تاریخ اختیاری YYYY-MM-DD") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(value = dateStart, onValueChange = onDateStart, label = { Text("از تاریخ") }, singleLine = true, modifier = Modifier.weight(1f))
                        OutlinedTextField(value = dateEnd, onValueChange = onDateEnd, label = { Text("تا تاریخ") }, singleLine = true, modifier = Modifier.weight(1f))
                    }
                    OutlinedTextField(value = titleFilter, onValueChange = onTitleFilter, label = { Text("عبارت عنوان اطلاعیه کدال (اختیاری)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(value = companyFilter, onValueChange = onCompanyFilter, label = { Text("نام شرکت کدال (اختیاری؛ فیلتر l30)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(value = page, onValueChange = { onPage(it.filter { ch -> ch.isDigit() }.take(6)) }, label = { Text("صفحه نتایج کدال (پیش‌فرض ۱)") }, singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.fillMaxWidth())
                    Text("مبنای فیلتر تاریخ کدال", fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodySmall)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf("date_send" to "ارسال", "date_publish" to "انتشار", "date_title" to "عنوان").forEach { (value, label) ->
                            OutlinedButton(onClick = { onDateField(value) }, enabled = !busy, modifier = Modifier.weight(1f)) {
                                Text(if (dateField == value) "✓ $label" else label)
                            }
                        }
                    }
                    Text("تاریخ‌ها شمسی و با قالب ۱۴۰۵-۰۹-۲۰ وارد شوند. برای کدال و معاملات فیزیکی، تاریخ شروع یا پایان را می‌توان جداگانه وارد کرد.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        item { Text("بازار و نمادها", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        item { ApiActionCard("همه نمادها و ذخیره در دیتابیس", "all_symbols", busy, onFetch) }
        item { ApiActionCard("شاخص بورس", "index", busy, onFetch) }
        item { ApiActionCard("شاخص فرابورس", "index_otc", busy, onFetch) }
        item { ApiActionCard("شاخص‌های منتخب", "index_selected", busy, onFetch) }
        item { ApiActionCard("اطلاعات جامع نماد", "symbol", busy, onFetch) }
        item { ApiActionCard("NAV صندوق ETF", "nav", busy, onFetch) }
        item { Text("تاریخچه، نمودار و معاملات", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        item { ApiActionCard("تاریخچه قیمت", "history_price", busy, onFetch) }
        item { ApiActionCard("تاریخچه حقیقی و حقوقی", "history_flow", busy, onFetch) }
        item { ApiActionCard("کندل روز جاری", "candles_intraday", busy, onFetch) }
        item { ApiActionCard("کندل روزانه تعدیل‌نشده", "candles_raw", busy, onFetch) }
        item { ApiActionCard("کندل روزانه تعدیل‌شده", "candles_adjusted", busy, onFetch) }
        item { ApiActionCard("ریزمعاملات نماد", "transaction", busy, onFetch) }
        item { ApiActionCard("سهامداران عمده", "shareholder", busy, onFetch) }
        item { ApiActionCard("آپشن بورس", "tsetmc_option", busy, onFetch) }
        item { Text("کدال و بورس کالا", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        item {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFFFFF7E6))) {
                Text("کدال را دستی و هدفمند فراخوانی کنید؛ سهمیه روزانه این سرویس در برخی طرح‌ها محدود است و این نسخه هیچ دریافت خودکاری برای کدال انجام نمی‌دهد.", Modifier.padding(12.dp), style = MaterialTheme.typography.bodySmall)
            }
        }
        item { ApiActionCard("اطلاعیه‌های کدال", "codal", busy, onFetch) }
        item { ApiActionCard("قراردادهای آتی بورس کالا", "ime_futures", busy, onFetch) }
        item { ApiActionCard("آپشن بورس کالا", "ime_option", busy, onFetch) }
        item { ApiActionCard("گواهی سپرده کالایی", "ime_certificate", busy, onFetch) }
        item { ApiActionCard("صندوق‌های کالایی", "ime_fund", busy, onFetch) }
        item { ApiActionCard("معاملات فیزیکی بورس کالا", "ime_physical", busy, onFetch) }
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("سهمیه اعلام‌شده از سوی API", fontWeight = FontWeight.Bold)
                    Text("درخواست امروز: ${quota.optString("usage_today", "نامشخص")} از ${quota.optString("usage_today_limit", "نامشخص")}")
                    Text("درخواست ۵ دقیقه اخیر: ${quota.optString("usage_5min", "نامشخص")} از ${quota.optString("usage_5min_limit", "نامشخص")}")
                    Text("request_block (مقدار خام برگشتی API): ${quota.optString("request_block", "نامشخص")}")
                    Text("معنای دقیق این فیلد در مستند رسمی مشخص نشده است؛ آن را سهمیه باقی‌مانده یا تعداد خطاها فرض نکنید.", style = MaterialTheme.typography.bodySmall)
                    Text("زمان آخرین سهمیه دریافتی: ${usage.optString("quota_at", "ثبت نشده")}", style = MaterialTheme.typography.bodySmall)
                    Text("تعداد snapshotهای ذخیره‌شده: ${usage.optInt("snapshot_count", 0)}", style = MaterialTheme.typography.bodySmall)
                    OutlinedButton(onClick = onRefreshUsage, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("بازخوانی آخرین سهمیه ثبت‌شده") }
                }
            }
        }
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("آخرین پاسخ API", fontWeight = FontWeight.Bold)
                    if (result.optBoolean("ok")) {
                        Text("${result.optString("title", result.optString("dataset"))} · ${result.optInt("row_count")} ردیف · ${result.optDouble("latency_ms").toInt()} ms")
                        Text("HTTP ${result.optInt("http_status")} · ${result.optString("response_status")}", style = MaterialTheme.typography.bodySmall)
                        if (rows.length() > 0) {
                            Text("نمونه داده‌ها:", fontWeight = FontWeight.SemiBold)
                            Text((0 until minOf(3, rows.length())).joinToString("\n") { i -> rows.optJSONObject(i)?.toString() ?: "" }, style = MaterialTheme.typography.bodySmall)
                        } else if (result.optBoolean("normalized")) {
                            Text("دریافت و نرمال‌سازی موفق: ${result.optInt("row_count")} ردیف بازار؛ ${result.optInt("stored_instruments")} نماد/ابزار در دیتابیس به‌روزرسانی شد.", style = MaterialTheme.typography.bodySmall)
                        } else Text("برای این درخواست داده‌ای بازنگشته است.", style = MaterialTheme.typography.bodySmall)
                    } else Text("هنوز پاسخی دریافت نشده یا آخرین درخواست ناموفق بوده است.", style = MaterialTheme.typography.bodySmall)
                    if (message.isNotBlank()) Text(message, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}

@Composable
private fun ApiActionCard(label: String, dataset: String, busy: Boolean, onFetch: (String) -> Unit) {
    Card {
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(label, modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
            OutlinedButton(onClick = { onFetch(dataset) }, enabled = !busy) { Text("دریافت") }
        }
    }
}

@Composable
private fun PortfolioScreen(modifier: Modifier, portfolioText: String) {
    val root = remember(portfolioText) { runCatching { JSONObject(portfolioText) }.getOrElse { JSONObject() } }
    val summary = root.optJSONObject("summary") ?: JSONObject()
    val positions = root.optJSONArray("positions") ?: JSONArray()
    LazyColumn(modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Card {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("دفتر معاملات", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        MetricCard("موقعیت باز", fmt(summary.opt("open_positions")), Modifier.weight(1f))
                        MetricCard("معاملات بسته", fmt(summary.opt("closed_matches")), Modifier.weight(1f))
                        MetricCard("سود/زیان محقق", fmt(summary.opt("realized_pnl")), Modifier.weight(1f))
                    }
                    Text("ارزش‌گذاری لحظه‌ای تا زمان تأیید واحد قیمت BRS غیرفعال است.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        item { Text("موقعیت‌های باز", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium) }
        if (positions.length() == 0) item { EmptyCard("موقعیتی در دفتر معاملات ثبت نشده است.") }
        items((0 until positions.length()).map { positions.optJSONObject(it) ?: JSONObject() }, key = { it.optString("instrument_id") + it.optString("mode") }) { pos ->
            Card {
                Row(Modifier.fillMaxWidth().padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(pos.optString("symbol", "—"), fontWeight = FontWeight.Bold)
                        Text(if (pos.optString("mode") == "real") "واقعی" else "آزمایشی", style = MaterialTheme.typography.bodySmall)
                    }
                    Column(horizontalAlignment = Alignment.End) {
                        Text("تعداد ${fmt(pos.opt("quantity"))}")
                        Text("بهای میانگین ${fmt(pos.opt("average_cost"))}", style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }
    }
}

@Composable
private fun SettingsScreen(
    modifier: Modifier, serviceActive: Boolean, serviceMessage: String, busy: Boolean, message: String,
    onEditKeys: () -> Unit, onBackup: () -> Unit, onRestore: () -> Unit, onReport: () -> Unit, onRefresh: () -> Unit
) {
    Column(modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Card {
            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("وضعیت اپلیکیشن", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                Text("Boursek Android Native 0.6.4")
                Text("موتور Python داخل APK؛ پایگاه داده SQLite در حافظه خصوصی اپلیکیشن")
                StatusPill(if (serviceActive) "پایش فعال" else "پایش متوقف", serviceActive)
                if (serviceMessage.isNotBlank()) Text(serviceMessage, style = MaterialTheme.typography.bodySmall)
            }
        }
        Card {
            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("امنیت و کلیدها", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                Text("یک کلید حساب BRS برای تمام endpointهای BRS/TSETMC/Codal/IME استفاده می‌شود. کلید BRS و Fundai با Android Keystore رمزگذاری شده‌اند و وارد فایل پشتیبان نمی‌شوند.", style = MaterialTheme.typography.bodySmall)
                OutlinedButton(onClick = onEditKeys, modifier = Modifier.fillMaxWidth()) { Text("تغییر کلید API") }
            }
        }
        Card {
            Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("پشتیبان‌گیری و گزارش", fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleMedium)
                Button(onClick = onBackup, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("ساخت پشتیبان دیتابیس") }
                OutlinedButton(onClick = onRestore, enabled = !busy && !serviceActive, modifier = Modifier.fillMaxWidth()) { Text("بازیابی پشتیبان دیتابیس") }
                OutlinedButton(onClick = onReport, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("خروجی گزارش عملکرد ZIP") }
                Text("پشتیبان شامل دیتابیس است، اما کلیدها و اطلاعات رمزنگاری‌شده را شامل نمی‌شود. پس از نصب مجدد باید کلید BRS را دوباره وارد کنید.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        OutlinedButton(onClick = onRefresh, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("بررسی مجدد وضعیت") }
        if (message.isNotBlank()) Text(message, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text("نسخه فعلی سفارش کارگزاری ارسال نمی‌کند و برای پایش بازار باید کاربر سرویس را در هر جلسه معاملاتی شروع کند.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
    }
}

@Composable
private fun MetricCard(label: String, value: String, modifier: Modifier = Modifier) {
    Card(modifier = modifier, colors = CardDefaults.cardColors(containerColor = Color.White)) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(value, fontWeight = FontWeight.Bold, style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.primary)
            Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun MetricInline(label: String, value: String, color: Color, modifier: Modifier = Modifier) {
    Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        Text(value, fontWeight = FontWeight.Bold, color = color, style = MaterialTheme.typography.titleLarge)
        Text(label, style = MaterialTheme.typography.labelSmall)
    }
}

@Composable
private fun StatusPill(label: String, active: Boolean) {
    Surface(color = if (active) Color(0xFFD8F3E8) else Color(0xFFE8EDF2), shape = RoundedCornerShape(50)) {
        Text(label, modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp), color = if (active) Color(0xFF166534) else Color(0xFF475569), style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
private fun EmptyCard(text: String) {
    Card(colors = CardDefaults.cardColors(containerColor = Color.White)) { Text(text, Modifier.padding(16.dp), color = MaterialTheme.colorScheme.onSurfaceVariant) }
}

@Composable
private fun IconButtonCompat(onClick: () -> Unit, enabled: Boolean) {
    TextButton(onClick = onClick, enabled = enabled) { Icon(Icons.Filled.Refresh, contentDescription = "به‌روزرسانی") }
}

private fun fmt(value: Any?): String {
    if (value == null || value == JSONObject.NULL) return "—"
    return try {
        val number = when (value) {
            is Number -> value.toDouble()
            else -> value.toString().toDouble()
        }
        DecimalFormat("#,##0.##").format(number)
    } catch (_: Exception) { value.toString() }
}

private fun decisionLabel(value: String): String = when (value) {
    "BUY_CANDIDATE" -> "نامزد بررسی خرید"
    "WATCH" -> "زیر نظر"
    "HOLD" -> "نگهداری"
    "EXIT_CANDIDATE" -> "نامزد بررسی خروج"
    "PARTIAL_TAKE_PROFIT" -> "نامزد شناسایی بخشی از سود"
    "ROTATION_REVIEW" -> "بررسی گردش سرمایه"
    else -> value
}
