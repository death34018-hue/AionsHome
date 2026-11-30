package com.aion.chat.miband;

import java.util.Calendar;

public final class MiBandSyncSchedule {
    public static final long LONG_OUTAGE_THRESHOLD_MILLIS = 6L * 60L * 60L * 1000L;
    public static final long LONG_OUTAGE_RECONNECT_DELAY_MILLIS = 60L * 60L * 1000L;
    public static final long SCREEN_WAKE_MIN_OFF_MILLIS = 15L * 60L * 1000L;
    public static final long PAGE_NUDGE_MIN_INTERVAL_MILLIS = 60_000L;
    public static final int SCAN_PROBE_FAILURE_THRESHOLD = 4;

    private static final long[] RECONNECT_DELAYS = {
            5_000L, 15_000L, 30_000L, 120_000L, 300_000L, 900_000L, 1_800_000L
    };

    private MiBandSyncSchedule() {}

    public static int intervalMinutes(Calendar now, MiBandPreferences.Settings settings) {
        int minute = now.get(Calendar.HOUR_OF_DAY) * 60 + now.get(Calendar.MINUTE);
        return isNight(minute, settings)
                ? settings.nightIntervalMinutes
                : settings.dayIntervalMinutes;
    }

    public static long nextDelayMillis(Calendar now, MiBandPreferences.Settings settings) {
        int interval = intervalMinutes(now, settings);
        if (interval < 0) return -1L;
        long intervalMillis = interval * 60_000L;
        long nextInterval = ((now.getTimeInMillis() / intervalMillis) + 1L) * intervalMillis;
        long nextBoundary = nextWindowBoundaryMillis(now, settings);
        long target = Math.min(nextInterval, nextBoundary);
        return Math.max(1_000L, target - now.getTimeInMillis());
    }

    public static long reconnectDelayMillis(int failureIndex) {
        int index = Math.max(0, Math.min(failureIndex, RECONNECT_DELAYS.length - 1));
        return RECONNECT_DELAYS[index];
    }

    public static long reconnectDelayMillis(int failureIndex, long disconnectedDurationMillis) {
        if (disconnectedDurationMillis >= LONG_OUTAGE_THRESHOLD_MILLIS) {
            return LONG_OUTAGE_RECONNECT_DELAY_MILLIS;
        }
        return reconnectDelayMillis(failureIndex);
    }

    public static boolean shouldProbeByScanFirst(int reconnectFailures) {
        return reconnectFailures >= SCAN_PROBE_FAILURE_THRESHOLD;
    }

    public static boolean shouldReconnectOnScreenOn(long screenOffDurationMillis) {
        return screenOffDurationMillis >= SCREEN_WAKE_MIN_OFF_MILLIS;
    }

    public static boolean shouldAllowPageNudge(long nowMillis, long lastAttemptAtMillis) {
        return lastAttemptAtMillis <= 0L || (nowMillis - lastAttemptAtMillis) >= PAGE_NUDGE_MIN_INTERVAL_MILLIS;
    }

    private static boolean isNight(int minute, MiBandPreferences.Settings settings) {
        int start = settings.nightStartMinute;
        int end = settings.nightEndMinute;
        if (start == end) return false;
        if (start < end) return minute >= start && minute < end;
        return minute >= start || minute < end;
    }

    private static long nextWindowBoundaryMillis(Calendar now, MiBandPreferences.Settings settings) {
        int minute = now.get(Calendar.HOUR_OF_DAY) * 60 + now.get(Calendar.MINUTE);
        boolean night = isNight(minute, settings);
        int boundaryMinute = night ? settings.nightEndMinute : settings.nightStartMinute;
        Calendar boundary = (Calendar) now.clone();
        boundary.set(Calendar.HOUR_OF_DAY, boundaryMinute / 60);
        boundary.set(Calendar.MINUTE, boundaryMinute % 60);
        boundary.set(Calendar.SECOND, 0);
        boundary.set(Calendar.MILLISECOND, 0);
        if (boundary.getTimeInMillis() <= now.getTimeInMillis()) {
            boundary.add(Calendar.DAY_OF_MONTH, 1);
        }
        return boundary.getTimeInMillis();
    }
}
