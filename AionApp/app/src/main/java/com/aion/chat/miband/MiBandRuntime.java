package com.aion.chat.miband;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import java.util.Calendar;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

public final class MiBandRuntime implements MiBandGattSession.Listener {
    public interface Listener {
        void onStatus(MiBandStatus status);
        void onSamples(List<MiBandProtocol.ActivitySample> samples);
    }

    public interface SampleSink {
        void upload(String deviceName, List<MiBandProtocol.ActivitySample> samples) throws Exception;
    }

    public interface Completion { void onComplete(boolean success); }

    interface Clock { long nowMillis(); }

    private interface Operation { void run() throws Exception; }

    private static final class UploadException extends Exception {
        UploadException(Throwable cause) { super(cause.getMessage(), cause); }
    }

    private static final class LocalGuardException extends IllegalStateException {
        LocalGuardException(String message) { super(message); }
    }

    private static final String TAG = "AionMiBand";
    private static final int MAX_CONSECUTIVE_BLE_ERRORS = 2;

    private static volatile MiBandRuntime instance;

    public static MiBandRuntime get(Context context) {
        if (instance == null) {
            synchronized (MiBandRuntime.class) {
                if (instance == null) instance = new MiBandRuntime(context.getApplicationContext());
            }
        }
        return instance;
    }

    private final SharedPreferences preferences;
    private final ExecutorService operationExecutor = Executors.newSingleThreadExecutor(r -> {
        Thread thread = new Thread(r, "AionMiBandBle");
        thread.setDaemon(false);
        return thread;
    });
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final CopyOnWriteArrayList<Listener> listeners = new CopyOnWriteArrayList<>();
    private final MiBandGattSession session;
    private final AtomicBoolean connectionQueued = new AtomicBoolean(false);
    private final Object reconnectLock = new Object();
    private volatile Clock clock = System::currentTimeMillis;
    private volatile SampleSink sampleSink;
    private volatile boolean manualDisconnect;
    private volatile int reconnectFailures;
    private volatile int consecutiveBleErrors;
    private volatile long lastConnectAttemptAt;
    private long disconnectedSinceMillis;
    private boolean reconnectScheduled;
    private volatile String state = "idle";
    private volatile String error = "";
    private volatile boolean syncing;
    private volatile int battery = -1;
    private volatile int latestHeartRate;
    private volatile long latestHeartRateAt;
    private volatile long lastSyncAt;
    private volatile long nextSyncAt;
    private volatile List<MiBandProtocol.ActivitySample> lastSamples = Collections.emptyList();
    private final Runnable reconnectRunnable = this::autoConnect;

    private MiBandRuntime(Context context) {
        preferences = context.getSharedPreferences(MiBandPreferences.PREFS_NAME, Context.MODE_PRIVATE);
        session = new MiBandGattSession(context, this);
        reconnectFailures = preferences.getInt(MiBandPreferences.KEY_RECONNECT_FAILURES, 0);
        disconnectedSinceMillis = preferences.getLong(MiBandPreferences.KEY_DISCONNECTED_SINCE, 0L);
    }

    void setClockForTest(Clock testClock) {
        clock = testClock == null ? System::currentTimeMillis : testClock;
    }

    public void addListener(Listener listener) {
        if (listener == null) return;
        listeners.addIfAbsent(listener);
        listener.onStatus(status());
        if (!lastSamples.isEmpty()) listener.onSamples(lastSamples);
    }

    public void removeListener(Listener listener) { listeners.remove(listener); }
    public void setSampleSink(SampleSink sink) { sampleSink = sink; }

    public void saveConfig(String address, String name, String keyHex,
                           MiBandPreferences.Settings settings) {
        String normalizedAddress = address == null ? "" : address.trim().toUpperCase(Locale.US);
        if (!normalizedAddress.matches("(?i)^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")) {
            throw new IllegalArgumentException("蓝牙地址格式不正确");
        }
        MiBandPreferences.decodeAuthKey(keyHex);
        boolean connectionChanged = !normalizedAddress.equalsIgnoreCase(
                preferences.getString(MiBandPreferences.KEY_ADDRESS, ""))
                || !keyHex.trim().equalsIgnoreCase(
                preferences.getString(MiBandPreferences.KEY_AUTH, ""));
        preferences.edit()
                .putString(MiBandPreferences.KEY_ADDRESS, normalizedAddress)
                .putString(MiBandPreferences.KEY_NAME, name == null ? "" : name.trim())
                .putString(MiBandPreferences.KEY_AUTH, keyHex.trim().toLowerCase(Locale.US))
                .putInt(MiBandPreferences.KEY_DAY_INTERVAL, settings.dayIntervalMinutes)
                .putInt(MiBandPreferences.KEY_NIGHT_START, settings.nightStartMinute)
                .putInt(MiBandPreferences.KEY_NIGHT_END, settings.nightEndMinute)
                .putInt(MiBandPreferences.KEY_NIGHT_INTERVAL, settings.nightIntervalMinutes)
                .apply();
        if (connectionChanged && (session.isConnected() || connectionQueued.get())) manualReconnect();
        publish();
    }

    public void saveSelectedDevice(String address, String name, String keyHex,
                                   MiBandPreferences.Settings settings) {
        String effectiveKey = keyHex == null ? "" : keyHex.trim();
        if (effectiveKey.isEmpty()) {
            effectiveKey = preferences.getString(MiBandPreferences.KEY_AUTH, "");
        }
        saveConfig(address, name, effectiveKey, settings);
    }

    public MiBandPreferences.Settings settings() {
        MiBandPreferences.Settings defaults = MiBandPreferences.Settings.defaults();
        try {
            return new MiBandPreferences.Settings(
                    preferences.getInt(MiBandPreferences.KEY_DAY_INTERVAL, defaults.dayIntervalMinutes),
                    preferences.getInt(MiBandPreferences.KEY_NIGHT_START, defaults.nightStartMinute),
                    preferences.getInt(MiBandPreferences.KEY_NIGHT_END, defaults.nightEndMinute),
                    preferences.getInt(MiBandPreferences.KEY_NIGHT_INTERVAL, defaults.nightIntervalMinutes));
        } catch (IllegalArgumentException ignored) {
            return defaults;
        }
    }

    public void updateSchedule(MiBandPreferences.Settings settings) {
        preferences.edit()
                .putInt(MiBandPreferences.KEY_DAY_INTERVAL, settings.dayIntervalMinutes)
                .putInt(MiBandPreferences.KEY_NIGHT_START, settings.nightStartMinute)
                .putInt(MiBandPreferences.KEY_NIGHT_END, settings.nightEndMinute)
                .putInt(MiBandPreferences.KEY_NIGHT_INTERVAL, settings.nightIntervalMinutes)
                .apply();
        updateNextSyncAt();
        publish();
    }

    public String savedDeviceName() {
        return preferences.getString(MiBandPreferences.KEY_NAME, "");
    }

    public String savedDeviceMaskedAddress() {
        return MiBandPreferences.maskAddress(preferences.getString(MiBandPreferences.KEY_ADDRESS, ""));
    }

    public boolean authKeyConfigured() {
        String key = preferences.getString(MiBandPreferences.KEY_AUTH, "");
        return key != null && key.matches("(?i)^[0-9a-f]{32}$");
    }

    public void clearSavedDevice() {
        synchronized (reconnectLock) {
            reconnectFailures = 0;
            disconnectedSinceMillis = 0L;
            consecutiveBleErrors = 0;
            reconnectScheduled = false;
            preferences.edit()
                    .remove(MiBandPreferences.KEY_ADDRESS)
                    .remove(MiBandPreferences.KEY_NAME)
                    .remove(MiBandPreferences.KEY_RECONNECT_FAILURES)
                    .remove(MiBandPreferences.KEY_NEXT_RECONNECT_AT)
                    .remove(MiBandPreferences.KEY_DISCONNECTED_SINCE)
                    .apply();
        }
        disconnect();
        publish();
    }

    public boolean hasConfig() {
        String address = preferences.getString(MiBandPreferences.KEY_ADDRESS, "");
        String key = preferences.getString(MiBandPreferences.KEY_AUTH, "");
        return address != null && !address.isEmpty() && key != null && key.matches("(?i)^[0-9a-f]{32}$");
    }

    public boolean isManualDisconnect() {
        return manualDisconnect;
    }

    public long nextReconnectDelayMillis() {
        if (manualDisconnect || !hasConfig() || session.isAuthenticated()) return 0L;
        long nextAllowed = preferences.getLong(MiBandPreferences.KEY_NEXT_RECONNECT_AT, 0L);
        long now = clock.nowMillis();
        return Math.max(0L, nextAllowed - now);
    }

    public void connectSaved() {
        manualDisconnect = false;
        consecutiveBleErrors = 0;
        cancelReconnect(true);
        queueConnect(false);
    }

    public boolean autoConnect() {
        boolean probeByScanFirst;
        synchronized (reconnectLock) {
            if (manualDisconnect || !hasConfig()) return false;
            if (session.isAuthenticated() || connectionQueued.get()) return true;
            long now = clock.nowMillis();
            long nextAllowed = preferences.getLong(MiBandPreferences.KEY_NEXT_RECONNECT_AT, 0L);
            if (nextAllowed > now) {
                state = "waiting_reconnect";
                reconnectScheduled = true;
                mainHandler.removeCallbacks(reconnectRunnable);
                mainHandler.postDelayed(reconnectRunnable, Math.max(1_000L, nextAllowed - now));
                publish();
                return false;
            }
            probeByScanFirst = MiBandSyncSchedule.shouldProbeByScanFirst(reconnectFailures);
        }
        return queueConnect(probeByScanFirst);
    }

    public boolean nudgeReconnectOnScreenWake(long screenOffDurationMillis) {
        if (!MiBandSyncSchedule.shouldReconnectOnScreenOn(screenOffDurationMillis)) return false;
        return nudgeReconnect(true, 0L, "screen_wake");
    }

    public boolean nudgeReconnectOnBluetoothOn() {
        return nudgeReconnect(MiBandSyncSchedule.shouldProbeByScanFirst(reconnectFailures), 0L, "bluetooth_on");
    }

    public boolean nudgeReconnectFromPage() {
        return nudgeReconnect(
                MiBandSyncSchedule.shouldProbeByScanFirst(reconnectFailures),
                MiBandSyncSchedule.PAGE_NUDGE_MIN_INTERVAL_MILLIS,
                "health_page");
    }

    private boolean nudgeReconnect(boolean probeByScanFirst, long minIntervalMillis, String source) {
        synchronized (reconnectLock) {
            if (manualDisconnect || !hasConfig() || session.isAuthenticated() || connectionQueued.get()) {
                return false;
            }
            long now = clock.nowMillis();
            if (minIntervalMillis > 0L && !MiBandSyncSchedule.shouldAllowPageNudge(now, lastConnectAttemptAt)) {
                return false;
            }
            mainHandler.removeCallbacks(reconnectRunnable);
            reconnectScheduled = false;
            Log.i(TAG, "nudge reconnect source=" + source + " probeByScanFirst=" + probeByScanFirst);
        }
        return queueConnect(probeByScanFirst);
    }

    private boolean queueConnect(boolean probeByScanFirst) {
        if (session.isAuthenticated()) return true;
        if (!connectionQueued.compareAndSet(false, true)) return true;
        synchronized (reconnectLock) {
            mainHandler.removeCallbacks(reconnectRunnable);
            reconnectScheduled = false;
        }
        lastConnectAttemptAt = clock.nowMillis();
        state = "connecting";
        error = "";
        publish();
        operationExecutor.execute(() -> {
            try {
                String address = preferences.getString(MiBandPreferences.KEY_ADDRESS, "");
                String key = preferences.getString(MiBandPreferences.KEY_AUTH, "");
                if (address == null || address.isEmpty() || key == null || key.isEmpty()) {
                    throw new IllegalStateException("请先在高级设置填写手环地址和密钥");
                }
                session.connect(address, MiBandPreferences.decodeAuthKey(key), 18_000L, probeByScanFirst);
                battery = session.readBattery();
                consecutiveBleErrors = 0;
                synchronized (reconnectLock) {
                    reconnectFailures = 0;
                    disconnectedSinceMillis = 0L;
                    reconnectScheduled = false;
                    preferences.edit()
                            .putInt(MiBandPreferences.KEY_RECONNECT_FAILURES, 0)
                            .putLong(MiBandPreferences.KEY_NEXT_RECONNECT_AT, 0L)
                            .remove(MiBandPreferences.KEY_DISCONNECTED_SINCE)
                            .apply();
                }
                state = "ready";
                error = "";
                updateNextSyncAt();
                publish();
                Log.i(TAG, "connected and authenticated, battery=" + battery);
            } catch (Exception failure) {
                session.close();
                String message = safeMessage(failure);
                Log.w(TAG, "connect failed (probe=" + probeByScanFirst + "): " + message);
                state = "disconnected";
                error = message;
                publish();
                scheduleReconnectFromConnectFailure();
            } finally {
                connectionQueued.set(false);
            }
        });
        return true;
    }

    public void manualReconnect() {
        manualDisconnect = false;
        cancelReconnect(true);
        operationExecutor.execute(() -> {
            session.close();
            mainHandler.post(this::connectSaved);
        });
    }

    public void disconnect() {
        manualDisconnect = true;
        cancelReconnect(false);
        releaseConnection();
    }

    public void releaseForServiceStop() {
        // Service recreation must not turn cleanup into a user-requested disconnect.
        cancelReconnect(false);
        releaseConnection();
    }

    private void releaseConnection() {
        operationExecutor.execute(() -> {
            session.close();
            state = "disconnected";
            error = "";
            syncing = false;
            publish();
        });
    }

    public void syncNow() {
        execute("syncing", () -> {
            if (session.isRealtime()) throw new LocalGuardException("请先关闭实时心率，再同步历史数据");
            syncing = true;
            publish();
            long now = System.currentTimeMillis();
            long cursor = preferences.getLong(MiBandPreferences.KEY_ACTIVITY_CURSOR,
                    now - 7L * 24L * 60L * 60L * 1000L);
            boolean fullActivitySynced = preferences.getBoolean(
                    MiBandPreferences.KEY_FULL_ACTIVITY_SYNCED, false);
            long syncStart = MiBandHistoryParser.syncStartMillis(now, cursor, fullActivitySynced);
            Calendar since = Calendar.getInstance();
            since.setTimeInMillis(syncStart);
            List<MiBandProtocol.ActivitySample> activity = session.fetchActivity(since);
            consecutiveBleErrors = 0;
            SampleSink sink = sampleSink;
            if (sink != null && !activity.isEmpty()) {
                try {
                    sink.upload(deviceName(), activity);
                } catch (Exception uploadError) {
                    throw new UploadException(uploadError);
                }
            }
            long nextCursor = MiBandHistoryParser.nextCursor(syncStart, activity);
            preferences.edit()
                    .putLong(MiBandPreferences.KEY_ACTIVITY_CURSOR, nextCursor)
                    .putBoolean(MiBandPreferences.KEY_FULL_ACTIVITY_SYNCED, true)
                    .apply();
            lastSamples = activity;
            lastSyncAt = System.currentTimeMillis();
            state = "ready";
            error = "";
            syncing = false;
            updateNextSyncAt();
            publishSamples(activity);
            publish();
        }, true);
    }

    public void startRealtime() {
        execute("starting_realtime", () -> {
            if (syncing) throw new LocalGuardException("数据同步中，请稍后再开实时心率");
            session.startRealtime();
            state = "realtime";
            error = "";
            publish();
        }, true);
    }

    public void stopRealtime() {
        execute("stopping_realtime", () -> {
            session.stopRealtime();
            state = session.isConnected() ? "ready" : "disconnected";
            error = "";
            publish();
        }, false);
    }

    public void vibrate(String pattern) {
        vibrate(pattern, null);
    }

    public void vibrate(String pattern, Completion completion) {
        execute("vibrating", () -> {
            session.vibrate(pattern);
            state = session.isRealtime() ? "realtime" : "ready";
            error = "";
            publish();
        }, true, completion);
    }

    public void sendNote(String pattern, String senderName, String note, Completion completion) {
        execute("sending_note", () -> {
            session.sendNote(pattern, senderName, note);
            state = session.isRealtime() ? "realtime" : "ready";
            error = "";
            publish();
        }, true, completion);
    }

    public MiBandStatus status() {
        return new MiBandStatus(
                state,
                deviceName(),
                hasConfig(),
                session.isConnected(),
                session.isAuthenticated(),
                session.isRealtime(),
                syncing,
                battery,
                latestHeartRate,
                latestHeartRateAt,
                lastSyncAt,
                nextSyncAt,
                error);
    }

    public void shutdown() {
        manualDisconnect = true;
        cancelReconnect(false);
        session.close();
        operationExecutor.shutdownNow();
    }

    @Override public void onDisconnected(String reason) {
        String message = reason == null ? "" : reason;
        Log.w(TAG, "session disconnected: " + message);
        consecutiveBleErrors = 0;
        state = "disconnected";
        error = message;
        publish();
        scheduleReconnectIfIdle();
    }

    @Override public void onHeartRate(int bpm, long measuredAtMillis) {
        latestHeartRate = bpm;
        latestHeartRateAt = measuredAtMillis;
        MiBandProtocol.ActivitySample raw = new MiBandProtocol.ActivitySample(
                measuredAtMillis, 0, 0, 0, bpm, 0, 0, 0, 0, null);
        List<MiBandProtocol.ActivitySample> samples = Collections.singletonList(raw);
        lastSamples = samples;
        operationExecutor.execute(() -> {
            try {
                SampleSink sink = sampleSink;
                if (sink != null) sink.upload(deviceName(), samples);
                publishSamples(samples);
                publish();
            } catch (Exception uploadError) {
                error = "实时心率上传失败: " + safeMessage(uploadError);
                publish();
            }
        });
    }

    private void execute(String stage, Operation operation, boolean reconnectOnFailure) {
        execute(stage, operation, reconnectOnFailure, null);
    }

    private void execute(String stage, Operation operation, boolean reconnectOnFailure,
                         Completion completion) {
        state = stage;
        error = "";
        publish();
        operationExecutor.execute(() -> {
            try {
                operation.run();
                consecutiveBleErrors = 0;
                if (completion != null) completion.onComplete(true);
            } catch (UploadException uploadError) {
                syncing = false;
                Throwable cause = uploadError.getCause();
                String message = cause instanceof Exception
                        ? safeMessage((Exception) cause)
                        : safeMessage(uploadError);
                state = session.isConnected() ? "error" : "disconnected";
                error = message;
                publish();
                if (completion != null) completion.onComplete(false);
            } catch (LocalGuardException | IllegalArgumentException localError) {
                syncing = false;
                state = session.isConnected() ? "error" : "disconnected";
                error = safeMessage(localError);
                publish();
                if (completion != null) completion.onComplete(false);
            } catch (Exception failure) {
                syncing = false;
                boolean bleConnected = session.isConnected();
                if (bleConnected) {
                    consecutiveBleErrors++;
                    Log.w(TAG, "operation failed while connected stage=" + stage
                            + " count=" + consecutiveBleErrors + " err=" + safeMessage(failure));
                    if (reconnectOnFailure && consecutiveBleErrors >= MAX_CONSECUTIVE_BLE_ERRORS) {
                        Log.w(TAG, "closing suspected half-open BLE session after "
                                + consecutiveBleErrors + " consecutive BLE errors");
                        consecutiveBleErrors = 0;
                        session.close();
                        bleConnected = false;
                    }
                }
                state = bleConnected ? "error" : "disconnected";
                error = safeMessage(failure);
                publish();
                if (completion != null) completion.onComplete(false);
                if (reconnectOnFailure && !manualDisconnect && hasConfig() && !bleConnected) {
                    scheduleReconnectIfIdle();
                }
            }
        });
    }

    private void scheduleReconnectFromConnectFailure() {
        synchronized (reconnectLock) {
            if (manualDisconnect || !hasConfig() || session.isAuthenticated()) return;
            scheduleReconnectLocked();
        }
    }

    private void scheduleReconnectIfIdle() {
        synchronized (reconnectLock) {
            if (manualDisconnect || !hasConfig() || connectionQueued.get()
                    || reconnectScheduled || session.isAuthenticated()) {
                return;
            }
            scheduleReconnectLocked();
        }
    }

    private void scheduleReconnectLocked() {
        mainHandler.removeCallbacks(reconnectRunnable);
        long now = clock.nowMillis();
        if (disconnectedSinceMillis <= 0L) {
            disconnectedSinceMillis = now;
        }
        reconnectFailures++;
        long outageMillis = Math.max(0L, now - disconnectedSinceMillis);
        long delay = MiBandSyncSchedule.reconnectDelayMillis(reconnectFailures - 1, outageMillis);
        long nextAllowed = now + delay;
        preferences.edit()
                .putInt(MiBandPreferences.KEY_RECONNECT_FAILURES, reconnectFailures)
                .putLong(MiBandPreferences.KEY_NEXT_RECONNECT_AT, nextAllowed)
                .putLong(MiBandPreferences.KEY_DISCONNECTED_SINCE, disconnectedSinceMillis)
                .apply();
        reconnectScheduled = true;
        state = "waiting_reconnect";
        mainHandler.postDelayed(reconnectRunnable, delay);
        Log.i(TAG, "scheduled reconnect failure=#" + reconnectFailures
                + " outageMin=" + (outageMillis / 60_000L)
                + " nextDelaySec=" + (delay / 1_000L));
        publish();
    }

    private void cancelReconnect(boolean clearDeadline) {
        synchronized (reconnectLock) {
            mainHandler.removeCallbacks(reconnectRunnable);
            reconnectScheduled = false;
            if (clearDeadline) {
                reconnectFailures = 0;
                disconnectedSinceMillis = 0L;
                preferences.edit()
                        .putInt(MiBandPreferences.KEY_RECONNECT_FAILURES, 0)
                        .putLong(MiBandPreferences.KEY_NEXT_RECONNECT_AT, 0L)
                        .remove(MiBandPreferences.KEY_DISCONNECTED_SINCE)
                        .apply();
            }
        }
    }

    private void updateNextSyncAt() {
        long delay = MiBandSyncSchedule.nextDelayMillis(Calendar.getInstance(), settings());
        nextSyncAt = delay < 0 ? 0L : System.currentTimeMillis() + delay;
    }

    private String deviceName() {
        String value = preferences.getString(MiBandPreferences.KEY_NAME, "");
        return value == null || value.isEmpty() ? "Xiaomi Smart Band 7" : value;
    }

    private void publish() {
        MiBandStatus snapshot = status();
        mainHandler.post(() -> {
            for (Listener listener : listeners) listener.onStatus(snapshot);
        });
    }

    private void publishSamples(List<MiBandProtocol.ActivitySample> samples) {
        List<MiBandProtocol.ActivitySample> snapshot = new java.util.ArrayList<>(samples);
        mainHandler.post(() -> {
            for (Listener listener : listeners) listener.onSamples(snapshot);
        });
    }

    private static String safeMessage(Exception error) {
        String message = error.getMessage();
        return message == null || message.trim().isEmpty() ? error.getClass().getSimpleName() : message;
    }
}
