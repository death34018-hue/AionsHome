package com.aion.chat;

import android.media.AudioAttributes;
import org.junit.Test;
import static org.junit.Assert.*;

public class AlarmOverlayControllerTest {
    @Test public void usesBundledAssetForDefaultOrEmptyAudioUrl() {
        assertNull(AlarmOverlayController.resolveAudioUrl("http://192.168.1.100:8080", ""));
        assertNull(AlarmOverlayController.resolveAudioUrl("http://192.168.1.100:8080", "/public/alarm_default.mp3"));
        assertNull(AlarmOverlayController.resolveAudioUrl("http://192.168.1.100:8080", "http://192.168.1.100:8080/public/alarm_default.mp3"));
    }

    @Test public void resolvesCustomAlarmTtsUrlAgainstBaseUrl() {
        assertEquals(
                "http://192.168.1.100:8080/alarm-tts/sch_123.mp3",
                AlarmOverlayController.resolveAudioUrl("http://192.168.1.100:8080", "/alarm-tts/sch_123.mp3"));
    }

    @Test public void dismissMatchesExactNonEmptyId() {
        assertTrue(AlarmOverlayController.shouldDismiss("sch_1", "sch_1"));
        assertFalse(AlarmOverlayController.shouldDismiss("sch_1", "sch_2"));
        assertFalse(AlarmOverlayController.shouldDismiss("", "sch_1"));
        assertFalse(AlarmOverlayController.shouldDismiss("sch_1", ""));
    }

    @Test public void prefersMediaStreamWhenAudibleAndFallsBackToAlarmOtherwise() {
        assertEquals(AudioAttributes.USAGE_MEDIA, AlarmOverlayController.selectAudioUsage(64, 0));
        assertEquals(AudioAttributes.USAGE_MEDIA, AlarmOverlayController.selectAudioUsage(1, 100));
        assertEquals(AudioAttributes.USAGE_ALARM, AlarmOverlayController.selectAudioUsage(0, 80));
        assertEquals(AudioAttributes.USAGE_ALARM, AlarmOverlayController.selectAudioUsage(0, 0));
    }

    @Test public void computesFallbackAlarmVolumeOnlyWhenBothStreamsAreZero() {
        assertEquals(60, AlarmOverlayController.computeFallbackAlarmVolume(0, 0, 150));
        assertEquals(1, AlarmOverlayController.computeFallbackAlarmVolume(0, 0, 1));
        assertEquals(0, AlarmOverlayController.computeFallbackAlarmVolume(50, 0, 150));
        assertEquals(0, AlarmOverlayController.computeFallbackAlarmVolume(0, 30, 150));
    }
}
