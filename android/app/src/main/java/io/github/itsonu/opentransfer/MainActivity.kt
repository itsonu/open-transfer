package io.github.itsonu.opentransfer

import android.Manifest
import android.annotation.SuppressLint
import android.app.AppOpsManager
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.provider.Settings
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.MimeTypeMap
import android.webkit.RenderProcessGoneDetail
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.chaquo.python.Python
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import java.util.concurrent.Callable
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * A full-screen WebView showing the UI served by this device's own Python server, plus the
 * few things a web page can't do: pick files from anywhere, scan QR codes, open received
 * files in other apps, notify while in the background (see [TransferService]), and take
 * photos and files shared from other apps' share sheets (see [SharedFiles]).
 */
class MainActivity : ComponentActivity() {

    private sealed class Screen {
        data object Loading : Screen()
        data object Stopped : Screen()
        data class Failed(val message: String) : Screen()
        data class Page(val port: Int) : Screen()
    }

    private lateinit var root: ViewGroup
    private lateinit var webView: WebView
    private lateinit var loading: View
    private lateinit var progress: ProgressBar
    private lateinit var status: TextView
    private lateinit var action: Button

    private val main = Handler(Looper.getMainLooper())

    /** What is on screen (written on the main thread, read by the monitor thread). */
    @Volatile
    private var shown: Screen = Screen.Loading

    @Volatile
    private var monitoring = false
    private var monitor: Thread? = null

    private var destroyed = false
    private var webViewDead = false
    private var clearHistoryOnLoad = false
    private var askedPermissions = false
    private var waitingForPermission = false

    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var allowMultiple = true

    private val requestPermissions =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            // Whatever the answer: without storage access (Android 10) files go to the
            // app's own folder, without notifications offers only show inside the app.
            waitingForPermission = false
            startService()
        }

    private var afterMediaLocation: (() -> Unit)? = null
    private val askMediaLocation =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) {
            afterMediaLocation?.also { afterMediaLocation = null }?.invoke()
            if (!destroyed && !webViewDead && shown is Screen.Page) {
                webView.evaluateJavascript("window.dispatchEvent(new Event('ot-media-location'))", null)
            }
        }

    private val pickFiles =
        registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
            val callback = fileCallback
            fileCallback = null
            val chosen = if (allowMultiple) uris else uris.take(1)
            callback?.onReceiveValue(if (chosen.isEmpty()) null else chosen.toTypedArray())
        }

    /** "Choose a video…" under Watch: played from where it is, so by descriptor, not copied. */
    private val pickVideo =
        registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            if (uri == null) return@registerForActivityResult
            thread(name = "ot-pick-video", isDaemon = true) {
                val picked = try {
                    val name = SharedFiles.nameOf(contentResolver, uri)
                    val fd = contentResolver.openFileDescriptor(uri, "r")!!.detachFd() // Python closes it
                    Python.getInstance().getModule("open_transfer.android").callAttr("watch_pick", fd, name).toString()
                } catch (e: Exception) {
                    Log.w(LOG_TAG, "Couldn't open the chosen video", e)
                    "{\"error\":\"unreadable\"}"
                }
                main.post { tellPage("ot-watch-picked", picked) }
            }
        }

    /** "Add" under My Shelf: opened from where they are, also after a restart, so the permission is kept. */
    private val pickShelf =
        registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
            if (uris.isEmpty()) return@registerForActivityResult // canceled
            thread(name = "ot-pick-shelf", isDaemon = true) {
                val picked = try {
                    val chosen = JSONArray()
                    for (uri in uris) {
                        try {
                            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        } catch (e: SecurityException) {
                            Log.w(LOG_TAG, "This file's permission can't be kept", e) // works until the app quits
                        }
                        val name = SharedFiles.nameOf(contentResolver, uri)
                        chosen.put(JSONObject().put("uri", uri.toString()).put("name", name))
                    }
                    Python.getInstance().getModule("open_transfer.android").callAttr("shelf_pick", chosen.toString()).toString()
                } catch (e: Exception) {
                    Log.w(LOG_TAG, "Couldn't put the chosen files on the Shelf", e)
                    "{\"error\":\"unreadable\"}"
                }
                main.post { tellPage("ot-shelf-picked", picked) }
            }
        }

    /**
     * "Folder": not through the page's file input, because WebView asks for a folder exactly as
     * it asks for several files, and takes none back ([Chrome.onShowFileChooser]).
     */
    private val pickFolder =
        registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { tree ->
            if (tree == null) return@registerForActivityResult // canceled
            thread(name = "ot-pick-folder", isDaemon = true) {
                val picked = try {
                    SharedFiles.folder(applicationContext, tree)
                } catch (e: Exception) {
                    Log.w(LOG_TAG, "Couldn't read the chosen folder", e)
                    "{\"error\":\"unreadable\"}"
                }
                main.post { tellPage("ot-folder-picked", picked) }
            }
        }

    /** A video filling the screen (its own full-screen button); Back leaves it. */
    private var fullScreen: View? = null
    private var leaveFullScreen: WebChromeClient.CustomViewCallback? = null
    private val backFromFullScreen = object : OnBackPressedCallback(false) {
        override fun handleOnBackPressed() {
            leaveFullScreen?.onCustomViewHidden()
        }
    }

    private val backInWebView = object : OnBackPressedCallback(false) {
        override fun handleOnBackPressed() {
            if (!webViewDead && webView.canGoBack()) {
                webView.goBack()
            } else {
                isEnabled = false
                onBackPressedDispatcher.onBackPressed()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContentView(R.layout.activity_main)
        root = findViewById(R.id.root)
        webView = findViewById(R.id.web)
        loading = findViewById(R.id.loading)
        progress = findViewById(R.id.progress)
        status = findViewById(R.id.status)
        action = findViewById(R.id.action)

        // Edge-to-edge: keep everything clear of the status/navigation bars, display
        // cutouts and the on-screen keyboard.
        ViewCompat.setOnApplyWindowInsetsListener(root) { view, insets ->
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or
                    WindowInsetsCompat.Type.displayCutout() or
                    WindowInsetsCompat.Type.ime(),
            )
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            WindowInsetsCompat.CONSUMED
        }

        askedPermissions = savedInstanceState?.getBoolean(KEY_ASKED_PERMISSIONS) ?: false
        setUpWebView()
        onBackPressedDispatcher.addCallback(this, backInWebView)
        onBackPressedDispatcher.addCallback(this, backFromFullScreen) // asked first
        render(Screen.Loading)
        // Not on a re-creation: that would add the same share again.
        if (savedInstanceState == null) receiveShare(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        receiveShare(intent)
    }

    override fun onStart() {
        super.onStart()
        TransferService.uiStarted()
        Notifications.clearOffers(this)
        if (!waitingForPermission) ensureStarted()
        startMonitor()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        // Android lets the app in front read the clipboard: send a new copy to your other
        // devices now (only when sync is on and set to send automatically).
        if (!hasFocus || TransferService.state != TransferService.State.RUNNING) return
        thread(name = "ot-clip-focus", isDaemon = true) {
            if (!ClipSync.wantsAutomatic()) return@thread
            // Read on the main thread, where the focus is.
            val read = FutureTask(Callable { ClipSync.readIfNew(this@MainActivity) })
            main.post(read)
            val text = read.get()
            if (text != null) ClipSync.send(text, manual = false)
        }
    }

    override fun onStop() {
        TransferService.uiStopped()
        stopMonitor()
        super.onStop()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(KEY_ASKED_PERMISSIONS, askedPermissions)
    }

    override fun onDestroy() {
        destroyed = true
        stopMonitor()
        fileCallback?.onReceiveValue(null)
        fileCallback = null
        destroyWebView()
        super.onDestroy()
        // The service (and Python) keep running: this device stays visible to others.
    }

    // ------------------------------------------------------------------ sharing

    /** Photos and files shared from another app: kept for the page, which stages them. */
    private fun receiveShare(intent: Intent?) {
        if (intent == null) return
        val action = intent.action ?: return
        // Reopened from Recents after Android closed us: that share was handled already.
        if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0) return
        if (action == ACTION_SHOW_SHARED) {
            sharedArrived() // already kept by ClipboardSendActivity
            return
        }
        if (action != Intent.ACTION_SEND && action != Intent.ACTION_SEND_MULTIPLE) return
        val app = applicationContext
        withMediaLocation {
            thread(name = "ot-share", isDaemon = true) {
                val kept = SharedFiles.receive(app, intent)
                main.post { if (kept == 0) toast(R.string.share_nothing) else sharedArrived() }
            }
        }
    }

    /**
     * Photos and videos keep where they were taken only with ACCESS_MEDIA_LOCATION
     * (Android blanks it in each copy otherwise). Asked once, the first time files are
     * sent, then [then] runs whatever the answer.
     */
    private fun withMediaLocation(then: () -> Unit) {
        if (getPreferences(MODE_PRIVATE).getBoolean(KEY_ASKED_MEDIA_LOCATION, false) || keepsMediaLocation()) {
            return then()
        }
        askForMediaLocation(then)
    }

    /**
     * Granted isn't enough: "Allow limited access" grants it with its app op ignored
     * (and only until the app restarts), and Android still blanks the location.
     */
    private fun keepsMediaLocation(): Boolean {
        val permission = Manifest.permission.ACCESS_MEDIA_LOCATION
        if (ContextCompat.checkSelfPermission(this, permission) != PackageManager.PERMISSION_GRANTED) return false
        val op = AppOpsManager.permissionToOp(permission) ?: return true
        return getSystemService(AppOpsManager::class.java)
            .unsafeCheckOpNoThrow(op, Process.myUid(), packageName) == AppOpsManager.MODE_ALLOWED
    }

    /** Android's prompt; its answer reaches the page as `ot-media-location`. */
    private fun askForMediaLocation(then: () -> Unit = {}) {
        getPreferences(MODE_PRIVATE).edit().putBoolean(KEY_ASKED_MEDIA_LOCATION, true).apply()
        // ponytail: [then] is lost if the activity is re-created while Android asks
        // (a rotation): pick or share again. Persist the pending share if that bites.
        afterMediaLocation = then
        askMediaLocation.launch(Manifest.permission.ACCESS_MEDIA_LOCATION)
    }

    /** Tell the page, if it's up; otherwise it asks for them as soon as it loads. */
    private fun sharedArrived() {
        if (destroyed || webViewDead || shown !is Screen.Page) return
        webView.evaluateJavascript("window.dispatchEvent(new Event('ot-native-share'))", null)
    }

    // ------------------------------------------------------------------ service

    private fun missingPermissions(): List<String> {
        val wanted = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            wanted += Manifest.permission.POST_NOTIFICATIONS
        }
        if (Build.VERSION.SDK_INT == Build.VERSION_CODES.Q) {
            wanted += Manifest.permission.WRITE_EXTERNAL_STORAGE
        }
        return wanted.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
    }

    private fun ensureStarted() {
        val missing = missingPermissions()
        if (missing.isNotEmpty() && !askedPermissions) {
            askedPermissions = true
            requestPermissions.launch(missing.toTypedArray())
            if (Build.VERSION.SDK_INT == Build.VERSION_CODES.Q) {
                // Android 10 needs the storage answer before Python creates its folder.
                waitingForPermission = true
                return
            }
        }
        startService()
    }

    private fun startService() {
        val state = TransferService.state
        if (state == TransferService.State.STARTING || state == TransferService.State.RUNNING) return
        try {
            TransferService.start(this)
        } catch (e: Exception) {
            Log.e(LOG_TAG, "Couldn't start the service", e)
            render(Screen.Failed(e.message ?: e.javaClass.simpleName))
        }
    }

    /**
     * Watches the service from a background thread and switches between the native
     * loading/error screens and the web UI. Once the port is known it waits for
     * `/api/health` so the WebView never shows a connection error during startup.
     */
    private fun startMonitor() {
        if (monitor?.isAlive == true) return
        monitoring = true
        monitor = thread(name = "ot-monitor", isDaemon = true) {
            while (monitoring) {
                val wanted = wantedScreen()
                if (wanted != shown) main.post { render(wanted) }
                try {
                    Thread.sleep(if (shown is Screen.Page) 1000L else 250L)
                } catch (e: InterruptedException) {
                    break
                }
            }
        }
    }

    private fun stopMonitor() {
        monitoring = false
        monitor?.interrupt()
        monitor = null
    }

    private fun wantedScreen(): Screen {
        val state = TransferService.state
        val port = TransferService.port
        return when {
            state == TransferService.State.RUNNING && port > 0 -> {
                val current = shown
                if (current is Screen.Page && current.port == port) {
                    current
                } else if (isHealthy(port)) {
                    Screen.Page(port)
                } else {
                    Screen.Loading
                }
            }
            state == TransferService.State.FAILED -> Screen.Failed(TransferService.error.orEmpty())
            state == TransferService.State.STOPPED && TransferService.stoppedByUser -> Screen.Stopped
            else -> Screen.Loading
        }
    }

    private fun isHealthy(port: Int): Boolean =
        try {
            val connection = URL("http://127.0.0.1:$port/api/health").openConnection() as HttpURLConnection
            connection.connectTimeout = 1000
            connection.readTimeout = 2000
            connection.useCaches = false
            try {
                connection.responseCode == 200
            } finally {
                connection.disconnect()
            }
        } catch (e: IOException) {
            false
        }

    private fun render(screen: Screen) {
        if (destroyed || webViewDead) return
        if (screen is Screen.Page) {
            val current = shown
            if (current !is Screen.Page || current.port != screen.port) {
                clearHistoryOnLoad = true
                webView.loadUrl("http://127.0.0.1:${screen.port}/")
            }
            shown = screen
            webView.visibility = View.VISIBLE
            loading.visibility = View.GONE
            return
        }
        if (shown is Screen.Page) {
            webView.stopLoading()
            webView.loadUrl("about:blank")
        }
        shown = screen
        webView.visibility = View.INVISIBLE
        loading.visibility = View.VISIBLE
        when (screen) {
            is Screen.Failed -> {
                val detail = screen.message
                val text = if (detail.isBlank()) {
                    getString(R.string.start_failed)
                } else {
                    getString(R.string.start_failed) + "\n\n" + detail
                }
                showMessage(text, getString(R.string.retry))
            }
            Screen.Stopped -> showMessage(getString(R.string.stopped), getString(R.string.start_again))
            else -> showMessage(getString(R.string.starting), null)
        }
    }

    private fun showMessage(text: String, button: String?) {
        status.text = text
        progress.visibility = if (button == null) View.VISIBLE else View.GONE
        if (button == null) {
            action.visibility = View.GONE
            action.setOnClickListener(null)
        } else {
            action.text = button
            action.visibility = View.VISIBLE
            action.setOnClickListener {
                render(Screen.Loading)
                try {
                    TransferService.start(this)
                } catch (e: Exception) {
                    Log.e(LOG_TAG, "Couldn't start the service", e)
                }
            }
        }
    }

    // ------------------------------------------------------------------ web view

    @SuppressLint("SetJavaScriptEnabled", "JavascriptInterface")
    private fun setUpWebView() {
        with(webView.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            setSupportMultipleWindows(false)
            javaScriptCanOpenWindowsAutomatically = false
        }
        webView.addJavascriptInterface(Bridge(), "OpenTransferAndroid")
        webView.webViewClient = Client()
        webView.webChromeClient = Chrome()
        webView.setDownloadListener { url, _, contentDisposition, mimeType, _ ->
            onDownload(url, contentDisposition, mimeType)
        }
    }

    private fun destroyWebView() {
        if (!::webView.isInitialized) return
        root.removeView(webView)
        webView.destroy()
    }

    private inner class Client : WebViewClient() {
        override fun shouldInterceptRequest(view: WebView?, request: WebResourceRequest?): WebResourceResponse? =
            SharedFiles.serve(applicationContext.contentResolver, request)

        override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
            if (request == null) return false
            val uri: Uri = request.url ?: return false
            val url = uri.toString()
            if (LocalPolicy.isLocalPage(url) || LocalPolicy.isInternalScheme(uri.scheme)) return false
            // Not this device's own UI: open in the browser (or the matching app), and
            // never inside this WebView, which has the native bridge.
            if (request.isForMainFrame) openExternally(uri)
            return true
        }

        override fun onPageFinished(view: WebView?, url: String?) {
            if (clearHistoryOnLoad && LocalPolicy.isLocalPage(url)) {
                clearHistoryOnLoad = false
                view?.clearHistory()
            }
            backInWebView.isEnabled = view?.canGoBack() == true
        }

        override fun doUpdateVisitedHistory(view: WebView?, url: String?, isReload: Boolean) {
            backInWebView.isEnabled = view?.canGoBack() == true
        }

        override fun onReceivedError(
            view: WebView?,
            request: WebResourceRequest?,
            error: WebResourceError?,
        ) {
            if (request == null || !request.isForMainFrame) return
            if (LocalPolicy.isLocalPage(request.url?.toString())) {
                Log.w(LOG_TAG, "Loading the UI failed: ${error?.description}")
                // Back to the loading screen; the monitor reloads once /api/health answers.
                render(Screen.Loading)
            }
        }

        override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
            Log.e(LOG_TAG, "The WebView renderer went away (crashed: ${detail?.didCrash()})")
            if (view === webView) {
                webViewDead = true
                recreate() // fresh WebView; the service and Python keep running
            }
            return true
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onShowCustomView(view: View, callback: CustomViewCallback) {
            if (fullScreen != null) return callback.onCustomViewHidden()
            fullScreen = view
            leaveFullScreen = callback
            view.keepScreenOn = true
            view.setBackgroundColor(Color.BLACK)
            (window.decorView as ViewGroup).addView(view) // over the page, bars and cutout included
            with(WindowCompat.getInsetsController(window, view)) {
                systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                hide(WindowInsetsCompat.Type.systemBars())
            }
            backFromFullScreen.isEnabled = true
        }

        override fun onHideCustomView() {
            val view = fullScreen ?: return
            fullScreen = null
            leaveFullScreen = null
            backFromFullScreen.isEnabled = false
            (window.decorView as ViewGroup).removeView(view)
            WindowCompat.getInsetsController(window, window.decorView).show(WindowInsetsCompat.Type.systemBars())
        }

        override fun onShowFileChooser(
            view: WebView?,
            filePathCallback: ValueCallback<Array<Uri>>?,
            fileChooserParams: WebChromeClient.FileChooserParams?,
        ): Boolean {
            if (filePathCallback == null) return false
            fileCallback?.onReceiveValue(null)
            fileCallback = filePathCallback
            allowMultiple = fileChooserParams?.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE
            withMediaLocation {
                try {
                    pickFiles.launch(mimeTypes(fileChooserParams?.acceptTypes))
                } catch (e: ActivityNotFoundException) {
                    fileCallback = null
                    filePathCallback.onReceiveValue(null)
                    toast(R.string.no_file_picker)
                }
            }
            return true
        }
    }

    // <input accept="image/png,.pdf"> → MIME types for the document picker ("*/*" if none).
    private fun mimeTypes(accept: Array<String>?): Array<String> {
        val types = accept.orEmpty()
            .flatMap { it.split(',') }
            .map { it.trim().lowercase(Locale.ROOT) }
            .filter { it.isNotEmpty() }
            .mapNotNull {
                if (it.startsWith(".")) {
                    MimeTypeMap.getSingleton().getMimeTypeFromExtension(it.substring(1))
                } else if ('/' in it) {
                    it
                } else {
                    null
                }
            }
            .distinct()
        return if (types.isEmpty()) arrayOf("*/*") else types.toTypedArray()
    }

    private fun onDownload(url: String?, contentDisposition: String?, mimeType: String?) {
        val own = LocalPolicy.ownFileName(url)
        if (own != null) {
            // The owner's files are already in Download/Open Transfer: just open it.
            openOwnFile(own)
            return
        }
        if (url == null || !URLUtil.isNetworkUrl(url)) {
            toast(R.string.download_failed)
            return
        }
        try {
            val name = URLUtil.guessFileName(url, contentDisposition, mimeType)
            val request = DownloadManager.Request(Uri.parse(url))
                .setTitle(name)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name)
            if (!mimeType.isNullOrBlank()) request.setMimeType(mimeType)
            CookieManager.getInstance().getCookie(url)?.let { request.addRequestHeader("Cookie", it) }
            getSystemService(DownloadManager::class.java).enqueue(request)
            toast(R.string.download_started)
        } catch (e: Exception) {
            Log.w(LOG_TAG, "Download failed for $url", e)
            toast(R.string.download_failed)
        }
    }

    private fun openExternally(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE))
        } catch (e: ActivityNotFoundException) {
            Log.w(LOG_TAG, "No app for $uri")
        }
    }

    // ------------------------------------------------------------------ bridge

    /** A received file as a content:// URI other apps can be granted, with its type. */
    private fun ownFile(name: String?): Pair<Uri, String>? {
        val safe = name?.takeIf { LocalPolicy.isSafeFileName(it) }
        if (safe == null) {
            Log.w(LOG_TAG, "Refusing to open '$name'")
            return null
        }
        val file = File(TransferService.storageDir ?: Places.publicStorageDir(), safe)
        if (!file.isFile) {
            toast(R.string.file_missing)
            return null
        }
        val uri = try {
            FileProvider.getUriForFile(this, "$packageName.files", file)
        } catch (e: IllegalArgumentException) {
            Log.w(LOG_TAG, "No FileProvider path for $file", e)
            toast(R.string.file_missing)
            return null
        }
        val mime = MimeTypeMap.getSingleton()
            .getMimeTypeFromExtension(file.extension.lowercase(Locale.ROOT))
            ?: "application/octet-stream"
        return uri to mime
    }

    private fun shareOwnFile(name: String?) {
        val (uri, mime) = ownFile(name) ?: return
        val send = Intent(Intent.ACTION_SEND)
            .setType(mime)
            .putExtra(Intent.EXTRA_STREAM, uri)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        send.clipData = ClipData.newRawUri(null, uri) // lets the chooser pass the grant on
        try {
            startActivity(Intent.createChooser(send, null))
        } catch (e: ActivityNotFoundException) {
            toast(R.string.no_app_for_file)
        }
    }

    private fun openOwnFile(name: String?) {
        val (uri, mime) = ownFile(name) ?: return
        val view = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, mime)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        try {
            startActivity(view)
        } catch (e: ActivityNotFoundException) {
            val any = Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "*/*")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            try {
                startActivity(Intent.createChooser(any, null))
            } catch (e2: ActivityNotFoundException) {
                toast(R.string.no_app_for_file)
            }
        }
    }

    private fun startQrScan() {
        val options = GmsBarcodeScannerOptions.Builder()
            .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
            .build()
        try {
            GmsBarcodeScanning.getClient(this, options)
                .startScan()
                .addOnSuccessListener { barcode -> deliverScan(barcode.rawValue) }
                .addOnCanceledListener { deliverScan(null) }
                .addOnFailureListener { e ->
                    Log.w(LOG_TAG, "QR scan failed", e)
                    deliverScan(null)
                }
        } catch (e: Exception) {
            Log.w(LOG_TAG, "QR scanner unavailable", e)
            deliverScan(null)
        }
    }

    private fun deliverScan(text: String?) =
        tellPage("ot-native-scan", if (text == null) "null" else JSONObject.quote(text))

    /** An event for the page; [detail] is JSON. */
    private fun tellPage(event: String, detail: String) {
        if (destroyed || webViewDead) return
        webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('$event',{detail:$detail}))", null)
    }

    /** The clipboard's image (a content URI and its type), if one was copied. Main thread. */
    private fun copiedImage(): Pair<Uri, String>? {
        val clip = getSystemService(ClipboardManager::class.java)?.primaryClip ?: return null
        val description = clip.description
        val mime = (0 until description.mimeTypeCount)
            .map { description.getMimeType(it) }
            .firstOrNull { it.startsWith("image/") } ?: return null
        val uri = (0 until clip.itemCount).firstNotNullOfOrNull { clip.getItemAt(it).uri } ?: return null
        return uri to mime
    }

    private fun toast(message: Int) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    /** `window.OpenTransferAndroid` — called by the web UI on a WebView binder thread. */
    inner class Bridge {
        /** Dark behind Android's bars while the page shows a photo or video on its dark screen. */
        @JavascriptInterface
        fun darkBars(on: Boolean) {
            main.post {
                root.setBackgroundColor(if (on) VIEWER_BACKGROUND else getColor(R.color.background))
                val night = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
                with(WindowCompat.getInsetsController(window, webView)) {
                    isAppearanceLightStatusBars = !on && night != Configuration.UI_MODE_NIGHT_YES
                    isAppearanceLightNavigationBars = isAppearanceLightStatusBars
                }
            }
        }

        @JavascriptInterface
        fun scanQr() {
            main.post { startQrScan() }
        }

        @JavascriptInterface
        fun openFile(name: String?) {
            main.post { openOwnFile(name) }
        }

        /** Answers with "ot-watch-picked" once a video is chosen. */
        @JavascriptInterface
        fun pickVideo() {
            main.post {
                try {
                    pickVideo.launch(arrayOf("video/*"))
                } catch (e: ActivityNotFoundException) {
                    toast(R.string.no_file_picker)
                }
            }
        }

        /** Answers with "ot-shelf-picked" once files are chosen. An app without this hides Add. */
        @JavascriptInterface
        fun pickShelf() {
            main.post {
                try {
                    pickShelf.launch(arrayOf("*/*"))
                } catch (e: ActivityNotFoundException) {
                    toast(R.string.no_file_picker)
                }
            }
        }

        /** Answers with "ot-folder-picked" once a folder is chosen. An app without this hides Folder. */
        @JavascriptInterface
        fun pickFolder() {
            main.post {
                withMediaLocation {
                    try {
                        pickFolder.launch(null)
                    } catch (e: ActivityNotFoundException) {
                        toast(R.string.no_file_picker)
                    }
                }
            }
        }

        /** The system Sharesheet for a received file (the WebView has no navigator.share). */
        @JavascriptInterface
        fun shareFile(name: String?) {
            main.post { shareOwnFile(name) }
        }

        /** The clipboard's text, or "": the WebView never lets the page read it (no prompt to ask with). */
        @JavascriptInterface
        fun readClipboard(): String {
            // Read on the main thread, where the focus is.
            val read = FutureTask(Callable { ClipSync.readIfNew(this@MainActivity, force = true) })
            main.post(read)
            return try {
                read.get(2, TimeUnit.SECONDS) ?: ""
            } catch (e: Exception) {
                ""
            }
        }

        /** A copied image, served like a share (JSON `{url, mime, size}`), or "": text is [readClipboard]'s. */
        @JavascriptInterface
        fun readClipboardImage(): String {
            val read = FutureTask(Callable { copiedImage() })
            main.post(read)
            val (uri, mime) = try {
                read.get(2, TimeUnit.SECONDS)
            } catch (e: Exception) {
                null
            } ?: return ""
            return SharedFiles.copiedImage(this@MainActivity, uri, mime)
        }

        /** Photos and files shared from other apps since the page last asked (JSON, or ""). */
        @JavascriptInterface
        fun takeShared(): String = SharedFiles.take()

        /** Whether photos and videos keep where they were taken (see [withMediaLocation]). */
        @JavascriptInterface
        fun mediaLocation(): Boolean = keepsMediaLocation()

        /** The page's switch: Android's prompt again, even after the first-time ask. */
        @JavascriptInterface
        fun askMediaLocation() {
            main.post { askForMediaLocation() }
        }

        /** Switching it off: an app can't drop its own permission, Android's settings can. */
        @JavascriptInterface
        fun openAppSettings() {
            main.post {
                startActivity(
                    Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)),
                )
            }
        }

        @JavascriptInterface
        fun platformInfo(): String =
            JSONObject()
                .put("form", Places.deviceForm(this@MainActivity))
                .put("model", Build.MODEL)
                .put("manufacturer", Build.MANUFACTURER)
                .put("sdk", Build.VERSION.SDK_INT)
                .toString()
    }

    companion object {
        /** From [ClipboardSendActivity]: files shared as text are waiting in [SharedFiles]. */
        const val ACTION_SHOW_SHARED = "io.github.itsonu.opentransfer.SHOW_SHARED"
        private const val LOG_TAG = "OpenTransfer"
        private const val VIEWER_BACKGROUND = 0xFF0B0B0D.toInt() // .preview in app.css
        private const val KEY_ASKED_PERMISSIONS = "asked_permissions"
        private const val KEY_ASKED_MEDIA_LOCATION = "asked_media_location"
    }
}
