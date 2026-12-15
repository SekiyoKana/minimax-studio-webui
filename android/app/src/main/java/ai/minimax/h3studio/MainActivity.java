package ai.minimax.h3studio;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.util.TypedValue;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebChromeClient.FileChooserParams;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

import ai.minimax.h3studio.StudioDiscovery.DiscoveredStudio;
import ai.minimax.h3studio.StudioDiscovery.PairedStudio;
import ai.minimax.h3studio.StudioDiscovery.PairingResult;

public final class MainActivity extends Activity {
    private static final String PREFS = "studio_connection";
    private static final String PREF_SERVER = "server_url";
    private static final String PREF_LAST_DEVICE_ID = "last_studio_device_id";
    private static final String PREF_CLIENT_DEVICE_ID = "client_device_id";
    private static final String PREF_PAIRED_STUDIOS = "paired_studios_json";
    private static final String PEER_COOKIE_NAME = "h3_peer_token";
    private static final int STORAGE_PERMISSION_REQUEST = 41;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService networkWorker = Executors.newSingleThreadExecutor();
    private final AtomicBoolean scanInProgress = new AtomicBoolean(false);

    private WebView webView;
    private ScrollView connectionPanel;
    private TextView discoveryStatusText;
    private Button scanButton;
    private LinearLayout discoveredStudiosContainer;
    private EditText serverAddress;
    private EditText pairingCodeInput;
    private TextView connectionMessage;
    private Button connectButton;

    private ValueCallback<Uri[]> pendingFileCallback;
    private String serverUrl = "";
    private String activeAccessToken = "";
    private String pendingDownloadUrl;
    private boolean userRequestedSettings = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        setContentView(R.layout.activity_main);

        webView = findViewById(R.id.studioWebView);
        connectionPanel = findViewById(R.id.connectionPanel);
        discoveryStatusText = findViewById(R.id.discoveryStatusText);
        scanButton = findViewById(R.id.scanButton);
        discoveredStudiosContainer = findViewById(R.id.discoveredStudiosContainer);
        serverAddress = findViewById(R.id.serverAddress);
        pairingCodeInput = findViewById(R.id.pairingCodeInput);
        connectionMessage = findViewById(R.id.connectionMessage);
        connectButton = findViewById(R.id.connectButton);

        scanButton.setOnClickListener(view -> startDiscovery(!userRequestedSettings));
        connectButton.setOnClickListener(view -> connectFromForm());
        setupWebView();

        serverUrl = getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_SERVER, "");
        showConnectionPanel("");
        startDiscovery(true);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView.getVisibility() != View.VISIBLE && !userRequestedSettings) {
            startDiscovery(true);
        }
    }

    private static String tr(String zh, String en) {
        String lang = Locale.getDefault().getLanguage();
        return (lang != null && lang.toLowerCase(Locale.ROOT).startsWith("zh")) ? zh : en;
    }

    private String ensureClientDeviceId() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String existing = prefs.getString(PREF_CLIENT_DEVICE_ID, "");
        if (existing != null && existing.length() >= 12) return existing;
        String generated = "android-" + UUID.randomUUID().toString().replace("-", "");
        prefs.edit().putString(PREF_CLIENT_DEVICE_ID, generated).apply();
        return generated;
    }

    private String clientDeviceName() {
        String manufacturer = Build.MANUFACTURER != null ? Build.MANUFACTURER.trim() : "";
        String model = Build.MODEL != null ? Build.MODEL.trim() : "Android";
        String combined = model.toLowerCase().startsWith(manufacturer.toLowerCase())
                ? model
                : (manufacturer + " " + model).trim();
        return combined.isEmpty() ? "Android App" : (combined.length() > 60 ? combined.substring(0, 60) : combined);
    }

    private Map<String, PairedStudio> loadPairedStudios() {
        Map<String, PairedStudio> map = new LinkedHashMap<>();
        String raw = getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_PAIRED_STUDIOS, "[]");
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject item = arr.optJSONObject(i);
                if (item == null) continue;
                PairedStudio studio = PairedStudio.fromJson(item);
                if (studio != null) map.put(studio.deviceId, studio);
            }
        } catch (Exception ignored) {
        }
        return map;
    }

    private void savePairedStudio(PairedStudio updated) {
        Map<String, PairedStudio> map = loadPairedStudios();
        PairedStudio previous = map.get(updated.deviceId);
        Set<String> mergedUrls = new LinkedHashSet<>(updated.addresses);
        if (previous != null) mergedUrls.addAll(previous.addresses);
        map.put(updated.deviceId, new PairedStudio(
                updated.deviceId,
                updated.machineName,
                updated.accessToken,
                new ArrayList<>(mergedUrls)
        ));
        JSONArray arr = new JSONArray();
        for (PairedStudio item : map.values()) {
            try {
                arr.put(item.toJson());
            } catch (Exception ignored) {
            }
        }
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(PREF_PAIRED_STUDIOS, arr.toString())
                .putString(PREF_LAST_DEVICE_ID, updated.deviceId)
                .apply();
    }

    private void startDiscovery(final boolean autoConnectIfPaired) {
        if (!scanInProgress.compareAndSet(false, true)) return;
        scanButton.setEnabled(false);
        scanButton.setText(R.string.scan_button_scanning);
        discoveryStatusText.setText(R.string.discovery_scanning);

        final Map<String, PairedStudio> pairedMap = loadPairedStudios();
        final String lastUrl = getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_SERVER, "");
        final String lastDeviceId = getSharedPreferences(PREFS, MODE_PRIVATE).getString(PREF_LAST_DEVICE_ID, "");

        networkWorker.execute(() -> {
            final List<DiscoveredStudio> discovered = StudioDiscovery.scanNetwork(
                    getApplicationContext(),
                    pairedMap,
                    lastUrl
            );
            DiscoveredStudio autoCandidate = null;
            if (autoConnectIfPaired) {
                for (DiscoveredStudio item : discovered) {
                    if (item.sharingEnabled && item.paired && !item.accessToken.isEmpty()) {
                        if (item.deviceId.equals(lastDeviceId)) {
                            autoCandidate = item;
                            break;
                        }
                        if (autoCandidate == null) autoCandidate = item;
                    }
                }
            }
            final DiscoveredStudio targetAuto = autoCandidate;
            mainHandler.post(() -> {
                scanInProgress.set(false);
                scanButton.setEnabled(true);
                scanButton.setText(R.string.scan_button_rescan);
                renderDiscoveredStudios(discovered);
                if (targetAuto != null) {
                    savePairedStudio(new PairedStudio(
                            targetAuto.deviceId,
                            targetAuto.machineName,
                            targetAuto.accessToken,
                            targetAuto.allAddresses
                    ));
                    Toast.makeText(
                            MainActivity.this,
                            tr("已自动连接：", "Auto-connected: ") + targetAuto.machineName + (targetAuto.viaTailscale ? " (Tailscale)" : tr(" (局域网)", " (LAN)")),
                            Toast.LENGTH_SHORT
                    ).show();
                    connectToPairedStudio(targetAuto.baseUrl, targetAuto.accessToken);
                }
            });
        });
    }

    private void renderDiscoveredStudios(List<DiscoveredStudio> studios) {
        discoveredStudiosContainer.removeAllViews();
        if (studios == null || studios.isEmpty()) {
            discoveryStatusText.setText(tr(
                    "未自动发现客户端，可确认多端互联已开启或手动输入地址",
                    "No clients discovered automatically; ensure Device Sharing is enabled or enter a URL manually"
            ));
            return;
        }
        int enabledCount = 0;
        for (DiscoveredStudio s : studios) {
            if (s.sharingEnabled) enabledCount++;
        }
        discoveryStatusText.setText(tr(
                "发现 " + studios.size() + " 台客户端（" + enabledCount + " 台已开启多端互联）",
                "Found " + studios.size() + " client(s) (" + enabledCount + " sharing enabled)"
        ));

        int padH = dp(14);
        int padV = dp(11);
        for (final DiscoveredStudio studio : studios) {
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setBackgroundResource(R.drawable.server_input);
            card.setPadding(padH, padV, padH, padV);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
            );
            lp.topMargin = dp(8);
            card.setLayoutParams(lp);

            TextView title = new TextView(this);
            String netTag = studio.viaTailscale ? "Tailscale" : tr("局域网", "LAN");
            String stateTag = !studio.sharingEnabled
                    ? tr("未开启多端互联", "Device Sharing off")
                    : (studio.paired ? tr("已配对 · 点击直接连接", "Paired · Tap to connect") : tr("已开启互联 · 需输入配对码", "Sharing on · Pairing code required"));
            title.setText(studio.machineName + " · " + netTag);
            title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
            title.setTypeface(Typeface.DEFAULT_BOLD);
            title.setTextColor(getColor(R.color.ink));

            TextView sub = new TextView(this);
            sub.setText(studio.baseUrl + "  (" + stateTag + ")");
            sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
            sub.setTextColor(getColor(studio.sharingEnabled ? R.color.accent : R.color.muted));

            card.addView(title);
            card.addView(sub);

            card.setOnClickListener(v -> {
                serverAddress.setText(studio.baseUrl);
                if (!studio.sharingEnabled) {
                    connectionMessage.setText(tr(
                            "「" + studio.machineName + "」尚未开启多端互联，请先在该客户端右上角「多端互联」中开启。",
                            "\"" + studio.machineName + "\" has not enabled Device Sharing yet; enable it in the top toolbar first."
                    ));
                    return;
                }
                if (studio.paired && !studio.accessToken.isEmpty()) {
                    savePairedStudio(new PairedStudio(
                            studio.deviceId,
                            studio.machineName,
                            studio.accessToken,
                            studio.allAddresses
                    ));
                    connectToPairedStudio(studio.baseUrl, studio.accessToken);
                } else {
                    connectionMessage.setText(tr(
                            "已选择「" + studio.machineName + "」，请输入客户端显示的 6 位配对码完成连接。",
                            "Selected \"" + studio.machineName + "\"; enter its 6-digit pairing code to connect."
                    ));
                    pairingCodeInput.requestFocus();
                }
            });
            discoveredStudiosContainer.addView(card);
        }
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP,
                value,
                getResources().getDisplayMetrics()
        ));
    }

    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setSupportMultipleWindows(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptCookie(true);
        webView.addJavascriptInterface(new AndroidBridge(), "AndroidApp");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                if (isInternalUrl(target) || "blob".equalsIgnoreCase(target.getScheme())) return false;
                if ("http".equalsIgnoreCase(target.getScheme()) || "https".equalsIgnoreCase(target.getScheme())) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, target));
                    } catch (ActivityNotFoundException ignored) {
                        Toast.makeText(MainActivity.this, tr("没有可打开此链接的应用", "No app available to open this link"), Toast.LENGTH_SHORT).show();
                    }
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                if (isInternalUrl(Uri.parse(url))) showWebView();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showConnectionPanel(tr("连接已断开，正在重新扫描可用客户端…", "Connection lost; rescanning available clients…"));
                    startDiscovery(true);
                }
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse response) {
                if (request.isForMainFrame() && response.getStatusCode() >= 400) {
                    int code = response.getStatusCode();
                    if (code == 401 || code == 403) {
                        showConnectionPanel(tr(
                                "客户端未开启多端互联或配对已撤销（HTTP " + code + "），请重新配对。",
                                "Device Sharing is disabled or pairing was revoked (HTTP " + code + "); pair again."
                        ));
                        startDiscovery(false);
                    } else {
                        showConnectionPanel(tr(
                                "客户端返回错误 " + code + "，请检查服务状态：" + serverUrl,
                                "Client returned HTTP " + code + "; check service status: " + serverUrl
                        ));
                    }
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> filePathCallback, FileChooserParams params) {
                if (pendingFileCallback != null) pendingFileCallback.onReceiveValue(null);
                pendingFileCallback = filePathCallback;
                Intent intent = params.createIntent();
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try {
                    startActivityForResult(intent, FileChooserParams.MODE_OPEN_MULTIPLE + 100);
                } catch (ActivityNotFoundException exception) {
                    pendingFileCallback = null;
                    filePathCallback.onReceiveValue(null);
                    Toast.makeText(MainActivity.this, tr("没有可用的文件选择器", "No file picker available"), Toast.LENGTH_SHORT).show();
                }
                return true;
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition, mimeType, contentLength) ->
                enqueueDownload(url, userAgent, contentDisposition, mimeType));
    }

    private boolean isInternalUrl(Uri uri) {
        if (serverUrl.isEmpty() || uri == null) return false;
        Uri origin = Uri.parse(serverUrl);
        return equal(origin.getScheme(), uri.getScheme())
                && equal(origin.getHost(), uri.getHost())
                && originPort(origin) == originPort(uri);
    }

    private int originPort(Uri uri) {
        if (uri.getPort() != -1) return uri.getPort();
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    private boolean equal(String left, String right) {
        return left != null && right != null && left.equalsIgnoreCase(right);
    }

    private void connectFromForm() {
        final String candidate;
        try {
            candidate = normalizeServerUrl(serverAddress.getText().toString());
        } catch (IllegalArgumentException exception) {
            connectionMessage.setText(exception.getMessage());
            return;
        }
        final String code = pairingCodeInput.getText().toString().trim();
        final String clientDeviceId = ensureClientDeviceId();
        final String clientName = clientDeviceName();
        final Map<String, PairedStudio> pairedMap = loadPairedStudios();

        connectButton.setEnabled(false);
        connectButton.setText(R.string.connect_button_verifying);
        connectionMessage.setText(tr("正在连接客户端并校验多端互联状态…", "Connecting to client and verifying Device Sharing…"));

        networkWorker.execute(() -> {
            // Check if already paired with this Studio and multi-device peering is enabled
            DiscoveredStudio existing = StudioDiscovery.probeEndpoint(candidate, pairedMap, "", 3500);
            if (existing == null) {
                mainHandler.post(() -> {
                    connectButton.setEnabled(true);
                    connectButton.setText(R.string.connect_button);
                    connectionMessage.setText(tr(
                            "无法连接到该地址，请确认客户端已启动且处于同一局域网或 Tailscale 网络。",
                            "Could not reach this URL; confirm the client is running on the same LAN or Tailscale network."
                    ));
                });
                return;
            }
            if (!existing.sharingEnabled) {
                mainHandler.post(() -> {
                    connectButton.setEnabled(true);
                    connectButton.setText(R.string.connect_button);
                    connectionMessage.setText(tr(
                            "该客户端未开启「多端互联」，请先在客户端开启多端互联后再连接。",
                            "Device Sharing is disabled on this client; enable Device Sharing on the host first."
                    ));
                });
                return;
            }
            if (existing.paired && !existing.accessToken.isEmpty() && code.isEmpty()) {
                savePairedStudio(new PairedStudio(
                        existing.deviceId,
                        existing.machineName,
                        existing.accessToken,
                        existing.allAddresses
                ));
                mainHandler.post(() -> {
                    connectButton.setEnabled(true);
                    connectButton.setText(R.string.connect_button);
                    connectToPairedStudio(candidate, existing.accessToken);
                });
                return;
            }

            // Otherwise require 6-digit pairing code
            PairingResult result = StudioDiscovery.pairWithCode(candidate, clientDeviceId, clientName, code);
            mainHandler.post(() -> {
                connectButton.setEnabled(true);
                connectButton.setText(R.string.connect_button);
                if (result.error != null || result.studio == null) {
                    connectionMessage.setText(result.error != null ? result.error : tr("配对失败", "Pairing failed"));
                    return;
                }
                pairingCodeInput.setText("");
                savePairedStudio(result.studio);
                Toast.makeText(MainActivity.this, tr("配对成功：", "Paired: ") + result.studio.machineName, Toast.LENGTH_SHORT).show();
                connectToPairedStudio(result.connectedUrl, result.studio.accessToken);
            });
        });
    }

    private void connectToPairedStudio(String targetUrl, String accessToken) {
        userRequestedSettings = false;
        serverUrl = targetUrl;
        activeAccessToken = accessToken;
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString(PREF_SERVER, serverUrl)
                .apply();
        applyPeerCookie();
        showWebView();
        webView.loadUrl(serverUrl + "/?h3_client=android");
    }

    private String normalizeServerUrl(String raw) {
        String value = raw.trim();
        if (value.isEmpty()) throw new IllegalArgumentException(tr("请输入或点选 MiniMax Studio 客户端地址", "Enter or select a MiniMax Studio client URL"));
        if (!value.contains("://")) value = "http://" + value;
        Uri uri = Uri.parse(value);
        String scheme = uri.getScheme();
        if (!("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme)) || uri.getHost() == null) {
            throw new IllegalArgumentException(tr("地址格式无效，请使用 HTTP 或 HTTPS 地址", "Invalid URL; use an HTTP or HTTPS address"));
        }
        if (uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null
                || (uri.getPath() != null && !uri.getPath().isEmpty() && !"/".equals(uri.getPath()))) {
            throw new IllegalArgumentException(tr("请只填写客户端 IP / Tailscale 主机和端口，不要添加路径或参数", "Enter only the host/IP and port without paths or query parameters"));
        }
        String authority = uri.getAuthority();
        if (uri.getPort() == -1 && "http".equalsIgnoreCase(scheme)) {
            authority = uri.getHost() + ":38193";
        }
        return scheme.toLowerCase(Locale.ROOT) + "://" + authority;
    }

    private void applyPeerCookie() {
        if (serverUrl.isEmpty()) return;
        String cookie = (activeAccessToken == null || activeAccessToken.isEmpty())
                ? PEER_COOKIE_NAME + "=; Max-Age=0; Path=/"
                : PEER_COOKIE_NAME + "=" + activeAccessToken + "; Max-Age=2592000; Path=/";
        CookieManager.getInstance().setCookie(serverUrl, cookie);
        CookieManager.getInstance().flush();
    }

    private void showWebView() {
        connectionPanel.setVisibility(View.GONE);
        webView.setVisibility(View.VISIBLE);
    }

    private void showConnectionPanel(String message) {
        if (!serverUrl.isEmpty() && serverAddress.getText().toString().trim().isEmpty()) {
            serverAddress.setText(serverUrl);
        }
        connectionMessage.setText(message);
        webView.setVisibility(View.GONE);
        connectionPanel.setVisibility(View.VISIBLE);
    }

    private void enqueueDownload(String url, String userAgent, String contentDisposition, String mimeType) {
        if (url == null || (!url.startsWith("http://") && !url.startsWith("https://"))) {
            Toast.makeText(this, tr("暂不支持直接下载非 HTTP 资源链接", "Non-HTTP download URLs are not supported"), Toast.LENGTH_SHORT).show();
            return;
        }
        if (Build.VERSION.SDK_INT <= Build.VERSION_CODES.P
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            pendingDownloadUrl = url;
            requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE}, STORAGE_PERMISSION_REQUEST);
            return;
        }
        DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
        String cookie = CookieManager.getInstance().getCookie(url);
        if (cookie != null) request.addRequestHeader("Cookie", cookie);
        if (!activeAccessToken.isEmpty()) {
            request.addRequestHeader("Authorization", "Bearer " + activeAccessToken);
            request.addRequestHeader("X-H3-Peer-Token", activeAccessToken);
        }
        if (userAgent != null) request.addRequestHeader("User-Agent", userAgent);
        if (mimeType != null) request.setMimeType(mimeType);
        request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
        request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, URLUtil.guessFileName(url, contentDisposition, mimeType));
        DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
        if (manager != null) {
            manager.enqueue(request);
            Toast.makeText(this, tr("已加入下载", "Download started"), Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != FileChooserParams.MODE_OPEN_MULTIPLE + 100 || pendingFileCallback == null) return;
        Uri[] results = null;
        if (resultCode == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                int count = data.getClipData().getItemCount();
                results = new Uri[count];
                for (int index = 0; index < count; index++) results[index] = data.getClipData().getItemAt(index).getUri();
            } else if (data.getData() != null) {
                results = new Uri[]{data.getData()};
            }
        }
        pendingFileCallback.onReceiveValue(results);
        pendingFileCallback = null;
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != STORAGE_PERMISSION_REQUEST) return;
        if (grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED && pendingDownloadUrl != null) {
            String url = pendingDownloadUrl;
            pendingDownloadUrl = null;
            enqueueDownload(url, webView.getSettings().getUserAgentString(), null, null);
        } else {
            pendingDownloadUrl = null;
            Toast.makeText(this, tr("未获得下载权限", "Storage permission denied"), Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (webView.getVisibility() == View.VISIBLE && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (pendingFileCallback != null) pendingFileCallback.onReceiveValue(null);
        networkWorker.shutdownNow();
        webView.destroy();
        super.onDestroy();
    }

    private final class AndroidBridge {
        @JavascriptInterface
        public void openServerSettings() {
            runOnUiThread(() -> {
                userRequestedSettings = true;
                showConnectionPanel(tr(
                        "可切换其他已配对客户端或输入 6 位配对码连接新设备。",
                        "Switch to another paired client or enter a 6-digit pairing code."
                ));
                startDiscovery(false);
            });
        }

        @JavascriptInterface
        public void onAuthInvalidated() {
            runOnUiThread(() -> {
                if (webView.getVisibility() == View.VISIBLE) {
                    webView.stopLoading();
                    showConnectionPanel(tr(
                            "客户端已关闭多端互联或当前配对已失效，请重新扫描或配对。",
                            "Device Sharing was disabled or pairing expired; rescan or pair again."
                    ));
                    startDiscovery(false);
                }
            });
        }
    }
}
