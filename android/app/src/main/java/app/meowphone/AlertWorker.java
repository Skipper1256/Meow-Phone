package app.meowphone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;

import androidx.annotation.NonNull;
import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.OneTimeWorkRequest;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.TimeUnit;

/**
 * Phone notifications: every ~15 minutes (Android's minimum for background work) it asks each rig's agent for new
 * alerts (/api/alerts) and shows the kinds you switched on in the app (by default only "safety stop").
 * For instant alerts use ntfy or Matrix; this is the no-extra-app option.
 */
public class AlertWorker extends Worker {
    static final String CHANNEL = "alerts", WORK = "meowphone-alerts";

    public AlertWorker(@NonNull Context c, @NonNull WorkerParameters p) { super(c, p); }

    /** Save what to watch and (re)schedule the background check. cfg = {"rigs":[{url,token,name}], "events":[...]} */
    static void configure(Context c, String cfg) {
        SharedPreferences prefs = c.getSharedPreferences("rig", Context.MODE_PRIVATE);
        prefs.edit().putString("notify_cfg", cfg).apply();
        boolean any = false;
        try { any = new JSONObject(cfg).optJSONArray("events") != null && new JSONObject(cfg).getJSONArray("events").length() > 0; } catch (Exception ignored) { }
        WorkManager wm = WorkManager.getInstance(c);
        if (any) {
            wm.enqueueUniquePeriodicWork(WORK, ExistingPeriodicWorkPolicy.UPDATE,
                    new PeriodicWorkRequest.Builder(AlertWorker.class, 15, TimeUnit.MINUTES).build());
        } else {
            wm.cancelUniqueWork(WORK);
        }
    }

    static void runNow(Context c) {
        WorkManager.getInstance(c).enqueue(new OneTimeWorkRequest.Builder(AlertWorker.class).build());
    }

    static void ensureChannel(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm != null && nm.getNotificationChannel(CHANNEL) == null) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, "Rig alerts", NotificationManager.IMPORTANCE_HIGH);
            ch.setDescription("Safety stops, blocks found and other alerts from your mining rigs");
            nm.createNotificationChannel(ch);
        }
    }

    static void show(Context c, int id, String title, String text) {
        ensureChannel(c);
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (nm == null) return;
        Intent open = new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(c, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new Notification.Builder(c, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_sys_warning)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(pi)
                .setAutoCancel(true)
                .build();
        try { nm.notify(id, n); } catch (SecurityException ignored) { }   // notifications turned off for the app
    }

    private static String get(String url, String token) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        try {
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(12000);
            conn.setRequestProperty("Authorization", "Bearer " + token);
            if (conn.getResponseCode() != 200) throw new Exception("HTTP " + conn.getResponseCode());
            InputStream in = conn.getInputStream();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        } finally {
            conn.disconnect();
        }
    }

    @NonNull
    @Override
    public Result doWork() {
        Context c = getApplicationContext();
        SharedPreferences prefs = c.getSharedPreferences("rig", Context.MODE_PRIVATE);
        try {
            JSONObject cfg = new JSONObject(prefs.getString("notify_cfg", "{}"));
            JSONArray rigs = cfg.optJSONArray("rigs"), ev = cfg.optJSONArray("events");
            if (rigs == null || ev == null || ev.length() == 0) return Result.success();
            Set<String> want = new HashSet<>();
            for (int i = 0; i < ev.length(); i++) want.add(ev.getString(i));
            for (int i = 0; i < rigs.length(); i++) {
                JSONObject r = rigs.getJSONObject(i);
                String base = r.optString("url").replaceAll("/+$", ""), key = "notify_last_" + base, bootKey = "notify_boot_" + base;
                if (base.isEmpty()) continue;
                int last = prefs.getInt(key, -2);
                long boot = prefs.getLong(bootKey, 0);
                try {
                    JSONObject res = new JSONObject(get(base + "/api/alerts?since=-1", r.optString("token")));
                    int newest = res.optInt("last", -1);
                    long nowBoot = res.optLong("boot", 0);
                    if (last == -2) {
                        // first check of this rig: just remember where it is, don't replay old alerts
                    } else {
                        if (nowBoot != boot) last = -1;             // the agent restarted: its alert numbers start again at 0
                        JSONArray a = res.optJSONArray("alerts");
                        int shown = 0;
                        for (int k = 0; a != null && k < a.length(); k++) {
                            JSONObject x = a.getJSONObject(k);
                            if (x.optInt("id") <= last || !want.contains(x.optString("event"))) continue;
                            if (++shown > 5) break;                 // don't flood the phone after a long time offline
                            String rig = r.optString("name");
                            if (rig.isEmpty()) rig = x.optString("rig", "Rig");
                            String msg = x.optString("msg");
                            show(c, (base + nowBoot + "/" + x.optInt("id")).hashCode(), rig + ": " + x.optString("title"), msg.isEmpty() ? x.optString("title") : msg);
                        }
                    }
                    prefs.edit().putInt(key, newest).putLong(bootKey, nowBoot).apply();
                } catch (Exception ignored) {
                    // rig offline: try again next time
                }
            }
        } catch (Exception ignored) { }
        return Result.success();
    }
}
