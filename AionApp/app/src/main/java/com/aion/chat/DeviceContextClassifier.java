package com.aion.chat;

import org.json.JSONObject;
import org.json.JSONException;

/** Pure state classifier. It never owns Android sensors or networking. */
public final class DeviceContextClassifier {
    private static final long STABLE_MS = 2_000L;
    private static final long LIGHT_STABLE_MS = 3_000L;
    private static final long HEARTBEAT_MS = 5 * 60_000L;

    private String posture = "unknown";
    private String postureCandidate = "";
    private long postureCandidateAtMs;
    private long postureSinceMs;
    private long postureObservedAtMs;

    private String motion = "unknown";
    private String motionCandidate = "";
    private long motionCandidateAtMs;
    private long motionSinceMs;
    private long motionObservedAtMs;

    private String light = "unknown";
    private String lightCandidate = "";
    private long lightCandidateAtMs;
    private float lightCandidateLux = -1f;
    private float lightLux = -1f;
    private float frontLightLux = -1f;
    private boolean frontLightValid;
    private float rearLightLux = -1f;
    private boolean rearLightValid;
    private boolean lightOccluded;
    private String lightSource = "front";
    private long lightSinceMs;
    private long lightObservedAtMs;
    private String proximity = "unknown";
    private long proximitySinceMs;
    private long proximityObservedAtMs;
    private String screen = "unknown";
    private long screenSinceMs;
    private long screenObservedAtMs;
    private String foregroundApp = "";
    private long foregroundAppSinceMs;
    private long foregroundAppObservedAtMs;

    private boolean dirty;
    private long lastEmittedAtMs;

    public synchronized void updateGravity(float x, float y, float z, long nowMs) {
        String next;
        float ax = Math.abs(x), ay = Math.abs(y), az = Math.abs(z);
        if (az >= 7f) {
            next = z < 0 ? "face_down" : "face_up";
        } else if (ax >= 5f && ax > ay) {
            next = x > 0 ? "landscape_left" : "landscape_right";
        } else if (ay >= 5f) {
            next = y > 0 ? "portrait" : "portrait_upside_down";
        } else {
            next = "tilted";
        }
        postureObservedAtMs = nowMs;
        if (next.equals(posture)) return;
        if (!next.equals(postureCandidate)) {
            postureCandidate = next;
            postureCandidateAtMs = nowMs;
            return;
        }
        if (nowMs - postureCandidateAtMs >= STABLE_MS) {
            posture = next;
            postureSinceMs = nowMs;
            dirty = true;
            if (!"face_down".equals(posture) && lightOccluded) {
                lightOccluded = false;
                if (frontLightValid || rearLightValid) evaluateLight(nowMs);
            }
        }
    }

    public synchronized void updateMotion(float magnitude, long nowMs) {
        String next = magnitude < 0.18f ? "still"
                : magnitude < 1.2f ? "slight"
                : magnitude < 3.0f ? "moving" : "strong";
        motionObservedAtMs = nowMs;
        if (next.equals(motion)) return;
        if (!next.equals(motionCandidate)) {
            motionCandidate = next;
            motionCandidateAtMs = nowMs;
            return;
        }
        if (nowMs - motionCandidateAtMs >= STABLE_MS) {
            motion = next;
            motionSinceMs = nowMs;
            dirty = true;
        }
    }

    public synchronized void updateLight(float lux, long nowMs) {
        if (Float.isNaN(lux) || Float.isInfinite(lux) || lux < 0f) return;
        frontLightLux = lux;
        frontLightValid = true;
        evaluateLight(nowMs);
    }

    public synchronized void updateRearLight(float lux, long nowMs) {
        if (Float.isNaN(lux) || Float.isInfinite(lux) || lux < 0f) return;
        rearLightLux = lux;
        rearLightValid = true;
        evaluateLight(nowMs);
    }

    private void evaluateLight(long nowMs) {
        float effectiveLux;
        String source;
        if (frontLightValid && rearLightValid) {
            effectiveLux = Math.max(frontLightLux, rearLightLux);
            source = rearLightLux > frontLightLux ? "rear" : "front";
        } else if (rearLightValid) {
            effectiveLux = rearLightLux;
            source = "rear";
        } else if (frontLightValid) {
            effectiveLux = frontLightLux;
            source = "front";
        } else {
            return;
        }

        if (!"unknown".equals(light)) {
            boolean occluded = (!rearLightValid && ("near".equals(proximity) || "face_down".equals(posture)) && effectiveLux < 10f)
                    || ("near".equals(proximity) && effectiveLux < 2f);
            if (occluded) {
                lightCandidate = "";
                if (!lightOccluded) {
                    lightOccluded = true;
                    dirty = true;
                }
                lightObservedAtMs = nowMs;
                return;
            }
            if (lightOccluded) {
                lightOccluded = false;
                dirty = true;
            }
        }

        if ("unknown".equals(light)) {
            light = classifyLightRaw(effectiveLux);
            lightLux = effectiveLux;
            lightSource = source;
            lightSinceMs = nowMs;
            lightObservedAtMs = nowMs;
            lightCandidate = "";
            dirty = true;
            return;
        }

        String next = classifyLightWithHysteresis(effectiveLux, light);
        lightObservedAtMs = nowMs;
        if (next.equals(light)) {
            lightCandidate = "";
            lightLux = effectiveLux;
            lightSource = source;
            return;
        }
        if (!next.equals(lightCandidate)) {
            lightCandidate = next;
            lightCandidateAtMs = nowMs;
            lightCandidateLux = effectiveLux;
            return;
        }
        lightCandidateLux = effectiveLux;
        if (nowMs - lightCandidateAtMs >= LIGHT_STABLE_MS) {
            light = lightCandidate;
            lightLux = lightCandidateLux;
            lightSource = source;
            lightSinceMs = nowMs;
            lightCandidate = "";
            dirty = true;
        }
    }

    public synchronized boolean flushPendingLight(long nowMs) {
        if (lightCandidate.isEmpty() || nowMs - lightCandidateAtMs < LIGHT_STABLE_MS) return false;
        light = lightCandidate;
        lightLux = lightCandidateLux;
        if (frontLightValid && rearLightValid) {
            lightSource = rearLightLux > frontLightLux ? "rear" : "front";
        } else if (rearLightValid) {
            lightSource = "rear";
        } else if (frontLightValid) {
            lightSource = "front";
        }
        lightSinceMs = nowMs;
        lightObservedAtMs = nowMs;
        lightCandidate = "";
        dirty = true;
        return true;
    }

    public synchronized long pendingLightRemainingMs(long nowMs) {
        if (lightCandidate.isEmpty()) return -1L;
        return Math.max(0L, LIGHT_STABLE_MS - (nowMs - lightCandidateAtMs));
    }

    private static String classifyLightRaw(float lux) {
        if (lux < 2f) return "pitch_dark";
        if (lux < 10f) return "dark";
        if (lux < 35f) return "dim";
        if (lux < 120f) return "indoor_soft";
        if (lux < 500f) return "indoor_bright";
        return "outdoor";
    }

    private static String classifyLightWithHysteresis(float lux, String current) {
        if ("unknown".equals(current)) return classifyLightRaw(lux);
        switch (current) {
            case "pitch_dark":
                if (lux < 2.5f) return current;
                break;
            case "dark":
                if (lux >= 1.5f && lux < 12f) return current;
                break;
            case "dim":
                if (lux >= 8f && lux < 42f) return current;
                break;
            case "indoor_soft":
                if (lux >= 28f && lux < 140f) return current;
                break;
            case "indoor_bright":
                if (lux >= 100f && lux < 580f) return current;
                break;
            case "outdoor":
                if (lux >= 420f) return current;
                break;
            default:
                break;
        }
        return classifyLightRaw(lux);
    }

    public synchronized void updateProximity(float distance, float maximumRange, long nowMs) {
        String next = distance < Math.min(5f, maximumRange) ? "near" : "far";
        proximityObservedAtMs = nowMs;
        if (!next.equals(proximity)) {
            proximity = next;
            proximitySinceMs = nowMs;
            dirty = true;
            if (!"near".equals(proximity) && lightOccluded) {
                lightOccluded = false;
                if (frontLightValid || rearLightValid) evaluateLight(nowMs);
            }
        }
    }

    public synchronized void updateScreen(boolean on, long nowMs) {
        String next = on ? "on" : "off";
        screenObservedAtMs = nowMs;
        if (!next.equals(screen)) {
            screen = next;
            screenSinceMs = nowMs;
            dirty = true;
        }
        if (!on) {
            frontLightValid = false;
            rearLightValid = false;
            lightCandidate = "";
            lightOccluded = false;
        }
    }

    public synchronized void updateForegroundApp(String packageName, long nowMs) {
        String next = packageName == null ? "" : packageName.trim();
        if (next.isEmpty()) return;
        foregroundAppObservedAtMs = nowMs;
        if (!next.equals(foregroundApp)) {
            foregroundApp = next;
            foregroundAppSinceMs = nowMs;
            dirty = true;
        }
    }

    public synchronized JSONObject snapshot(long nowMs) {
        flushPendingLight(nowMs);
        JSONObject result = new JSONObject();
        putSlot(result, "posture", posture, postureObservedAtMs, postureSinceMs, 0.9);
        putSlot(result, "motion", motion, motionObservedAtMs, motionSinceMs, 0.8);
        putSlot(result, "light", light, lightObservedAtMs, lightSinceMs, 0.95);
        JSONObject lightSlot = result.optJSONObject("light");
        if (lightSlot != null) {
            try {
                if (lightLux >= 0f) lightSlot.put("lux", round1(lightLux));
                if (frontLightValid) lightSlot.put("front_lux", round1(frontLightLux));
                if (rearLightValid) lightSlot.put("rear_lux", round1(rearLightLux));
                lightSlot.put("source", lightSource);
                if (lightOccluded) lightSlot.put("occluded", true);
            } catch (JSONException ignored) {}
        }
        putSlot(result, "proximity", proximity, proximityObservedAtMs, proximitySinceMs, 0.95);
        putSlot(result, "screen", screen, screenObservedAtMs, screenSinceMs, 1.0);
        putSlot(result, "foreground_app", foregroundApp, foregroundAppObservedAtMs,
                foregroundAppSinceMs, 0.85);
        return result;
    }

    private static double round1(float value) {
        return Math.round(value * 10.0) / 10.0;
    }

    private static void putSlot(JSONObject target, String key, String value,
                                long observedAtMs, long sinceMs, double confidence) {
        if (value == null || value.isEmpty() || "unknown".equals(value) || observedAtMs <= 0) return;
        try {
            JSONObject slot = new JSONObject();
            slot.put("value", value);
            slot.put("observed_at", observedAtMs / 1000.0);
            slot.put("since", sinceMs / 1000.0);
            slot.put("confidence", confidence);
            target.put(key, slot);
        } catch (JSONException ignored) {
            // Primitive values above are JSON-safe; Android keeps the checked signature.
        }
    }

    public synchronized boolean shouldEmit(long nowMs) {
        flushPendingLight(nowMs);
        return dirty || nowMs - lastEmittedAtMs >= HEARTBEAT_MS;
    }

    public synchronized void markEmitted(long nowMs) {
        dirty = false;
        lastEmittedAtMs = nowMs;
    }

    public synchronized String getPosture() { return posture; }
    public synchronized long getPostureSinceMs() { return postureSinceMs; }
    public synchronized String getLightLevel() { return light; }
    public synchronized float getLightLux() { return lightLux; }
    public synchronized boolean isLightOccluded() { return lightOccluded; }
    public synchronized String getLightSource() { return lightSource; }
}
