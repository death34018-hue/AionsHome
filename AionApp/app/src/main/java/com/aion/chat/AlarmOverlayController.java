package com.aion.chat;

import android.content.Context;
import android.content.res.AssetFileDescriptor;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.media.audiofx.LoudnessEnhancer;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.TextUtils;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.File;
import java.io.FileInputStream;
import java.util.HashMap;
import java.util.Map;

/** Centered transparent frosted-glass alarm card with reliable background looping playback. */
final class AlarmOverlayController {
    static final String DEFAULT_AUDIO_PATH = "/public/alarm_default.mp3";
    static final String DEFAULT_ASSET_AUDIO = "public/alarm_default.mp3";
    static final String FALLBACK_ASSET_AUDIO = "public/ringbell.mp3";
    static final String DEFAULT_VOICE_TEXT = "小鬣狗，闹铃响了，快起来看看，别耽误事儿了。";
    private static final long LOOP_GAP_MS = 1_500L;
    private static final long MAX_RING_MS = 120_000L;
    private static final long REMOTE_LOAD_TIMEOUT_MS = 3_500L;
    private static final String TAG = "AionAlarm";

    interface Listener {
        void onStateChanged();
        void onDismissed(String alarmId);
    }

    static final class AlarmPayload {
        final String id;
        final String content;
        final String triggerAt;
        final String speakerName;
        final String voiceText;
        final String audioUrl;

        AlarmPayload(String id, String content, String triggerAt,
                String speakerName, String voiceText, String audioUrl) {
            this.id = id == null ? "" : id.trim();
            this.content = content == null || content.trim().isEmpty() ? "日程提醒" : content.trim();
            this.triggerAt = triggerAt == null ? "" : triggerAt.replace('T', ' ').trim();
            this.speakerName = speakerName == null || speakerName.trim().isEmpty() ? "日程提醒" : speakerName.trim();
            this.voiceText = voiceText == null || voiceText.trim().isEmpty() ? DEFAULT_VOICE_TEXT : voiceText.trim();
            this.audioUrl = audioUrl == null ? "" : audioUrl.trim();
        }
    }

    private final Context context;
    private final WindowManager windowManager;
    private final Handler handler;
    private final AudioManager audioManager;
    private final Listener listener;

    private View overlayView;
    private MediaPlayer player;
    private LoudnessEnhancer enhancer;
    private AudioFocusRequest focusRequest;
    private int activeAudioUsage = AudioAttributes.USAGE_MEDIA;

    private AlarmPayload activeAlarm;
    private boolean ringing;
    private int playbackGeneration;
    private Runnable replayTask;
    private Runnable maxRingTask;
    private Runnable remoteFallbackTask;

    AlarmOverlayController(Context context, Handler handler, Listener listener) {
        this.context = context.getApplicationContext();
        this.windowManager = (WindowManager) this.context.getSystemService(Context.WINDOW_SERVICE);
        this.audioManager = (AudioManager) this.context.getSystemService(Context.AUDIO_SERVICE);
        this.handler = handler;
        this.listener = listener;
    }

    /** Returns null when the bundled default alarm asset should be played directly. */
    static String resolveAudioUrl(String baseUrl, String audioUrl) {
        String raw = audioUrl == null ? "" : audioUrl.trim();
        if (raw.isEmpty() || DEFAULT_AUDIO_PATH.equals(raw) || raw.endsWith(DEFAULT_AUDIO_PATH)) {
            return null;
        }
        return TtsAudioUrlResolver.resolve(baseUrl, raw);
    }

    static boolean shouldDismiss(String activeAlarmId, String dismissedId) {
        if (activeAlarmId == null || activeAlarmId.trim().isEmpty()) return false;
        if (dismissedId == null || dismissedId.trim().isEmpty()) return false;
        return activeAlarmId.trim().equals(dismissedId.trim());
    }

    /** Route through media when audible so a 0 alarm volume never silently mutes the popup. */
    static int selectAudioUsage(int musicVolume, int alarmVolume) {
        return musicVolume > 0 ? AudioAttributes.USAGE_MEDIA : AudioAttributes.USAGE_ALARM;
    }

    /** Compute a safe audible alarm stream level only when both media and alarm are muted. */
    static int computeFallbackAlarmVolume(int musicVolume, int alarmVolume, int maxAlarmVolume) {
        if (musicVolume <= 0 && alarmVolume <= 0 && maxAlarmVolume > 0) {
            return Math.max(1, Math.round(maxAlarmVolume * 0.4f));
        }
        return 0;
    }

    boolean isRinging() {
        return ringing;
    }

    boolean isOverlayShowing() {
        return overlayView != null && overlayView.isAttachedToWindow();
    }

    String getActiveAlarmId() {
        return activeAlarm == null ? "" : activeAlarm.id;
    }

    void show(AlarmPayload payload, String baseUrl) {
        if (payload == null) return;
        dismissInternal(false, false);
        activeAlarm = payload;
        ringing = true;
        if (Settings.canDrawOverlays(context) && windowManager != null) {
            attachOverlay(payload);
        }
        startAudioLoop(resolveAudioUrl(baseUrl, payload.audioUrl));
        if (listener != null) listener.onStateChanged();
    }

    void dismissFromUser() {
        String id = getActiveAlarmId();
        dismissInternal(true, true);
        if (listener != null) {
            listener.onDismissed(id);
            listener.onStateChanged();
        }
    }

    void dismissIfMatches(String alarmId) {
        if (activeAlarm != null && shouldDismiss(activeAlarm.id, alarmId)) {
            dismissInternal(true, true);
            if (listener != null) listener.onStateChanged();
        }
    }

    void destroy() {
        dismissInternal(true, true);
    }

    private void dismissInternal(boolean clearActive, boolean stopOverlay) {
        playbackGeneration++;
        cancelTimers();
        releasePlayer();
        releaseAudioFocus();
        if (stopOverlay) removeOverlay();
        ringing = false;
        if (clearActive) activeAlarm = null;
    }

    private void attachOverlay(AlarmPayload payload) {
        removeOverlay();
        int screenWidth = context.getResources().getDisplayMetrics().widthPixels;
        int cardWidth = Math.min(dp(332), screenWidth - dp(36));

        LinearLayout card = new LinearLayout(context);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(22), dp(20), dp(22), dp(20));
        // Pure neutral translucent glass (zero blue/purple tint, no elevation shadow silhouette).
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.argb(40, 255, 255, 255));
        bg.setCornerRadius(dp(24));
        bg.setStroke(dp(1), Color.argb(150, 255, 255, 255));
        card.setBackground(bg);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            card.setElevation(0f);
        }

        LinearLayout header = new LinearLayout(context);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);

        TextView icon = new TextView(context);
        icon.setText("⏰");
        icon.setTextSize(18);
        header.addView(icon);

        TextView badge = new TextView(context);
        badge.setText(payload.speakerName);
        badge.setTextSize(12);
        badge.setTextColor(Color.WHITE);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        badge.setPadding(dp(10), dp(3), dp(10), dp(3));
        applyTextShadow(badge);
        GradientDrawable badgeBg = new GradientDrawable();
        badgeBg.setColor(Color.argb(52, 255, 255, 255));
        badgeBg.setCornerRadius(dp(999));
        badgeBg.setStroke(dp(1), Color.argb(130, 255, 255, 255));
        badge.setBackground(badgeBg);
        LinearLayout.LayoutParams badgeLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        badgeLp.leftMargin = dp(8);
        header.addView(badge, badgeLp);

        if (!payload.triggerAt.isEmpty()) {
            TextView time = new TextView(context);
            time.setText(payload.triggerAt);
            time.setTextSize(12);
            time.setTextColor(Color.argb(240, 255, 255, 255));
            time.setGravity(Gravity.END);
            applyTextShadow(time);
            LinearLayout.LayoutParams timeLp = new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            timeLp.leftMargin = dp(8);
            header.addView(time, timeLp);
        }
        card.addView(header, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        TextView content = new TextView(context);
        content.setText(payload.content);
        content.setTextSize(19);
        content.setTextColor(Color.WHITE);
        content.setTypeface(Typeface.DEFAULT_BOLD);
        content.setGravity(Gravity.CENTER);
        content.setMaxLines(3);
        content.setEllipsize(TextUtils.TruncateAt.END);
        applyTextShadow(content);
        LinearLayout.LayoutParams contentLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        contentLp.topMargin = dp(14);
        card.addView(content, contentLp);

        TextView voice = new TextView(context);
        voice.setText(payload.voiceText);
        voice.setTextSize(14);
        voice.setTextColor(Color.argb(245, 255, 255, 255));
        voice.setGravity(Gravity.CENTER);
        voice.setLineSpacing(dp(3), 1f);
        voice.setPadding(dp(12), dp(10), dp(12), dp(10));
        applyTextShadow(voice);
        GradientDrawable voiceBg = new GradientDrawable();
        voiceBg.setColor(Color.argb(48, 0, 0, 0));
        voiceBg.setCornerRadius(dp(14));
        voice.setBackground(voiceBg);
        LinearLayout.LayoutParams voiceLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        voiceLp.topMargin = dp(10);
        card.addView(voice, voiceLp);

        TextView confirm = new TextView(context);
        confirm.setText("确认");
        confirm.setTextSize(16);
        confirm.setTextColor(Color.WHITE);
        confirm.setTypeface(Typeface.DEFAULT_BOLD);
        confirm.setGravity(Gravity.CENTER);
        confirm.setPadding(dp(16), dp(12), dp(16), dp(12));
        applyTextShadow(confirm);
        GradientDrawable btnBg = new GradientDrawable();
        btnBg.setColor(Color.argb(78, 255, 255, 255));
        btnBg.setCornerRadius(dp(14));
        btnBg.setStroke(dp(1), Color.argb(190, 255, 255, 255));
        confirm.setBackground(btnBg);
        confirm.setOnClickListener(v -> dismissFromUser());
        LinearLayout.LayoutParams confirmLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        confirmLp.topMargin = dp(16);
        card.addView(confirm, confirmLp);

        int type = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                : WindowManager.LayoutParams.TYPE_PHONE;
        int flags = WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                | WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL
                | WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            flags |= WindowManager.LayoutParams.FLAG_BLUR_BEHIND;
        }
        WindowManager.LayoutParams params = new WindowManager.LayoutParams(
                cardWidth,
                WindowManager.LayoutParams.WRAP_CONTENT,
                type,
                flags,
                PixelFormat.TRANSLUCENT);
        params.gravity = Gravity.CENTER;
        params.x = 0;
        params.y = 0;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            params.setBlurBehindRadius(dp(16));
        }
        try {
            windowManager.addView(card, params);
            overlayView = card;
        } catch (RuntimeException error) {
            Log.e(TAG, "Unable to attach alarm overlay", error);
            overlayView = null;
        }
    }

    private void applyTextShadow(TextView view) {
        view.setShadowLayer(dp(6), 0f, Math.max(1f, dp(1)), Color.argb(205, 0, 0, 0));
    }

    private void removeOverlay() {
        View view = overlayView;
        overlayView = null;
        if (view != null && windowManager != null) {
            try {
                windowManager.removeView(view);
            } catch (Exception ignored) {
            }
        }
    }

    private void startAudioLoop(String remoteUrl) {
        final int gen = ++playbackGeneration;
        resolveAndPrepareAudioStream();
        requestAudioFocus();
        playOnce(remoteUrl, gen, true);
        maxRingTask = () -> {
            if (gen != playbackGeneration) return;
            Log.i(TAG, "Alarm reached max ring duration; stopping audio");
            releasePlayer();
            releaseAudioFocus();
            ringing = false;
            if (listener != null) listener.onStateChanged();
        };
        handler.postDelayed(maxRingTask, MAX_RING_MS);
    }

    private void resolveAndPrepareAudioStream() {
        if (audioManager == null) {
            activeAudioUsage = AudioAttributes.USAGE_MEDIA;
            return;
        }
        int musicVol = audioManager.getStreamVolume(AudioManager.STREAM_MUSIC);
        int alarmVol = audioManager.getStreamVolume(AudioManager.STREAM_ALARM);
        activeAudioUsage = selectAudioUsage(musicVol, alarmVol);
        if (activeAudioUsage == AudioAttributes.USAGE_ALARM) {
            int maxAlarm = audioManager.getStreamMaxVolume(AudioManager.STREAM_ALARM);
            int fallbackVol = computeFallbackAlarmVolume(musicVol, alarmVol, maxAlarm);
            if (fallbackVol > 0) {
                try {
                    audioManager.setStreamVolume(AudioManager.STREAM_ALARM, fallbackVol, 0);
                } catch (RuntimeException error) {
                    Log.w(TAG, "Unable to raise zero alarm volume", error);
                }
            }
        }
        Log.i(TAG, "Alarm audio route usage=" + activeAudioUsage
                + " musicVol=" + musicVol + " alarmVol=" + alarmVol);
    }

    private void playOnce(String remoteUrl, int gen, boolean allowRemote) {
        if (gen != playbackGeneration || !ringing) return;
        releasePlayer();
        if (allowRemote && remoteUrl != null) {
            final boolean[] fellBack = {false};
            remoteFallbackTask = () -> {
                if (gen != playbackGeneration || !ringing || fellBack[0]) return;
                Log.w(TAG, "Remote alarm audio timed out, falling back to default asset");
                fellBack[0] = true;
                playAsset(DEFAULT_ASSET_AUDIO, gen, null);
            };
            handler.postDelayed(remoteFallbackTask, REMOTE_LOAD_TIMEOUT_MS);
            Map<String, String> headers = audioHeaders(remoteUrl);
            MediaCacheStore.shared(context).loadAudio(remoteUrl, headers, false, cached -> handler.post(() -> {
                if (gen != playbackGeneration || !ringing || fellBack[0]) return;
                prepareRemoteOrCached(remoteUrl, headers, cached, gen, fellBack);
            }));
            return;
        }
        playAsset(DEFAULT_ASSET_AUDIO, gen, remoteUrl);
    }

    private void prepareRemoteOrCached(
            String remoteUrl,
            Map<String, String> headers,
            File cached,
            int gen,
            boolean[] fellBack) {
        if (gen != playbackGeneration || !ringing || fellBack[0]) return;
        MediaPlayer mp = new MediaPlayer();
        player = mp;
        try {
            configurePlayer(mp);
            if (cached != null && cached.isFile()) {
                try (FileInputStream input = new FileInputStream(cached)) {
                    mp.setDataSource(input.getFD());
                }
            } else {
                mp.setDataSource(context, Uri.parse(remoteUrl), headers);
            }
            mp.setOnPreparedListener(prepared -> {
                if (player != prepared || gen != playbackGeneration || !ringing || fellBack[0]) return;
                cancelRemoteFallback();
                try {
                    enhancer = PlaybackLoudness.attach(context, prepared);
                    prepared.start();
                } catch (RuntimeException error) {
                    Log.w(TAG, "Custom alarm audio start failed", error);
                    fellBack[0] = true;
                    playAsset(DEFAULT_ASSET_AUDIO, gen, remoteUrl);
                }
            });
            mp.setOnCompletionListener(done -> scheduleReplay(remoteUrl, gen, true));
            mp.setOnErrorListener((failed, what, extra) -> {
                Log.w(TAG, "Custom alarm audio error " + what + "/" + extra);
                cancelRemoteFallback();
                if (gen == playbackGeneration && ringing && !fellBack[0]) {
                    fellBack[0] = true;
                    playAsset(DEFAULT_ASSET_AUDIO, gen, remoteUrl);
                }
                return true;
            });
            mp.prepareAsync();
        } catch (Exception error) {
            Log.w(TAG, "Custom alarm audio prepare failed", error);
            cancelRemoteFallback();
            if (!fellBack[0]) {
                fellBack[0] = true;
                playAsset(DEFAULT_ASSET_AUDIO, gen, remoteUrl);
            }
        }
    }

    private void playAsset(String assetPath, int gen, String retryRemoteUrl) {
        if (gen != playbackGeneration || !ringing) return;
        cancelRemoteFallback();
        releasePlayer();
        MediaPlayer mp = new MediaPlayer();
        player = mp;
        try (AssetFileDescriptor afd = context.getAssets().openFd(assetPath)) {
            configurePlayer(mp);
            mp.setDataSource(afd.getFileDescriptor(), afd.getStartOffset(), afd.getLength());
            mp.setOnCompletionListener(done -> scheduleReplay(retryRemoteUrl, gen, false));
            mp.setOnErrorListener((failed, what, extra) -> {
                Log.w(TAG, "Asset alarm audio error " + assetPath + " " + what + "/" + extra);
                if (DEFAULT_ASSET_AUDIO.equals(assetPath) && gen == playbackGeneration && ringing) {
                    playAsset(FALLBACK_ASSET_AUDIO, gen, null);
                }
                return true;
            });
            mp.prepare();
            enhancer = PlaybackLoudness.attach(context, mp);
            mp.start();
        } catch (Exception error) {
            Log.e(TAG, "Asset alarm audio failed: " + assetPath, error);
            if (DEFAULT_ASSET_AUDIO.equals(assetPath) && gen == playbackGeneration && ringing) {
                playAsset(FALLBACK_ASSET_AUDIO, gen, null);
            }
        }
    }

    private void configurePlayer(MediaPlayer mp) {
        mp.setAudioAttributes(new AudioAttributes.Builder()
                .setUsage(activeAudioUsage)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build());
        mp.setWakeMode(context, PowerManager.PARTIAL_WAKE_LOCK);
    }

    private void scheduleReplay(String remoteUrl, int gen, boolean allowRemote) {
        if (gen != playbackGeneration || !ringing) return;
        releasePlayer();
        cancelReplayTimer();
        replayTask = () -> {
            if (gen == playbackGeneration && ringing) {
                playOnce(remoteUrl, gen, allowRemote);
            }
        };
        handler.postDelayed(replayTask, LOOP_GAP_MS);
    }

    private Map<String, String> audioHeaders(String url) {
        Map<String, String> headers = new HashMap<>();
        try {
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null && !cookie.isEmpty()) headers.put("Cookie", cookie);
        } catch (Exception ignored) {
        }
        return headers;
    }

    private void requestAudioFocus() {
        if (audioManager == null) return;
        AudioAttributes attrs = new AudioAttributes.Builder()
                .setUsage(activeAudioUsage)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            focusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                    .setAudioAttributes(attrs)
                    .setOnAudioFocusChangeListener(change -> {})
                    .build();
            audioManager.requestAudioFocus(focusRequest);
        } else {
            int streamType = activeAudioUsage == AudioAttributes.USAGE_ALARM
                    ? AudioManager.STREAM_ALARM : AudioManager.STREAM_MUSIC;
            audioManager.requestAudioFocus(null, streamType,
                    AudioManager.AUDIOFOCUS_GAIN_TRANSIENT);
        }
    }

    private void releaseAudioFocus() {
        if (audioManager == null) return;
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && focusRequest != null) {
                audioManager.abandonAudioFocusRequest(focusRequest);
                focusRequest = null;
            } else {
                audioManager.abandonAudioFocus(null);
            }
        } catch (Exception ignored) {
        }
    }

    private void releasePlayer() {
        if (enhancer != null) {
            try { enhancer.release(); } catch (Exception ignored) {}
            enhancer = null;
        }
        MediaPlayer old = player;
        player = null;
        if (old != null) {
            try {
                if (old.isPlaying()) old.stop();
            } catch (Exception ignored) {}
            try { old.release(); } catch (Exception ignored) {}
        }
    }

    private void cancelReplayTimer() {
        if (replayTask != null) {
            handler.removeCallbacks(replayTask);
            replayTask = null;
        }
    }

    private void cancelRemoteFallback() {
        if (remoteFallbackTask != null) {
            handler.removeCallbacks(remoteFallbackTask);
            remoteFallbackTask = null;
        }
    }

    private void cancelTimers() {
        cancelReplayTimer();
        cancelRemoteFallback();
        if (maxRingTask != null) {
            handler.removeCallbacks(maxRingTask);
            maxRingTask = null;
        }
    }

    private int dp(int value) {
        return Math.round(value * context.getResources().getDisplayMetrics().density);
    }
}
