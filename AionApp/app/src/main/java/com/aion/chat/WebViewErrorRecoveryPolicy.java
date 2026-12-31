package com.aion.chat;

/**
 * Coordinates WebView error-page recovery and Cloudflare Access re-auth probing
 * without interrupting active chats or ongoing Access login flows.
 */
final class WebViewErrorRecoveryPolicy {
    static final long RECOVERY_COOLDOWN_MS = 5_000L;
    static final long CLOUDFLARE_PROBE_COOLDOWN_MS = 15_000L;

    interface Clock {
        long nowMs();
    }

    private final Clock clock;
    private boolean retriesExhausted = false;
    private long lastRecoveryAtMs = Long.MIN_VALUE;
    private long lastCloudflareProbeAtMs = Long.MIN_VALUE;
    private boolean cloudflareReauthPending = false;

    WebViewErrorRecoveryPolicy(Clock clock) {
        this.clock = clock;
    }

    synchronized void onRetriesExhausted() {
        retriesExhausted = true;
    }

    synchronized void onPageLoaded() {
        retriesExhausted = false;
    }

    synchronized void onRouteOriginChanged(boolean toCloudflare) {
        retriesExhausted = false;
        if (!toCloudflare) {
            cloudflareReauthPending = false;
        }
    }

    synchronized void markCloudflareReauthPending() {
        cloudflareReauthPending = true;
    }

    synchronized void clearCloudflareReauthPending() {
        cloudflareReauthPending = false;
    }

    synchronized boolean isCloudflareReauthPending() {
        return cloudflareReauthPending;
    }

    synchronized void recordCloudflareProbeAttempt() {
        lastCloudflareProbeAtMs = clock.nowMs();
    }

    synchronized boolean shouldRecoverFromErrorPage(
            boolean pageLoaded, boolean activityResumed, boolean cloudflareLoginActive) {
        if (pageLoaded || !retriesExhausted || !activityResumed || cloudflareLoginActive) {
            return false;
        }
        long now = clock.nowMs();
        if (lastRecoveryAtMs != Long.MIN_VALUE && (now - lastRecoveryAtMs) < RECOVERY_COOLDOWN_MS) {
            return false;
        }
        lastRecoveryAtMs = now;
        retriesExhausted = false;
        return true;
    }

    synchronized boolean shouldProbeCloudflareAuth(
            String targetUrl, boolean pushWsConnected, boolean cloudflareLoginActive) {
        if (!ConnectionEndpoint.isCloudflareUrl(targetUrl)
                || pushWsConnected
                || cloudflareLoginActive) {
            return false;
        }
        long now = clock.nowMs();
        if (lastCloudflareProbeAtMs != Long.MIN_VALUE
                && (now - lastCloudflareProbeAtMs) < CLOUDFLARE_PROBE_COOLDOWN_MS) {
            return false;
        }
        lastCloudflareProbeAtMs = now;
        return true;
    }
}
