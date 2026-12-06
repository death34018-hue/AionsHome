package com.aion.chat;

import java.net.URI;
import java.net.URISyntaxException;

/**
 * Pure route-selection policy between Home WiFi and Cloudflare.
 * Zero background polling: only evaluates on OS network transitions, foreground resume,
 * or connection failure.
 */
final class AutoRoutePolicy {
    static final String PREF_AUTO_ROUTE = "auto_route";
    static final String URL_HOME = "http://192.168.1.100:8080/chat";
    static final String URL_CLOUDFLARE = ConnectionEndpoint.CLOUDFLARE_PAGE_URL;
    static final String LAN_PING_PATH = "/api/network-check/ping";

    static final int LAN_PROBE_CONNECT_MS = 650;
    static final int LAN_PROBE_READ_MS = 800;
    static final int LAN_PROBE_CALL_MS = 1000;
    static final long PROBE_COOLDOWN_MS = 15_000L;
    static final long SWITCH_COOLDOWN_MS = 10_000L;

    enum TransportKind {
        NONE,
        CELLULAR,
        WIFI_OR_ETHERNET
    }

    static final class NetworkSnapshot {
        final long handle;
        final TransportKind transport;

        NetworkSnapshot(long handle, TransportKind transport) {
            this.handle = handle;
            this.transport = transport == null ? TransportKind.NONE : transport;
        }
    }

    interface LanProber {
        boolean isHomeLanReachable(String pingUrl);
    }

    interface Clock {
        long nowMs();
    }

    private final String homeUrl;
    private final String cloudflareUrl;
    private final String homePingUrl;
    private final LanProber lanProber;
    private final Clock clock;

    private long cachedWifiHandle = 0L;
    private boolean cachedLanReachable = false;
    private long lastProbeAt = Long.MIN_VALUE;
    private long lastSwitchAt = Long.MIN_VALUE;

    AutoRoutePolicy(LanProber lanProber, Clock clock) {
        this(URL_HOME, URL_CLOUDFLARE, lanProber, clock);
    }

    AutoRoutePolicy(String homeUrl, String cloudflareUrl, LanProber lanProber, Clock clock) {
        this.homeUrl = ConnectionEndpoint.normalizePageUrl(homeUrl);
        this.cloudflareUrl = ConnectionEndpoint.normalizePageUrl(cloudflareUrl);
        this.homePingUrl = buildHomePingUrl(this.homeUrl);
        this.lanProber = lanProber;
        this.clock = clock;
    }

    /** Returns an immediate route when zero probing is required, or null when a LAN probe is needed. */
    synchronized String peekInstantRoute(NetworkSnapshot net, String currentUrl) {
        TransportKind transport = net == null ? TransportKind.NONE : net.transport;
        if (transport == TransportKind.NONE) {
            String normalized = ConnectionEndpoint.normalizePageUrl(currentUrl);
            return (normalized != null && !normalized.isEmpty()) ? normalized : cloudflareUrl;
        }
        if (transport == TransportKind.CELLULAR) {
            cachedWifiHandle = 0L;
            cachedLanReachable = false;
            return cloudflareUrl;
        }
        if (net.handle != 0L && net.handle == cachedWifiHandle) {
            if (cachedLanReachable) {
                return homeUrl;
            }
            if (lastProbeAt != Long.MIN_VALUE
                    && (clock.nowMs() - lastProbeAt) < PROBE_COOLDOWN_MS) {
                return cloudflareUrl;
            }
        }
        return null;
    }

    synchronized String resolve(NetworkSnapshot net, String currentUrl, boolean forceProbe) {
        TransportKind transport = net == null ? TransportKind.NONE : net.transport;
        if (transport == TransportKind.NONE) {
            String normalized = ConnectionEndpoint.normalizePageUrl(currentUrl);
            return (normalized != null && !normalized.isEmpty()) ? normalized : cloudflareUrl;
        }
        if (transport == TransportKind.CELLULAR) {
            cachedWifiHandle = 0L;
            cachedLanReachable = false;
            return cloudflareUrl;
        }
        if (!forceProbe && net.handle != 0L && net.handle == cachedWifiHandle) {
            if (cachedLanReachable) {
                return homeUrl;
            }
            if (lastProbeAt != Long.MIN_VALUE
                    && (clock.nowMs() - lastProbeAt) < PROBE_COOLDOWN_MS) {
                return cloudflareUrl;
            }
        }
        boolean reachable = lanProber != null && lanProber.isHomeLanReachable(homePingUrl);
        cachedWifiHandle = net.handle;
        cachedLanReachable = reachable;
        lastProbeAt = clock.nowMs();
        return reachable ? homeUrl : cloudflareUrl;
    }

    synchronized boolean shouldSwitch(String currentUrl, String targetUrl, boolean urgent) {
        if (sameOrigin(currentUrl, targetUrl)) {
            return false;
        }
        long now = clock.nowMs();
        if (!urgent && lastSwitchAt != Long.MIN_VALUE && (now - lastSwitchAt) < SWITCH_COOLDOWN_MS) {
            return false;
        }
        lastSwitchAt = now;
        return true;
    }

    synchronized void invalidateWifiCache() {
        cachedWifiHandle = 0L;
        cachedLanReachable = false;
        lastProbeAt = Long.MIN_VALUE;
    }

    static boolean isLanBrokenOnTransport(String currentUrl, TransportKind transport) {
        return transport == TransportKind.CELLULAR && isHomeLanUrl(currentUrl);
    }

    static boolean isHomeLanUrl(String url) {
        return sameOrigin(url, URL_HOME);
    }

    static boolean sameOrigin(String firstUrl, String secondUrl) {
        if (firstUrl == null || secondUrl == null) return false;
        try {
            URI first = new URI(ConnectionEndpoint.normalizePageUrl(firstUrl));
            URI second = new URI(ConnectionEndpoint.normalizePageUrl(secondUrl));
            String firstHost = first.getHost();
            String secondHost = second.getHost();
            if (firstHost == null || secondHost == null) return false;
            String firstScheme = first.getScheme() == null ? "" : first.getScheme().toLowerCase(java.util.Locale.ROOT);
            String secondScheme = second.getScheme() == null ? "" : second.getScheme().toLowerCase(java.util.Locale.ROOT);
            return firstScheme.equals(secondScheme)
                    && firstHost.equalsIgnoreCase(secondHost)
                    && effectivePort(firstScheme, first.getPort()) == effectivePort(secondScheme, second.getPort());
        } catch (URISyntaxException ignored) {
            return false;
        }
    }

    static String rewriteUrlForOrigin(String originPageUrl, String currentRoutePath) {
        String normalizedOrigin = ConnectionEndpoint.normalizePageUrl(originPageUrl);
        if (normalizedOrigin == null || normalizedOrigin.isEmpty()) {
            normalizedOrigin = URL_CLOUDFLARE;
        }
        if (currentRoutePath == null || currentRoutePath.trim().isEmpty()) {
            return normalizedOrigin;
        }
        String trimmed = currentRoutePath.trim();
        if (!trimmed.startsWith("/")) {
            trimmed = "/" + trimmed;
        }
        if ("/chat".equals(trimmed) || "/".equals(trimmed)) {
            return normalizedOrigin;
        }
        try {
            URI origin = new URI(normalizedOrigin);
            String base = origin.getScheme() + "://" + origin.getRawAuthority();
            return WebViewLaunchPolicy.toShellUrl(base + trimmed);
        } catch (URISyntaxException ignored) {
            return normalizedOrigin;
        }
    }

    static String buildHomePingUrl(String homePageUrl) {
        try {
            URI uri = new URI(homePageUrl);
            return new URI(uri.getScheme(), null, uri.getHost(), uri.getPort(),
                    LAN_PING_PATH, null, null).toString();
        } catch (URISyntaxException e) {
            return "http://192.168.1.100:8080" + LAN_PING_PATH;
        }
    }

    private static int effectivePort(String scheme, int port) {
        if (port > 0) return port;
        if ("https".equals(scheme) || "wss".equals(scheme)) return 443;
        if ("http".equals(scheme) || "ws".equals(scheme)) return 80;
        return -1;
    }
}
