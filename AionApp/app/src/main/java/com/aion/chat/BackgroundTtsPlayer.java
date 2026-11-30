package com.aion.chat;

import android.content.Context;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.media.audiofx.LoudnessEnhancer;
import android.net.Uri;
import android.os.Handler;
import android.os.PowerManager;
import android.util.Log;
import android.webkit.CookieManager;
import org.json.JSONObject;
import java.util.HashMap;
import java.util.Map;
import java.util.Objects;

/** Owns background speech without relying on a running WebView or its callbacks. */
final class BackgroundTtsPlayer {
    interface Timer {
        void postDelayed(Runnable task, long delayMs);
        void removeCallbacks(Runnable task);
    }

    private final Context context;
    private final Handler handler;
    private final Runnable stateChanged;
    private final BackgroundTtsQueue queue = new BackgroundTtsQueue();
    Timer timer;
    long waitTimeoutMs = 60_000L;
    private MediaPlayer player;
    private LoudnessEnhancer enhancer;
    private Runnable prepareTimeout;
    private Runnable waitTimeout;
    private String waitingMessageId;
    private int waitingSeq = -1;
    private Object speechOwner;
    private String speechMessageId;

    BackgroundTtsPlayer(Context context, Handler handler, Runnable stateChanged) {
        this.context = context;
        this.handler = handler;
        this.stateChanged = stateChanged;
        this.timer = handler == null ? null : new Timer() {
            @Override public void postDelayed(Runnable task, long delayMs) { handler.postDelayed(task, delayMs); }
            @Override public void removeCallbacks(Runnable task) { handler.removeCallbacks(task); }
        };
    }

    boolean hasPending() { return queue.hasPending(); }

    void connectionLost() {
        queue.finishPending();
        stateChanged.run();
        playNext();
    }

    void cancelGeneration(JSONObject data) {
        org.json.JSONArray ids = data == null ? null : data.optJSONArray("message_ids");
        if (ids == null) return;
        for (int i = 0; i < ids.length(); i++) {
            if (queue.contains(ids.optString(i))) { stop(); return; }
        }
    }

    void receive(String type, JSONObject data, String baseUrl, boolean autoPlaybackEnabled) {
        if (data == null) return;
        String id = data.optString("msg_id", "");
        if ("tts_cancel".equals(type)) {
            if (queue.cancel(id)) {
                release();
                releaseSpeech();
            }
            stateChanged.run();
            playNext();
            return;
        } else if ("tts_chunk".equals(type)) {
            if (!autoPlaybackEnabled && !data.optBoolean("expressive") && !queue.contains(id)) return;
            String url = TtsAudioUrlResolver.resolve(baseUrl, data.optString("url", ""));
            if (url == null) return;
            queue.offer(id, data.optInt("seq", -1), url);
            Log.i("AionBackgroundTts", "queued msg=" + id + " seq=" + data.optInt("seq"));
        } else if ("tts_done".equals(type)) {
            queue.finish(id);
        }
        stateChanged.run();
        playNext();
    }

    private void playNext() {
        if (context != null) {
            for (String upcoming : queue.upcoming(3)) {
                MediaCacheStore.shared(context).loadAudio(upcoming, audioHeaders(upcoming), true, file -> {});
            }
        }
        if (player != null) return;
        String url = queue.next();
        String messageId = queue.currentMessageId();
        if (!Objects.equals(speechMessageId, messageId)) releaseSpeech();
        if (url == null) {
            if (messageId != null) scheduleWaitTimeout(messageId, queue.currentNextSeq());
            else cancelWaitTimeout();
            stateChanged.run();
            return;
        }
        cancelWaitTimeout();
        if (speechOwner == null) {
            speechOwner = new Object();
            speechMessageId = messageId;
        }
        MediaPlayer current = new MediaPlayer();
        player = current;
        TtsPlaybackCoordinator.shared.request(speechOwner, () -> prepare(current, url));
    }

    private void prepare(MediaPlayer current, String url) {
        Map<String, String> headers = audioHeaders(url);
        MediaCacheStore.shared(context).loadAudio(url, headers, false, cached -> handler.post(() -> {
            if (player != current) return;
            prepareSource(current, url, headers, cached);
        }));
    }

    private Map<String, String> audioHeaders(String url) {
        Map<String, String> headers = new HashMap<>();
        String cookie = CookieManager.getInstance().getCookie(url);
        if (cookie != null && !cookie.isEmpty()) headers.put("Cookie", cookie);
        return headers;
    }

    private void prepareSource(MediaPlayer current, String url, Map<String, String> headers, java.io.File cached) {
        try {
            current.setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build());
            current.setWakeMode(context, PowerManager.PARTIAL_WAKE_LOCK);
            if (cached != null && cached.isFile()) {
                try (java.io.FileInputStream input = new java.io.FileInputStream(cached)) {
                    current.setDataSource(input.getFD());
                }
            } else current.setDataSource(context, Uri.parse(url), headers);
            current.setOnPreparedListener(prepared -> {
                if (player != prepared) return;
                cancelPrepareTimeout();
                try {
                    enhancer = PlaybackLoudness.attach(context, prepared);
                    prepared.start();
                    Log.i("AionBackgroundTts", "playing");
                } catch (RuntimeException error) {
                    Log.w("AionBackgroundTts", "start failed", error);
                    complete(prepared);
                }
            });
            current.setOnCompletionListener(this::complete);
            current.setOnErrorListener((failed, what, extra) -> {
                Log.w("AionBackgroundTts", "playback failed " + what + "/" + extra);
                complete(failed);
                return true;
            });
            prepareTimeout = () -> {
                Log.w("AionBackgroundTts", "audio loading timed out");
                complete(current);
            };
            handler.postDelayed(prepareTimeout, 30_000);
            current.prepareAsync();
        } catch (Exception error) {
            Log.w("AionBackgroundTts", "prepare failed", error);
            complete(current);
        }
    }

    private void complete(MediaPlayer expected) {
        if (player != expected) return;
        release();
        queue.advance();
        Log.i("AionBackgroundTts", "segment finished; pending=" + queue.hasPending());
        stateChanged.run();
        handler.post(this::playNext);
    }

    void stop() {
        cancelWaitTimeout();
        release();
        queue.clear();
        releaseSpeech();
        stateChanged.run();
    }

    private void scheduleWaitTimeout(String messageId, int expectedSeq) {
        if (timer == null || messageId == null || expectedSeq < 0) return;
        if (waitTimeout != null && Objects.equals(waitingMessageId, messageId) && waitingSeq == expectedSeq) {
            return;
        }
        cancelWaitTimeout();
        waitingMessageId = messageId;
        waitingSeq = expectedSeq;
        waitTimeout = () -> {
            waitTimeout = null;
            waitingMessageId = null;
            waitingSeq = -1;
            if (player != null || !Objects.equals(messageId, queue.currentMessageId())
                    || queue.currentNextSeq() != expectedSeq || queue.next() != null) {
                return;
            }
            Log.w("AionBackgroundTts", "timed out waiting for segment msg=" + messageId + " seq=" + expectedSeq);
            queue.cancel(messageId);
            releaseSpeech();
            stateChanged.run();
            playNext();
        };
        timer.postDelayed(waitTimeout, waitTimeoutMs);
    }

    private void cancelWaitTimeout() {
        if (waitTimeout != null && timer != null) timer.removeCallbacks(waitTimeout);
        waitTimeout = null;
        waitingMessageId = null;
        waitingSeq = -1;
    }

    private void cancelPrepareTimeout() {
        if (prepareTimeout != null && handler != null) handler.removeCallbacks(prepareTimeout);
        prepareTimeout = null;
    }

    private void release() {
        cancelPrepareTimeout();
        if (enhancer != null) enhancer.release();
        enhancer = null;
        MediaPlayer released = player;
        player = null;
        if (released != null) {
            released.release();
        }
    }

    private void releaseSpeech() {
        cancelWaitTimeout();
        Object released = speechOwner;
        speechOwner = null;
        speechMessageId = null;
        if (released != null) TtsPlaybackCoordinator.shared.release(released);
    }
}
