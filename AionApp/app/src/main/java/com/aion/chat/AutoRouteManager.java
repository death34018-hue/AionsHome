package com.aion.chat;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.BiConsumer;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;

/**
 * Event-driven, zero-polling route coordinator shared by LauncherActivity,
 * WebViewActivity, and AionPushService.
 */
final class AutoRouteManager {
    private static final String TAG = "AutoRoute";
    private static final String PREFS = "aion_prefs";
    private static final String KEY_SAVED_URL = "saved_url";
    private static AutoRouteManager instance;

    private final AutoRoutePolicy policy;
    private final OkHttpClient probeClient;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    static synchronized AutoRouteManager shared() {
        if (instance == null) {
            instance = new AutoRouteManager();
        }
        return instance;
    }

    private AutoRouteManager() {
        this.probeClient = new OkHttpClient.Builder()
                .connectTimeout(AutoRoutePolicy.LAN_PROBE_CONNECT_MS, TimeUnit.MILLISECONDS)
                .readTimeout(AutoRoutePolicy.LAN_PROBE_READ_MS, TimeUnit.MILLISECONDS)
                .callTimeout(AutoRoutePolicy.LAN_PROBE_CALL_MS, TimeUnit.MILLISECONDS)
                .retryOnConnectionFailure(false)
                .followRedirects(false)
                .build();
        this.policy = new AutoRoutePolicy(this::probeHomeLan, System::currentTimeMillis);
    }

    static boolean isAutoRouteEnabled(Context context) {
        if (context == null) return false;
        return context.getApplicationContext()
                .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getBoolean(AutoRoutePolicy.PREF_AUTO_ROUTE, false);
    }

    static void setAutoRouteEnabled(Context context, boolean enabled) {
        if (context == null) return;
        context.getApplicationContext()
                .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(AutoRoutePolicy.PREF_AUTO_ROUTE, enabled)
                .apply();
    }

    static AutoRoutePolicy.TransportKind classifyCapabilities(NetworkCapabilities caps) {
        if (caps == null) return AutoRoutePolicy.TransportKind.NONE;
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                || caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) {
            return AutoRoutePolicy.TransportKind.WIFI_OR_ETHERNET;
        }
        if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) {
            return AutoRoutePolicy.TransportKind.CELLULAR;
        }
        return AutoRoutePolicy.TransportKind.NONE;
    }

    AutoRoutePolicy.NetworkSnapshot readNetworkSnapshot(Context context) {
        ConnectivityManager cm = (ConnectivityManager) context.getApplicationContext()
                .getSystemService(Context.CONNECTIVITY_SERVICE);
        if (cm == null) {
            return new AutoRoutePolicy.NetworkSnapshot(0L, AutoRoutePolicy.TransportKind.NONE);
        }
        Network active = cm.getActiveNetwork();
        if (active == null) {
            return new AutoRoutePolicy.NetworkSnapshot(0L, AutoRoutePolicy.TransportKind.NONE);
        }
        NetworkCapabilities caps = cm.getNetworkCapabilities(active);
        return new AutoRoutePolicy.NetworkSnapshot(active.getNetworkHandle(), classifyCapabilities(caps));
    }

    /**
     * Returns an instant route if zero probing is required (Cellular or cached WiFi handle),
     * or null when a background WiFi LAN ping is needed.
     */
    String peekInstantRoute(Context context, String currentUrl) {
        AutoRoutePolicy.NetworkSnapshot snap = readNetworkSnapshot(context);
        String instant = policy.peekInstantRoute(snap, currentUrl);
        if (instant != null && isAutoRouteEnabled(context)) {
            persistResolvedUrl(context, instant);
        }
        return instant;
    }

    boolean shouldSwitchWebView(String currentUrl, String targetUrl, boolean urgent) {
        return policy.shouldSwitch(currentUrl, targetUrl, urgent);
    }

    void invalidateWifiCache() {
        policy.invalidateWifiCache();
    }

    void resolveAsync(Context context, String currentUrl, boolean forceProbe,
                      BiConsumer<String, Boolean> onResolved) {
        final Context app = context.getApplicationContext();
        executor.execute(() -> {
            AutoRoutePolicy.NetworkSnapshot snap = readNetworkSnapshot(app);
            String resolved = policy.resolve(snap, currentUrl, forceProbe);
            boolean urgent = AutoRoutePolicy.isLanBrokenOnTransport(currentUrl, snap.transport);
            if (isAutoRouteEnabled(app)) {
                persistResolvedUrl(app, resolved);
            }
            if (onResolved != null) {
                mainHandler.post(() -> onResolved.accept(resolved, urgent));
            }
        });
    }

    private void persistResolvedUrl(Context context, String resolvedPageUrl) {
        if (resolvedPageUrl == null || resolvedPageUrl.trim().isEmpty()) return;
        SharedPreferences prefs = context.getApplicationContext()
                .getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String previous = prefs.getString(KEY_SAVED_URL, "");
        if (!AutoRoutePolicy.sameOrigin(previous, resolvedPageUrl)) {
            prefs.edit()
                    .putString(KEY_SAVED_URL, resolvedPageUrl)
                    .putString(PushServiceStartPolicy.PREF_LAST_ACTIVE_URL, resolvedPageUrl)
                    .apply();
        }
    }

    private boolean probeHomeLan(String pingUrl) {
        Request request = new Request.Builder()
                .url(pingUrl)
                .header("Cache-Control", "no-store")
                .build();
        try (Response response = probeClient.newCall(request).execute()) {
            boolean ok = response.isSuccessful();
            Log.i(TAG, "LAN probe " + pingUrl + " -> HTTP " + response.code());
            return ok;
        } catch (Exception e) {
            Log.i(TAG, "LAN probe unavailable (" + e.getClass().getSimpleName() + ") -> Cloudflare");
            return false;
        }
    }
}
