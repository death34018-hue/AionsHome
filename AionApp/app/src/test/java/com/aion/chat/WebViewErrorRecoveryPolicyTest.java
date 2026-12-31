package com.aion.chat;

import org.junit.Test;

import java.util.concurrent.atomic.AtomicLong;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class WebViewErrorRecoveryPolicyTest {
    @Test
    public void recoversOnlyFromExhaustedResumedErrorPageOutsideLoginWithCooldown() {
        AtomicLong now = new AtomicLong(10_000L);
        WebViewErrorRecoveryPolicy policy = new WebViewErrorRecoveryPolicy(now::get);

        assertFalse(policy.shouldRecoverFromErrorPage(false, true, false));

        policy.onRetriesExhausted();
        assertFalse(policy.shouldRecoverFromErrorPage(true, true, false));
        assertFalse(policy.shouldRecoverFromErrorPage(false, false, false));
        assertFalse(policy.shouldRecoverFromErrorPage(false, true, true));

        assertTrue(policy.shouldRecoverFromErrorPage(false, true, false));
        // Cleared after triggering recovery.
        assertFalse(policy.shouldRecoverFromErrorPage(false, true, false));

        // Exhausting again within 5s cooldown is suppressed.
        policy.onRetriesExhausted();
        now.addAndGet(3_000L);
        assertFalse(policy.shouldRecoverFromErrorPage(false, true, false));

        now.addAndGet(2_000L);
        assertTrue(policy.shouldRecoverFromErrorPage(false, true, false));
    }

    @Test
    public void onPageLoadedClearsExhaustedState() {
        AtomicLong now = new AtomicLong(10_000L);
        WebViewErrorRecoveryPolicy policy = new WebViewErrorRecoveryPolicy(now::get);

        policy.onRetriesExhausted();
        policy.onPageLoaded();

        assertFalse(policy.shouldRecoverFromErrorPage(false, true, false));
    }

    @Test
    public void probesCloudflareAuthOnlyWhenDisconnectedOutsideLoginWithCooldown() {
        AtomicLong now = new AtomicLong(20_000L);
        WebViewErrorRecoveryPolicy policy = new WebViewErrorRecoveryPolicy(now::get);

        assertFalse(policy.shouldProbeCloudflareAuth(AutoRoutePolicy.URL_HOME, false, false));
        assertFalse(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, true, false));
        assertFalse(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, false, true));

        assertTrue(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, false, false));

        now.addAndGet(5_000L);
        assertFalse(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, false, false));

        now.addAndGet(10_000L);
        assertTrue(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, false, false));

        // recordCloudflareProbeAttempt also starts the 15s cooldown.
        now.addAndGet(20_000L);
        policy.recordCloudflareProbeAttempt();
        now.addAndGet(5_000L);
        assertFalse(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, false, false));
        now.addAndGet(10_000L);
        assertTrue(policy.shouldProbeCloudflareAuth(ConnectionEndpoint.CLOUDFLARE_PAGE_URL, false, false));
    }

    @Test
    public void routeOriginChangeResetsExhaustedAndClearsPendingOnlyWhenLeavingCloudflare() {
        AtomicLong now = new AtomicLong(30_000L);
        WebViewErrorRecoveryPolicy policy = new WebViewErrorRecoveryPolicy(now::get);

        policy.onRetriesExhausted();
        policy.markCloudflareReauthPending();
        policy.onRouteOriginChanged(true);
        assertTrue(policy.isCloudflareReauthPending());
        assertFalse(policy.shouldRecoverFromErrorPage(false, true, false));

        policy.onRetriesExhausted();
        policy.onRouteOriginChanged(false);
        assertFalse(policy.isCloudflareReauthPending());
        assertFalse(policy.shouldRecoverFromErrorPage(false, true, false));

        policy.markCloudflareReauthPending();
        policy.clearCloudflareReauthPending();
        assertFalse(policy.isCloudflareReauthPending());
    }
}
