package com.aion.chat;

import org.junit.Test;

import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

public class AutoRoutePolicyTest {

    @Test
    public void cellularAlwaysResolvesCloudflareWithZeroLanProbes() {
        AtomicInteger probes = new AtomicInteger(0);
        AtomicLong now = new AtomicLong(1_000L);
        AutoRoutePolicy policy = new AutoRoutePolicy(url -> {
            probes.incrementAndGet();
            return true;
        }, now::get);

        AutoRoutePolicy.NetworkSnapshot cell = new AutoRoutePolicy.NetworkSnapshot(
                10L, AutoRoutePolicy.TransportKind.CELLULAR);
        assertEquals(AutoRoutePolicy.URL_CLOUDFLARE, policy.peekInstantRoute(cell, AutoRoutePolicy.URL_HOME));
        assertEquals(AutoRoutePolicy.URL_CLOUDFLARE, policy.resolve(cell, AutoRoutePolicy.URL_HOME, false));
        assertEquals(0, probes.get());
        assertTrue(AutoRoutePolicy.isLanBrokenOnTransport(
                AutoRoutePolicy.URL_HOME, AutoRoutePolicy.TransportKind.CELLULAR));
        assertFalse(AutoRoutePolicy.isLanBrokenOnTransport(
                AutoRoutePolicy.URL_CLOUDFLARE, AutoRoutePolicy.TransportKind.CELLULAR));
    }

    @Test
    public void wifiHandleCachesReachableAndUnreachableResultsWithoutRepeatedProbing() {
        AtomicInteger probes = new AtomicInteger(0);
        AtomicLong now = new AtomicLong(1_000L);
        AutoRoutePolicy policy = new AutoRoutePolicy(url -> {
            int count = probes.incrementAndGet();
            return count == 1;
        }, now::get);

        AutoRoutePolicy.NetworkSnapshot homeWifi = new AutoRoutePolicy.NetworkSnapshot(
                100L, AutoRoutePolicy.TransportKind.WIFI_OR_ETHERNET);
        assertNull(policy.peekInstantRoute(homeWifi, AutoRoutePolicy.URL_CLOUDFLARE));
        assertEquals(AutoRoutePolicy.URL_HOME, policy.resolve(homeWifi, AutoRoutePolicy.URL_CLOUDFLARE, false));
        assertEquals(1, probes.get());

        // Same WiFi handle reuses cached home route with zero probes.
        assertEquals(AutoRoutePolicy.URL_HOME, policy.peekInstantRoute(homeWifi, AutoRoutePolicy.URL_HOME));
        assertEquals(AutoRoutePolicy.URL_HOME, policy.resolve(homeWifi, AutoRoutePolicy.URL_HOME, false));
        assertEquals(1, probes.get());

        // Different WiFi handle (e.g. cafe WiFi) re-probes once and respects cooldown.
        AutoRoutePolicy.NetworkSnapshot cafeWifi = new AutoRoutePolicy.NetworkSnapshot(
                200L, AutoRoutePolicy.TransportKind.WIFI_OR_ETHERNET);
        assertEquals(AutoRoutePolicy.URL_CLOUDFLARE, policy.resolve(cafeWifi, AutoRoutePolicy.URL_HOME, false));
        assertEquals(2, probes.get());

        now.addAndGet(5_000L);
        assertEquals(AutoRoutePolicy.URL_CLOUDFLARE, policy.peekInstantRoute(cafeWifi, AutoRoutePolicy.URL_CLOUDFLARE));
        assertEquals(AutoRoutePolicy.URL_CLOUDFLARE, policy.resolve(cafeWifi, AutoRoutePolicy.URL_CLOUDFLARE, false));
        assertEquals(2, probes.get());
    }

    @Test
    public void switchCooldownPreventsFlappingExceptUrgentLanExit() {
        AtomicLong now = new AtomicLong(50_000L);
        AutoRoutePolicy policy = new AutoRoutePolicy(url -> true, now::get);

        assertFalse(policy.shouldSwitch(AutoRoutePolicy.URL_HOME, "http://192.168.1.100:8080/chat?page=%2Fkitchen", false));
        assertTrue(policy.shouldSwitch(AutoRoutePolicy.URL_CLOUDFLARE, AutoRoutePolicy.URL_HOME, false));

        // Non-urgent switch within 10s cooldown is suppressed.
        now.addAndGet(3_000L);
        assertFalse(policy.shouldSwitch(AutoRoutePolicy.URL_HOME, AutoRoutePolicy.URL_CLOUDFLARE, false));

        // Urgent switch (left home WiFi onto 5G) bypasses cooldown immediately.
        assertTrue(policy.shouldSwitch(AutoRoutePolicy.URL_HOME, AutoRoutePolicy.URL_CLOUDFLARE, true));
    }

    @Test
    public void rewriteUrlForOriginPreservesSubpageRoutesAcrossOrigins() {
        assertEquals(
                "https://chat.example.com/chat?page=%2Fschedule",
                AutoRoutePolicy.rewriteUrlForOrigin(AutoRoutePolicy.URL_CLOUDFLARE, "/schedule"));
        assertEquals(
                "http://192.168.1.100:8080/chat?page=%2Fkitchen%23stock",
                AutoRoutePolicy.rewriteUrlForOrigin(AutoRoutePolicy.URL_HOME, "/kitchen#stock"));
        assertEquals(
                AutoRoutePolicy.URL_CLOUDFLARE,
                AutoRoutePolicy.rewriteUrlForOrigin(AutoRoutePolicy.URL_CLOUDFLARE, "/chat"));
    }
}
