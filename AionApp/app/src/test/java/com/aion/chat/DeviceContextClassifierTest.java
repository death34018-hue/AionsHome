package com.aion.chat;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertTrue;

import org.json.JSONObject;
import org.junit.Test;

public class DeviceContextClassifierTest {
    @Test public void faceDownRequiresStableGravityBeforeCommit() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateGravity(0f, 0f, -9.8f, 0L);
        assertNotEquals("face_down", classifier.getPosture());
        classifier.updateGravity(0f, 0f, -9.8f, 2_100L);
        assertEquals("face_down", classifier.getPosture());
    }

    @Test public void repeatedValueKeepsSinceTimestamp() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateGravity(0f, 0f, 9.8f, 0L);
        classifier.updateGravity(0f, 0f, 9.8f, 2_100L);
        long since = classifier.getPostureSinceMs();
        classifier.updateGravity(0f, 0f, 9.8f, 4_200L);
        assertEquals(since, classifier.getPostureSinceMs());
    }

    @Test public void lightBucketsCoverSixIndoorAndOutdoorLevels() {
        float[] luxValues = {1.0f, 5.0f, 20.0f, 68.0f, 240.0f, 800.0f};
        String[] expected = {"pitch_dark", "dark", "dim", "indoor_soft", "indoor_bright", "outdoor"};
        for (int i = 0; i < luxValues.length; i++) {
            DeviceContextClassifier classifier = new DeviceContextClassifier();
            classifier.updateLight(luxValues[i], 100L);
            assertEquals(expected[i], classifier.getLightLevel());
        }
    }

    @Test public void briefLightDipDoesNotFlipAndSustainedChangeFlushes() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(68f, 1_000L);
        assertEquals("indoor_soft", classifier.getLightLevel());

        // Brief shadow dip (< 3s) then recovery stays in indoor_soft
        classifier.updateLight(5f, 2_000L);
        assertEquals("indoor_soft", classifier.getLightLevel());
        classifier.updateLight(72f, 3_500L);
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertEquals(-1L, classifier.pendingLightRemainingMs(3_500L));

        // Sustained change (>= 3s) commits on flushPendingLight even without a second sensor event
        classifier.updateLight(5f, 4_000L);
        assertFalse(classifier.flushPendingLight(6_999L));
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertTrue(classifier.flushPendingLight(7_000L));
        assertEquals("dark", classifier.getLightLevel());
        assertEquals(5f, classifier.getLightLux(), 0.01f);
    }

    @Test public void lightHysteresisPreventsOscillationNearThreshold() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(30f, 1_000L);
        assertEquals("dim", classifier.getLightLevel());
        // Slightly above 35 lux raw boundary, still inside dim stay-in-band (< 42)
        classifier.updateLight(37f, 1_500L);
        assertEquals(-1L, classifier.pendingLightRemainingMs(1_500L));
        assertEquals("dim", classifier.getLightLevel());

        // Clear jump into indoor_soft (>= 42) starts stability timer
        classifier.updateLight(50f, 2_000L);
        assertTrue(classifier.flushPendingLight(5_100L));
        assertEquals("indoor_soft", classifier.getLightLevel());

        // Slightly below 35 lux raw boundary, still inside indoor_soft stay-in-band (>= 28)
        classifier.updateLight(32f, 6_000L);
        assertEquals(-1L, classifier.pendingLightRemainingMs(6_000L));
        assertEquals("indoor_soft", classifier.getLightLevel());
    }

    @Test public void dualSensorFusionUsesBrighterRearLight() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(6f, 1_000L);
        assertEquals("dark", classifier.getLightLevel());

        classifier.updateRearLight(75f, 2_000L);
        assertTrue(classifier.flushPendingLight(5_000L));
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertEquals("rear", classifier.getLightSource());
        assertEquals(75f, classifier.getLightLux(), 0.01f);

        JSONObject snap = classifier.snapshot(5_000L);
        JSONObject light = snap.optJSONObject("light");
        assertEquals(75.0, light.optDouble("lux"), 0.1);
        assertEquals(6.0, light.optDouble("front_lux"), 0.1);
        assertEquals(75.0, light.optDouble("rear_lux"), 0.1);
        assertEquals("rear", light.optString("source"));
    }

    @Test public void occlusionPreservesPriorLightInsteadOfDroppingToPitchDark() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(70f, 1_000L);
        assertEquals("indoor_soft", classifier.getLightLevel());

        classifier.updateProximity(0f, 5f, 1_500L);
        classifier.updateLight(0.5f, 2_000L);
        assertFalse(classifier.flushPendingLight(6_000L));
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertTrue(classifier.isLightOccluded());
        assertTrue(classifier.snapshot(6_000L).optJSONObject("light").optBoolean("occluded"));

        // Uncovering resumes normal evaluation
        classifier.updateLight(72f, 7_000L);
        classifier.updateProximity(5f, 5f, 7_100L);
        assertFalse(classifier.isLightOccluded());
    }

    @Test public void unchangedSnapshotNeedsHeartbeatOnlyAfterFiveMinutes() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.markEmitted(0L);
        assertFalse(classifier.shouldEmit(299_999L));
        assertTrue(classifier.shouldEmit(300_000L));
    }
}
