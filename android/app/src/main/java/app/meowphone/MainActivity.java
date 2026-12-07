package app.meowphone;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.Window;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import com.google.mlkit.vision.barcode.common.Barcode;
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Meow Phone: the dashboard UI is bundled in assets/index.html.
 * It talks to the agents on your mining PCs through {@link Bridge}, which only allows requests to agent addresses
 * you added in the app (LAN or tailnet, http or https). Several rigs can be added.
 */
public class MainActivity extends Activity {

    private static final int PINE = Color.parseColor("#c2410c");
    private static final int REQ_SAVE = 41, REQ_PICK = 42;
    private WebView web;
    private SharedPreferences prefs;
    private final ExecutorService pool = Executors.newFixedThreadPool(4);
    private String pendingSave;                       // content waiting for the "save as" screen
    private ValueCallback<Uri[]> pendingPick;         // <input type=file> waiting for a file

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences("rig", MODE_PRIVATE);
        Window window = getWindow();
        window.setStatusBarColor(PINE);
        window.setNavigationBarColor(PINE);

        web = new WebView(this);
        web.setBackgroundColor(PINE);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        web.setFocusable(true);
        web.setFocusableInTouchMode(true);

        web.addJavascriptInterface(new Bridge(), "HPNative");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if ("file".equals(uri.getScheme())) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                }
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override   // lets "Restore from a file" open the phone's file picker
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams params) {
                if (pendingPick != null) pendingPick.onReceiveValue(null);
                pendingPick = cb;
                try {
                    Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                    i.addCategory(Intent.CATEGORY_OPENABLE);
                    i.setType("*/*");
                    startActivityForResult(i, REQ_PICK);
                } catch (Exception e) {
                    pendingPick = null;
                    return false;
                }
                return true;
            }
        });
        setContentView(web);
        web.requestFocus();
        web.loadUrl("file:///android_asset/index.html");
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == REQ_PICK) {
            if (pendingPick != null) {
                Uri u = (res == RESULT_OK && data != null) ? data.getData() : null;
                pendingPick.onReceiveValue(u != null ? new Uri[]{u} : null);
                pendingPick = null;
            }
        } else if (req == REQ_SAVE) {
            final String content = pendingSave;
            pendingSave = null;
            if (res != RESULT_OK || data == null || data.getData() == null || content == null) {
                js("window.__hpSaved && window.__hpSaved(false,'cancelled')");
                return;
            }
            final Uri u = data.getData();
            pool.execute(() -> {
                boolean ok = true;
                String msg = "saved";
                try (OutputStream os = getContentResolver().openOutputStream(u)) {
                    os.write(content.getBytes(StandardCharsets.UTF_8));
                } catch (Exception e) {
                    ok = false;
                    msg = String.valueOf(e.getMessage());
                }
                js("window.__hpSaved && window.__hpSaved(" + ok + "," + JSONObject.quote(msg) + ")");
            });
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) {
            web.onResume();
            web.evaluateJavascript("window.__hpResume && window.__hpResume()", null);
        }
    }

    @Override
    protected void onPause() {
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        pool.shutdownNow();
        if (web != null) {
            web.removeJavascriptInterface("HPNative");
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }

    private static String readAll(InputStream in) throws IOException {
        if (in == null) return "";
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
        in.close();
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    private void js(final String code) {
        final WebView w = web;
        if (w != null) w.post(() -> {
            if (web != null) web.evaluateJavascript(code, null);
        });
    }

    private void deliver(String id, boolean ok, int status, String body) {
        js("window.__hpDone && window.__hpDone(" + JSONObject.quote(id) + "," + ok + "," + status + "," + JSONObject.quote(body) + ")");
    }

    private Set<String> hosts() {
        Set<String> h = new HashSet<>(prefs.getStringSet("agent_hosts", new HashSet<>()));
        String legacy = prefs.getString("agent_host", "");
        if (!legacy.isEmpty()) h.add(legacy.toLowerCase());
        return h;
    }

    private class Bridge {
        /** Allow the app to talk to this agent (its host). Called for every rig you add. */
        @JavascriptInterface
        public void setAgent(String url) {
            try {
                Set<String> h = hosts();
                h.add(new URL(url).getHost().toLowerCase());
                prefs.edit().putStringSet("agent_hosts", h).apply();
            } catch (Exception ignored) {
            }
        }

        /** Stop allowing an agent (when a rig is removed). */
        @JavascriptInterface
        public void forgetAgent(String url) {
            try {
                Set<String> h = hosts();
                String host = new URL(url).getHost().toLowerCase();
                h.remove(host);
                SharedPreferences.Editor e = prefs.edit().putStringSet("agent_hosts", h);
                if (host.equalsIgnoreCase(prefs.getString("agent_host", ""))) e.remove("agent_host");
                e.apply();
            } catch (Exception ignored) {
            }
        }

        /** Copy text (overclock profile lines, results) to the phone's clipboard. */
        @JavascriptInterface
        public void copyText(final String text) {
            runOnUiThread(() -> {
                android.content.ClipboardManager cm = (android.content.ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                if (cm != null) cm.setPrimaryClip(android.content.ClipData.newPlainText("Meow Phone", text));
            });
        }

        /** Phone notifications: which rigs and which kinds of alert (checked in the background every ~15 min). */
        @JavascriptInterface
        public void setNotifyConfig(final String json) {
            AlertWorker.configure(MainActivity.this, json);
            try {
                if (new org.json.JSONObject(json).getJSONArray("events").length() > 0 && android.os.Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission("android.permission.POST_NOTIFICATIONS") != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                    runOnUiThread(() -> requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 43));
                }
            } catch (Exception ignored) {
            }
        }

        /** Show a notification right away (to test that notifications are allowed), then check the rigs. */
        @JavascriptInterface
        public void testNotification() {
            AlertWorker.show(MainActivity.this, 1, "Meow Phone", "Notifications work. Rig alerts are checked about every 15 minutes.");
            AlertWorker.runNow(MainActivity.this);
        }

        /** Scan the pairing QR code the agent shows -> window.__hpScan(text, error). */
        @JavascriptInterface
        public void scanQR() {
            runOnUiThread(() -> {
                try {
                    GmsBarcodeScannerOptions o = new GmsBarcodeScannerOptions.Builder()
                            .setBarcodeFormats(Barcode.FORMAT_QR_CODE).build();
                    GmsBarcodeScanning.getClient(MainActivity.this, o).startScan()
                            .addOnSuccessListener(b -> js("window.__hpScan && window.__hpScan(" + JSONObject.quote(String.valueOf(b.getRawValue())) + ",null)"))
                            .addOnCanceledListener(() -> js("window.__hpScan && window.__hpScan(null,'cancelled')"))
                            .addOnFailureListener(e -> js("window.__hpScan && window.__hpScan(null," + JSONObject.quote(String.valueOf(e.getMessage())) + ")"));
                } catch (Exception e) {
                    js("window.__hpScan && window.__hpScan(null," + JSONObject.quote(String.valueOf(e.getMessage())) + ")");
                }
            });
        }

        /** Save text (CSV export, settings backup) where the user picks -> window.__hpSaved(ok, msg). */
        @JavascriptInterface
        public void saveFile(final String name, final String mime, final String content) {
            runOnUiThread(() -> {
                pendingSave = content;
                try {
                    Intent i = new Intent(Intent.ACTION_CREATE_DOCUMENT);
                    i.addCategory(Intent.CATEGORY_OPENABLE);
                    i.setType(mime == null || mime.isEmpty() ? "text/plain" : mime);
                    i.putExtra(Intent.EXTRA_TITLE, name);
                    startActivityForResult(i, REQ_SAVE);
                } catch (Exception e) {
                    pendingSave = null;
                    js("window.__hpSaved && window.__hpSaved(false," + JSONObject.quote(String.valueOf(e.getMessage())) + ")");
                }
            });
        }

        /** HPNative.request(id, method, url, headersJson, body) -> window.__hpDone(id, ok, status, body) */
        @JavascriptInterface
        public void request(final String id, final String method, final String url, final String headersJson, final String body) {
            pool.execute(() -> {
                boolean ok = false;
                int status = 0;
                String resp;
                HttpURLConnection conn = null;
                try {
                    URL u = new URL(url);
                    boolean isWeb = "http".equals(u.getProtocol()) || "https".equals(u.getProtocol());
                    if (!isWeb || !hosts().contains(u.getHost().toLowerCase())) {
                        throw new IOException("blocked: not one of your agent addresses");
                    }
                    conn = (HttpURLConnection) u.openConnection();
                    conn.setConnectTimeout(8000);
                    conn.setReadTimeout(20000);
                    String m = "POST".equals(method) ? "POST" : "GET";
                    conn.setRequestMethod(m);
                    conn.setRequestProperty("User-Agent", "Meow-Phone-Android/1.1");
                    JSONObject h = new JSONObject(headersJson == null || headersJson.isEmpty() ? "{}" : headersJson);
                    Iterator<String> keys = h.keys();
                    while (keys.hasNext()) {
                        String k = keys.next();
                        conn.setRequestProperty(k, h.getString(k));
                    }
                    if ("POST".equals(m)) {
                        byte[] data = (body == null ? "" : body).getBytes(StandardCharsets.UTF_8);
                        conn.setDoOutput(true);
                        conn.setFixedLengthStreamingMode(data.length);
                        OutputStream os = conn.getOutputStream();
                        os.write(data);
                        os.close();
                    }
                    status = conn.getResponseCode();
                    ok = status >= 200 && status < 300;
                    resp = readAll(ok ? conn.getInputStream() : conn.getErrorStream());
                } catch (Exception e) {
                    resp = String.valueOf(e.getMessage());
                } finally {
                    if (conn != null) conn.disconnect();
                }
                deliver(id, ok, status, resp);
            });
        }
    }
}
