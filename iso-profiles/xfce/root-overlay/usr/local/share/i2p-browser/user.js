// I2P-only LibreWolf profile for the Artix privacy live image.
//
// /usr/local/bin/i2p-browser copies this file over <profile>/user.js on every
// start, so these settings are re-applied at each launch and cannot be changed
// permanently from the GUI.  Every request must go to the local i2pd HTTP
// proxy; nothing may fall back to a direct connection.

// --- Route all protocols through i2pd's HTTP proxy -------------------------
user_pref("network.proxy.type", 1);
user_pref("network.proxy.http", "127.0.0.1");
user_pref("network.proxy.http_port", 4444);
user_pref("network.proxy.ssl", "127.0.0.1");
user_pref("network.proxy.ssl_port", 4444);
user_pref("network.proxy.ftp", "127.0.0.1");
user_pref("network.proxy.ftp_port", 4444);
user_pref("network.proxy.share_proxy_settings", true);

// Loopback is normally a proxy bypass in Firefox; stop that too.  Local
// router-console pages are not needed by this profile.
user_pref("network.proxy.no_proxies_on", "");
user_pref("network.proxy.allow_hijacking_localhost", true);

// If the proxy stops answering, fail the request instead of going direct.
user_pref("network.proxy.failover_direct", false);

// --- Close the protocols that can bypass an HTTP proxy ---------------------
user_pref("network.http.http3.enable", false);        // QUIC/HTTP3 bypasses proxies
user_pref("network.http.altsvc.enabled", false);
user_pref("network.http.altsvc.oe", false);
user_pref("network.preconnect", false);
user_pref("network.dns.disablePrefetch", true);
user_pref("network.dns.disablePrefetchFromHTTPS", true);
user_pref("network.dns.disableIPv6", true);
user_pref("network.prefetch-next", false);
user_pref("network.trr.mode", 5);                     // no DoH; the proxy resolves .i2p
user_pref("network.captive-portal-service.enabled", false);
user_pref("network.connectivity-service.enabled", false);

// --- No WebRTC or local-address leaks --------------------------------------
user_pref("media.peerconnection.enabled", false);
user_pref("media.peerconnection.ice.no_host", true);
user_pref("media.peerconnection.ice.proxy_only_if_behind_proxy", true);
user_pref("media.peerconnection.ice.default_address_only", true);
user_pref("geo.enabled", false);

// --- Keep no I2P destination history on the live session -------------------
user_pref("browser.privatebrowsing.autostart", true);
user_pref("browser.startup.page", 0);
user_pref("browser.startup.homepage", "about:blank");
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("toolkit.telemetry.enabled", false);
user_pref("app.shield.optoutstudies.enabled", false);
