package com.aion.chat;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.webkit.CookieManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;

import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.ResponseBody;

/** Bounded, host-independent LRU cache for replayable chat media. */
final class MediaCacheStore {
    private static final String PREFS = "aion_prefs";
    private static final String KEY_LIMIT_MB = "media_cache_limit_mb";
    private static final String KEY_MAX_AGE_DAYS = "media_cache_max_age_days";
    private static final int DEFAULT_LIMIT_MB = 512;
    private static final int MIN_LIMIT_MB = 128;
    private static final int MAX_LIMIT_MB = 4096;
    private static final int DEFAULT_MAX_AGE_DAYS = 14;
    private static final int MIN_MAX_AGE_DAYS = 1;
    private static final int MAX_MAX_AGE_DAYS = 90;
    private static final long MAX_SINGLE_FILE = 100L * 1024L * 1024L;
    private static final long MAX_PUT_BYTES = 10L * 1024L * 1024L;
    private static final long RECENT_PROTECTION_MS = 3L * 24L * 60L * 60L * 1000L;
    private static final int BUFFER_SIZE = 32 * 1024;

    private final File cacheDir;
    private final SharedPreferences preferences;
    private final OkHttpClient client;
    private final ExecutorService maintenance = Executors.newSingleThreadExecutor();
    private final ExecutorService audioDownloads = Executors.newFixedThreadPool(2);
    private final Map<String, List<java.util.function.Consumer<File>>> pendingAudio = new HashMap<>();
    private final Object[] downloadLocks = new Object[16];
    private volatile int limitMbFallback = DEFAULT_LIMIT_MB;
    private volatile int maxAgeDaysFallback = DEFAULT_MAX_AGE_DAYS;
    private static MediaCacheStore shared;

    static synchronized MediaCacheStore shared(Context context) {
        if (shared == null) shared = new MediaCacheStore(context);
        return shared;
    }

    MediaCacheStore(Context context) {
        this(new File(context.getApplicationContext().getCacheDir(), "media-v1"),
                context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE),
                new OkHttpClient.Builder().connectTimeout(5, java.util.concurrent.TimeUnit.SECONDS)
                    .readTimeout(15, java.util.concurrent.TimeUnit.SECONDS)
                    .callTimeout(25, java.util.concurrent.TimeUnit.SECONDS).build());
    }

    MediaCacheStore(File directory, SharedPreferences prefs, OkHttpClient httpClient) {
        cacheDir = directory;
        if (!cacheDir.exists()) cacheDir.mkdirs();
        preferences = prefs;
        client = httpClient;
        for (int i = 0; i < downloadLocks.length; i++) downloadLocks[i] = new Object();
        maintenance.execute(this::enforceLimit);
    }

    /** Native MediaPlayer bypasses WebView interception, so give it the same local files. */
    void loadAudio(String url, Map<String, String> headers, boolean prefetch,
                   java.util.function.Consumer<File> completion) {
        final String key;
        try {
            java.net.URI uri = java.net.URI.create(url);
            if (!isCacheablePath(uri.getPath())) { completion.accept(null); return; }
            key = sha256(uri.getPath() + (uri.getRawQuery() == null ? "" : "?" + uri.getRawQuery()));
        } catch (Exception ignored) { completion.accept(null); return; }
        // A cached replay must never queue behind unrelated slow prefetches.
        File cachedData = new File(cacheDir, key + ".data"), cachedMeta = new File(cacheDir, key + ".json");
        String cachedType = readContentType(cachedMeta);
        if (cachedData.isFile() && cachedType != null && cachedType.startsWith("audio/")
                && !isExpired(cachedData, System.currentTimeMillis())) {
            touch(cachedData, cachedMeta);
            completion.accept(cachedData);
            return;
        }
        synchronized (pendingAudio) {
            List<java.util.function.Consumer<File>> waiting = pendingAudio.get(key);
            if (waiting != null) { if (!prefetch) waiting.add(completion); return; }
            // Only a few upcoming clips may compete with messages and the clip being played.
            if (prefetch && pendingAudio.size() >= 3) return;
            waiting = new ArrayList<>();
            waiting.add(completion);
            pendingAudio.put(key, waiting);
        }
        audioDownloads.execute(() -> {
            File result = null;
            synchronized (downloadLocks[(key.hashCode() & Integer.MAX_VALUE) % downloadLocks.length]) {
                File data = new File(cacheDir, key + ".data"), meta = new File(cacheDir, key + ".json");
                String type = readContentType(meta);
                if (data.isFile() && type != null && type.startsWith("audio/")
                        && !isExpired(data, System.currentTimeMillis())) {
                    touch(data, meta); result = data;
                } else {
                    if (data.exists() && isExpired(data, System.currentTimeMillis())) {
                        data.delete();
                        meta.delete();
                    }
                    if (download(url, headers, data, meta)) {
                        type = readContentType(meta);
                        if (type != null && type.startsWith("audio/")) result = data;
                        scheduleMaintenance(this::enforceLimit);
                    }
                }
            }
            List<java.util.function.Consumer<File>> waiting;
            synchronized (pendingAudio) { waiting = pendingAudio.remove(key); }
            if (waiting != null) for (java.util.function.Consumer<File> callback : waiting) callback.accept(result);
        });
    }

    WebResourceResponse intercept(WebResourceRequest webRequest) {
        if (webRequest == null || !"GET".equalsIgnoreCase(webRequest.getMethod())) return null;
        Uri uri = webRequest.getUrl();
        String path = uri.getPath();
        if (!isCacheablePath(path) || hasHeader(webRequest.getRequestHeaders(), "Range")) return null;

        String key = sha256((path == null ? "" : path)
                + (uri.getEncodedQuery() == null ? "" : "?" + uri.getEncodedQuery()));
        File data = new File(cacheDir, key + ".data");
        File meta = new File(cacheDir, key + ".json");
        synchronized (downloadLocks[(key.hashCode() & Integer.MAX_VALUE) % downloadLocks.length]) {
        try {
            String contentType = readContentType(meta);
            if (data.isFile() && contentType != null) {
                if (!isExpired(data, System.currentTimeMillis())) {
                    touch(data, meta);
                    return response(data, contentType, "hit");
                }
                data.delete();
                meta.delete();
            }
            if (!download(webRequest, data, meta)) return null;
            contentType = readContentType(meta);
            if (contentType == null) return null;
            scheduleMaintenance(this::enforceLimit);
            return response(data, contentType, "miss-stored");
        } catch (Exception e) {
            data.delete();
            meta.delete();
            return null;
        }
        }
    }

    synchronized JSONObject getInfo() {
        JSONObject result = new JSONObject();
        try {
            result.put("bytes", currentBytes());
            result.put("limitMb", getLimitMb());
            result.put("maxAgeDays", getMaxAgeDays());
            result.put("files", dataFiles().size());
        } catch (Exception ignored) {}
        return result;
    }

    void setLimitMb(int value) {
        int safeValue = Math.max(MIN_LIMIT_MB, Math.min(MAX_LIMIT_MB, value));
        limitMbFallback = safeValue;
        if (preferences != null) preferences.edit().putInt(KEY_LIMIT_MB, safeValue).apply();
        scheduleMaintenance(this::enforceLimit);
    }

    int getMaxAgeDays() {
        return Math.max(MIN_MAX_AGE_DAYS, Math.min(MAX_MAX_AGE_DAYS,
                preferences == null ? maxAgeDaysFallback : preferences.getInt(KEY_MAX_AGE_DAYS, DEFAULT_MAX_AGE_DAYS)));
    }

    void setMaxAgeDays(int days) {
        int safeDays = Math.max(MIN_MAX_AGE_DAYS, Math.min(MAX_MAX_AGE_DAYS, days));
        maxAgeDaysFallback = safeDays;
        if (preferences != null) preferences.edit().putInt(KEY_MAX_AGE_DAYS, safeDays).apply();
        scheduleMaintenance(this::enforceLimit);
    }

    boolean put(String pathAndQuery, String contentType, byte[] bytes) {
        String keyInput = normalizeCacheKeyInput(pathAndQuery);
        if (keyInput == null || bytes == null || bytes.length == 0 || bytes.length > MAX_PUT_BYTES) {
            return false;
        }
        String cleanType = contentType == null ? "" : contentType;
        int semicolon = cleanType.indexOf(';');
        if (semicolon >= 0) cleanType = cleanType.substring(0, semicolon).trim();
        if (!isMediaContentType(cleanType)) return false;

        String key = sha256(keyInput);
        File data = new File(cacheDir, key + ".data");
        File meta = new File(cacheDir, key + ".json");
        File tempData = new File(cacheDir, data.getName() + ".part");
        File tempMeta = new File(cacheDir, meta.getName() + ".part");
        synchronized (downloadLocks[(key.hashCode() & Integer.MAX_VALUE) % downloadLocks.length]) {
            try {
                try (OutputStream output = new BufferedOutputStream(new FileOutputStream(tempData))) {
                    output.write(bytes);
                }
                JSONObject metadata = new JSONObject();
                metadata.put("contentType", cleanType);
                metadata.put("sourcePath", keyInput);
                try (OutputStream output = new FileOutputStream(tempMeta)) {
                    output.write(metadata.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                }
                replace(tempData, data);
                replace(tempMeta, meta);
                touch(data, meta);
                scheduleMaintenance(this::enforceLimit);
                return true;
            } catch (Exception e) {
                tempData.delete();
                tempMeta.delete();
                return false;
            }
        }
    }

    void putAsync(String pathAndQuery, String contentType,
                  java.util.concurrent.Callable<byte[]> bytesSupplier) {
        if (bytesSupplier == null || normalizeCacheKeyInput(pathAndQuery) == null) return;
        scheduleMaintenance(() -> {
            try {
                put(pathAndQuery, contentType, bytesSupplier.call());
            } catch (Exception ignored) {}
        });
    }

    File lookupCachedData(String pathAndQuery) {
        String keyInput = normalizeCacheKeyInput(pathAndQuery);
        if (keyInput == null) return null;
        String key = sha256(keyInput);
        File data = new File(cacheDir, key + ".data");
        File meta = new File(cacheDir, key + ".json");
        if (!data.isFile() || readContentType(meta) == null) return null;
        if (isExpired(data, System.currentTimeMillis())) return null;
        return data;
    }

    void clear() {
        scheduleMaintenance(() -> {
            File[] files = cacheDir.listFiles();
            if (files == null) return;
            for (File file : files) file.delete();
        });
    }

    void shutdown() {
        if (this == shared) return; // App-level cache is also owned by the push service.
        maintenance.shutdown();
        audioDownloads.shutdown();
    }

    private boolean download(WebResourceRequest webRequest, File data, File meta) {
        Map<String, String> headers = new HashMap<>(webRequest.getRequestHeaders());
        String cookie = CookieManager.getInstance().getCookie(webRequest.getUrl().toString());
        if (cookie != null && !cookie.trim().isEmpty()) headers.put("Cookie", cookie);
        return download(webRequest.getUrl().toString(), headers, data, meta);
    }

    private boolean download(String url, Map<String, String> headers, File data, File meta) {
        Request.Builder builder = new Request.Builder().url(url);
        copyHeader(headers, builder, "User-Agent");
        copyHeader(headers, builder, "Accept");
        copyHeader(headers, builder, "Cookie");

        File tempData = new File(cacheDir, data.getName() + ".part");
        File tempMeta = new File(cacheDir, meta.getName() + ".part");
        try (Response response = client.newCall(builder.build()).execute()) {
            ResponseBody body = response.body();
            if (response.code() != 200 || body == null) return false;
            long announcedLength = body.contentLength();
            if (announcedLength > MAX_SINGLE_FILE) return false;
            String contentType = response.header("Content-Type", "application/octet-stream");
            int semicolon = contentType.indexOf(';');
            if (semicolon >= 0) contentType = contentType.substring(0, semicolon).trim();
            if (!isMediaContentType(contentType)) return false;

            long written = 0;
            try (InputStream input = new BufferedInputStream(body.byteStream());
                 OutputStream output = new BufferedOutputStream(new FileOutputStream(tempData))) {
                byte[] buffer = new byte[BUFFER_SIZE];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    written += count;
                    if (written > MAX_SINGLE_FILE) throw new java.io.IOException("media too large");
                    output.write(buffer, 0, count);
                }
            }
            if (written == 0 || (announcedLength >= 0 && written != announcedLength)) {
                throw new java.io.IOException("incomplete media");
            }
            JSONObject metadata = new JSONObject();
            metadata.put("contentType", contentType);
            metadata.put("sourcePath", java.net.URI.create(url).getPath());
            try (OutputStream output = new FileOutputStream(tempMeta)) {
                output.write(metadata.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
            }
            replace(tempData, data);
            replace(tempMeta, meta);
            return true;
        } catch (Exception e) {
            tempData.delete();
            tempMeta.delete();
            return false;
        }
    }

    void enforceLimitNow() {
        enforceLimit();
    }

    private void scheduleMaintenance(Runnable task) {
        if (!maintenance.isShutdown()) maintenance.execute(task);
    }

    private long getMaxAgeMs() {
        return getMaxAgeDays() * 24L * 60L * 60L * 1000L;
    }

    private boolean isExpired(File data, long now) {
        return now - data.lastModified() > getMaxAgeMs();
    }

    private synchronized void enforceLimit() {
        long now = System.currentTimeMillis();
        long maxAgeMs = getMaxAgeMs();
        File[] entries = cacheDir.listFiles();
        if (entries != null) {
            for (File file : entries) {
                String name = file.getName();
                if (name.endsWith(".part") && now - file.lastModified() > 24L * 60 * 60 * 1000) {
                    file.delete();
                } else if (name.endsWith(".json")) {
                    File pairedData = new File(cacheDir, name.substring(0, name.length() - 5) + ".data");
                    if (!pairedData.isFile()) file.delete();
                }
            }
        }
        List<File> files = dataFiles();
        List<File> live = new ArrayList<>();
        long total = 0;
        for (File file : files) {
            if (now - file.lastModified() > maxAgeMs) {
                File meta = new File(cacheDir, file.getName().replace(".data", ".json"));
                file.delete();
                meta.delete();
                continue;
            }
            live.add(file);
            total += file.length();
        }
        long limit = getLimitMb() * 1024L * 1024L;
        if (total <= limit) return;

        long target = (long) (limit * 0.70d);
        long recentCutoff = now - RECENT_PROTECTION_MS;
        live.sort(Comparator.comparingLong(File::lastModified));
        total = deleteUntil(live, total, target, recentCutoff);
        if (total > target) deleteUntil(live, total, target, Long.MAX_VALUE);
    }

    private long deleteUntil(List<File> files, long total, long target, long newestAllowed) {
        for (File data : files) {
            if (total <= target) break;
            if (!data.exists() || data.lastModified() > newestAllowed) continue;
            long size = data.length();
            File meta = new File(cacheDir, data.getName().replace(".data", ".json"));
            if (data.delete()) total -= size;
            meta.delete();
        }
        return total;
    }

    private List<File> dataFiles() {
        List<File> result = new ArrayList<>();
        File[] files = cacheDir.listFiles();
        if (files == null) return result;
        for (File file : files) {
            if (file.isFile() && file.getName().endsWith(".data")) result.add(file);
            else if (file.getName().endsWith(".part")
                    && file.lastModified() < System.currentTimeMillis() - 24L * 60 * 60 * 1000) file.delete();
        }
        return result;
    }

    private long currentBytes() {
        long total = 0;
        for (File file : dataFiles()) total += file.length();
        return total;
    }

    private int getLimitMb() {
        return Math.max(MIN_LIMIT_MB, Math.min(MAX_LIMIT_MB,
                preferences == null ? limitMbFallback : preferences.getInt(KEY_LIMIT_MB, DEFAULT_LIMIT_MB)));
    }

    static String normalizeCacheKeyInput(String pathAndQuery) {
        if (pathAndQuery == null || pathAndQuery.trim().isEmpty()) return null;
        try {
            java.net.URI uri = java.net.URI.create(pathAndQuery.trim());
            String path = uri.getRawPath();
            String decodedPath = uri.getPath();
            if (path == null || decodedPath == null || decodedPath.contains("..") || decodedPath.contains("\\")) {
                return null;
            }
            if (!isCacheablePath(path)) return null;
            String query = uri.getRawQuery();
            return query == null || query.isEmpty() ? path : path + "?" + query;
        } catch (Exception ignored) {
            return null;
        }
    }

    static boolean isCacheablePath(String path) {
        if (path == null) return false;
        return path.startsWith("/uploads/")
                || path.startsWith("/cr-uploads/")
                || "/api/chat-media/thumbnail".equals(path)
                || path.startsWith("/api/tts/audio/")
                || path.startsWith("/alarm-tts/")
                || path.startsWith("/api/theater/tts/audio/")
                || path.startsWith("/api/theater/studio/audio/")
                || path.startsWith("/api/gift/thumbnail/")
                || (path.startsWith("/api/diaries/") && path.endsWith("/tts/audio"));
    }

    private static boolean isMediaContentType(String value) {
        String type = value.toLowerCase(Locale.ROOT);
        return type.startsWith("audio/") || type.startsWith("image/")
                || type.startsWith("video/");
    }

    private static WebResourceResponse response(File file, String contentType, String state)
            throws Exception {
        Map<String, String> headers = new HashMap<>();
        headers.put("Cache-Control", "no-store");
        headers.put("X-Media-Cache", state);
        return new WebResourceResponse(contentType, null, 200, "OK", headers,
                new BufferedInputStream(new FileInputStream(file)));
    }

    private static String readContentType(File meta) {
        if (!meta.isFile() || meta.length() > 16 * 1024) return null;
        try (InputStream input = new FileInputStream(meta)) {
            byte[] bytes = new byte[(int) meta.length()];
            int offset = 0;
            while (offset < bytes.length) {
                int count = input.read(bytes, offset, bytes.length - offset);
                if (count < 0) break;
                offset += count;
            }
            return new JSONObject(new String(bytes, 0, offset,
                    java.nio.charset.StandardCharsets.UTF_8)).getString("contentType");
        } catch (Exception e) {
            return null;
        }
    }

    private static void touch(File... files) {
        long now = System.currentTimeMillis();
        for (File file : files) file.setLastModified(now);
    }

    private static void replace(File source, File destination) throws Exception {
        if (destination.exists() && !destination.delete()) throw new java.io.IOException("delete");
        if (!source.renameTo(destination)) throw new java.io.IOException("rename");
    }

    private static boolean hasHeader(Map<String, String> headers, String name) {
        if (headers == null) return false;
        for (String key : headers.keySet()) if (name.equalsIgnoreCase(key)) return true;
        return false;
    }

    private static void copyHeader(Map<String, String> headers, Request.Builder builder,
                                   String name) {
        if (headers == null) return;
        for (Map.Entry<String, String> header : headers.entrySet()) {
            if (name.equalsIgnoreCase(header.getKey()) && header.getValue() != null) {
                builder.header(name, header.getValue());
                return;
            }
        }
    }

    private static String sha256(String value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(value.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder(bytes.length * 2);
            for (byte item : bytes) result.append(String.format(Locale.ROOT, "%02x", item));
            return result.toString();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }
}
