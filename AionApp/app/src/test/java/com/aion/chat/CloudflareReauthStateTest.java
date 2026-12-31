package com.aion.chat;

import org.junit.Test;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class CloudflareReauthStateTest {
    @Test
    public void bypassesExactlyOneProtectedMainDocumentPerAuthenticationAttempt() {
        CloudflareReauthState state = new CloudflareReauthState();

        assertFalse(state.begin("http://100.64.0.1:8080/chat"));
        assertTrue(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
        assertFalse(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));

        assertFalse(state.shouldBypass(
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                "https://chat.example.com/static/chatroom.css", false));
        assertTrue(state.shouldBypass(
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL, true));
        assertFalse(state.shouldBypass(
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL, true));

        state.authenticationCompleted();
        assertFalse(state.isInProgress());
        assertTrue(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
        assertTrue(state.isInProgress());
    }

    @Test
    public void failResetsInProgressAttemptAndAllowsRetryWithFreshBypass() {
        CloudflareReauthState state = new CloudflareReauthState();

        assertFalse(state.fail());
        assertTrue(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
        assertTrue(state.isInProgress());
        assertTrue(state.shouldBypass(
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL, true));

        assertTrue(state.fail());
        assertFalse(state.isInProgress());
        assertFalse(state.fail());

        assertTrue(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
        assertTrue(state.shouldBypass(
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL, true));
    }

    @Test
    public void cancelClearsInProgressAndPendingBypass() {
        CloudflareReauthState state = new CloudflareReauthState();

        assertTrue(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
        state.cancel();

        assertFalse(state.isInProgress());
        assertFalse(state.shouldBypass(
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL, true));
        assertTrue(state.begin(ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
    }
}
