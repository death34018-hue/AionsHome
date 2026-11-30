package com.aion.chat.miband;

import android.content.Context;
import android.content.ContextWrapper;
import android.content.SharedPreferences;

import org.junit.Test;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Proxy;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

import static org.junit.Assert.*;

public class MiBandReconnectTest {
    @Test public void serviceRestartAllowsReconnectButPreservesUserDisconnect() throws Exception {
        MiBandRuntime runtime = runtime();
        try {
            runtime.connectSaved();
            drain(runtime);
            assertEquals("waiting_reconnect", runtime.status().state);
            runtime.releaseForServiceStop();
            drain(runtime);
            runtime.autoConnect();
            drain(runtime);
            assertEquals("waiting_reconnect", runtime.status().state);

            runtime.disconnect();
            drain(runtime);
            runtime.releaseForServiceStop();
            drain(runtime);
            runtime.autoConnect();
            drain(runtime);
            assertEquals("disconnected", runtime.status().state);
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void selectingReplacementReleasesTheOldAuthenticatedSession() throws Exception {
        MiBandRuntime runtime = runtime();
        try {
            Field sessionField = MiBandRuntime.class.getDeclaredField("session");
            sessionField.setAccessible(true);
            Object session = sessionField.get(runtime);
            for (String name : new String[]{"connected", "authenticated"}) {
                Field flag = MiBandGattSession.class.getDeclaredField(name);
                flag.setAccessible(true);
                flag.setBoolean(session, true);
            }
            runtime.saveSelectedDevice("AA:BB:CC:DD:EE:FF", "old band", "",
                    MiBandPreferences.Settings.defaults());
            drain(runtime);
            assertTrue("Saving the same device must retain its connection", runtime.status().authenticated);

            runtime.saveSelectedDevice("11:22:33:44:55:66", "new band", "",
                    MiBandPreferences.Settings.defaults());
            drain(runtime);
            assertEquals("11:22:**:**:55:66", runtime.savedDeviceMaskedAddress());
            assertFalse("The old band's session must not masquerade as the replacement",
                    runtime.status().connected);
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void autoConnectRespectsCooldownAndReportsRemainingDelay() throws Exception {
        Map<String, Object> values = new HashMap<>();
        AtomicLong now = new AtomicLong(1_000_000L);
        MiBandRuntime runtime = runtime(values, now);
        try {
            runtime.connectSaved();
            drain(runtime);
            assertEquals("waiting_reconnect", runtime.status().state);
            assertEquals(5_000L, runtime.nextReconnectDelayMillis());

            assertFalse(runtime.autoConnect());
            assertEquals(1, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));

            now.addAndGet(5_000L);
            assertEquals(0L, runtime.nextReconnectDelayMillis());
            assertTrue(runtime.autoConnect());
            drain(runtime);
            assertEquals(2, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));
            assertEquals(15_000L, runtime.nextReconnectDelayMillis());
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void concurrentDisconnectAndOperationFailureCountOnce() throws Exception {
        Map<String, Object> values = new HashMap<>();
        AtomicLong now = new AtomicLong(2_000_000L);
        MiBandRuntime runtime = runtime(values, now);
        try {
            runtime.onDisconnected("蓝牙连接超时断开 (status=8)");
            assertEquals(1, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));

            runtime.vibrate("single");
            drain(runtime);
            assertEquals(1, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void outageExceedingSixHoursEscalatesReconnectToOneHour() throws Exception {
        Map<String, Object> values = new HashMap<>();
        AtomicLong now = new AtomicLong(10_000_000L);
        MiBandRuntime runtime = runtime(values, now);
        try {
            runtime.connectSaved();
            drain(runtime);
            long firstDisconnectedAt = ((Number) values.get(MiBandPreferences.KEY_DISCONNECTED_SINCE)).longValue();
            assertEquals(10_000_000L, firstDisconnectedAt);

            now.addAndGet(MiBandSyncSchedule.LONG_OUTAGE_THRESHOLD_MILLIS);
            assertTrue(runtime.autoConnect());
            drain(runtime);
            assertEquals(MiBandSyncSchedule.LONG_OUTAGE_RECONNECT_DELAY_MILLIS,
                    runtime.nextReconnectDelayMillis());
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void screenWakeOnlyTriggersAfterLongOffAndPreservesOutageClock() throws Exception {
        Map<String, Object> values = new HashMap<>();
        AtomicLong now = new AtomicLong(20_000_000L);
        MiBandRuntime runtime = runtime(values, now);
        try {
            runtime.connectSaved();
            drain(runtime);
            long initialSince = ((Number) values.get(MiBandPreferences.KEY_DISCONNECTED_SINCE)).longValue();

            assertFalse(runtime.nudgeReconnectOnScreenWake(5L * 60_000L));
            assertEquals(1, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));

            now.addAndGet(60_000L);
            assertTrue(runtime.nudgeReconnectOnScreenWake(15L * 60_000L));
            drain(runtime);
            assertEquals(2, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));
            assertEquals(initialSince,
                    ((Number) values.get(MiBandPreferences.KEY_DISCONNECTED_SINCE)).longValue());
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void pageNudgeRespectsRateLimitAndManualDisconnect() throws Exception {
        Map<String, Object> values = new HashMap<>();
        AtomicLong now = new AtomicLong(30_000_000L);
        MiBandRuntime runtime = runtime(values, now);
        try {
            runtime.connectSaved();
            drain(runtime);

            now.addAndGet(10_000L);
            assertFalse(runtime.nudgeReconnectFromPage());

            now.addAndGet(55_000L);
            assertTrue(runtime.nudgeReconnectFromPage());
            drain(runtime);
            assertEquals(2, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));

            runtime.disconnect();
            drain(runtime);
            now.addAndGet(120_000L);
            assertFalse(runtime.nudgeReconnectFromPage());
        } finally {
            runtime.shutdown();
        }
    }

    @Test public void halfOpenSessionClosesAfterTwoBleErrorsButUploadErrorsKeepSession() throws Exception {
        Map<String, Object> values = new HashMap<>();
        AtomicLong now = new AtomicLong(40_000_000L);
        MiBandRuntime runtime = runtime(values, now);
        try {
            setSessionFlags(runtime, true, true);

            // Network upload failure should not close or increment BLE errors.
            runtime.setSampleSink((deviceName, samples) -> {
                throw new IllegalStateException("offline");
            });
            runtime.vibrate("single");
            drain(runtime);
            assertEquals("error", runtime.status().state);
            assertTrue(runtime.status().connected);

            // Second BLE error while connected closes half-open session and enters waiting_reconnect.
            runtime.vibrate("single");
            drain(runtime);
            assertFalse(runtime.status().connected);
            assertEquals("waiting_reconnect", runtime.status().state);
            assertEquals(1, values.get(MiBandPreferences.KEY_RECONNECT_FAILURES));
        } finally {
            runtime.shutdown();
        }
    }

    private static void setSessionFlags(MiBandRuntime runtime, boolean connected, boolean authenticated)
            throws Exception {
        Field sessionField = MiBandRuntime.class.getDeclaredField("session");
        sessionField.setAccessible(true);
        Object session = sessionField.get(runtime);
        Field connectedField = MiBandGattSession.class.getDeclaredField("connected");
        connectedField.setAccessible(true);
        connectedField.setBoolean(session, connected);
        Field authenticatedField = MiBandGattSession.class.getDeclaredField("authenticated");
        authenticatedField.setAccessible(true);
        authenticatedField.setBoolean(session, authenticated);
    }

    private static void drain(MiBandRuntime runtime) throws Exception {
        Field field = MiBandRuntime.class.getDeclaredField("operationExecutor");
        field.setAccessible(true);
        ((ExecutorService) field.get(runtime)).submit(() -> {}).get(2, TimeUnit.SECONDS);
    }

    private static MiBandRuntime runtime() throws Exception {
        return runtime(new HashMap<>(), null);
    }

    private static MiBandRuntime runtime(Map<String, Object> values, AtomicLong clockMillis) throws Exception {
        values.putIfAbsent(MiBandPreferences.KEY_ADDRESS, "AA:BB:CC:DD:EE:FF");
        values.putIfAbsent(MiBandPreferences.KEY_AUTH, "00000000000000000000000000000000");
        SharedPreferences.Editor editor = (SharedPreferences.Editor) Proxy.newProxyInstance(
                SharedPreferences.Editor.class.getClassLoader(),
                new Class<?>[]{SharedPreferences.Editor.class}, (proxy, method, args) -> {
                    if (method.getName().startsWith("put")) values.put((String) args[0], args[1]);
                    if (method.getName().equals("remove")) values.remove(args[0]);
                    if (method.getName().equals("apply")) return null;
                    if (method.getName().equals("commit")) return true;
                    return proxy;
                });
        SharedPreferences preferences = (SharedPreferences) Proxy.newProxyInstance(
                SharedPreferences.class.getClassLoader(), new Class<?>[]{SharedPreferences.class},
                (proxy, method, args) -> {
                    if (method.getName().equals("edit")) return editor;
                    if (method.getName().startsWith("get")) return values.getOrDefault(args[0], args[1]);
                    throw new UnsupportedOperationException(method.getName());
                });
        Context context = new ContextWrapper(null) {
            @Override public Context getApplicationContext() { return this; }
            @Override public SharedPreferences getSharedPreferences(String name, int mode) { return preferences; }
            @Override public Object getSystemService(String name) { return null; }
        };
        Constructor<MiBandRuntime> constructor = MiBandRuntime.class.getDeclaredConstructor(Context.class);
        constructor.setAccessible(true);
        MiBandRuntime instance = constructor.newInstance(context);
        if (clockMillis != null) {
            instance.setClockForTest(clockMillis::get);
        }
        return instance;
    }
}
