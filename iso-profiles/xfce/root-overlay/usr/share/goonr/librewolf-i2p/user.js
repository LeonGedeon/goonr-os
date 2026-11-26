// I2P-only LibreWolf profile for GoonR OS.
//
// A separate LibreWolf installation tree (created by /usr/local/bin/librewolf-i2p
// in the user's home) supplies distribution/policies.json with I2P Search as the
// default search engine and the clearnet engines removed.  This file covers the
// network path and hardening that policies cannot express.
//
// Every request must go to i2pd's HTTP proxy; the only exception is the local
// router console on 127.0.0.1:7070.  Nothing may fall back to a direct
// connection.

// --- Route HTTP/HTTPS through i2pd's HTTP proxy ----------------------------
user_pref("network.proxy.type", 1);
user_pref("network.proxy.http", "127.0.0.1");
user_pref("network.proxy.http_port", 4444);
user_pref("network.proxy.ssl", "127.0.0.1");
user_pref("network.proxy.ssl_port", 4444);
user_pref("network.proxy.ftp", "127.0.0.1");
user_pref("network.proxy.ftp_port", 4444);
user_pref("network.proxy.share_proxy_settings", true);

// No SOCKS: i2pd's SOCKS proxy is 4447 and is not used by this profile.  An
// accidentally filled SOCKS field would silently bypass the HTTP proxy.
user_pref("network.proxy.socks", "");
user_pref("network.proxy.socks_port", 0);
user_pref("network.proxy.socks_remote_dns", true);

// Only loopback is bypassed, for the i2pd router console at
// http://127.0.0.1:7070/.  allow_hijacking_localhost must stay false or the
// proxy would capture (and break) the console.
user_pref("network.proxy.no_proxies_on", "localhost, 127.0.0.1, [::1]");
user_pref("network.proxy.allow_hijacking_localhost", false);

// A dead proxy must fail the request, never fall back to a direct connection.
user_pref("network.proxy.failover_direct", false);

// With an HTTP proxy Firefox sends the absolute URI (including .i2p names) to
// the proxy, so i2pd resolves names.  Turn off every browser-side name lookup
// and DoH path that could leak or resolve behind the proxy's back.
user_pref("network.trr.mode", 5);                     // DoH off
user_pref("network.dns.disablePrefetch", true);
user_pref("network.dns.disablePrefetchFromHTTPS", true);
user_pref("network.dns.disableIPv6", true);
user_pref("network.dns.localDomains", "");
user_pref("network.dns.echconfig.enabled", false);
user_pref("network.dns.http3_echconfig.enabled", false);

// --- Everything that can open its own connection ---------------------------
user_pref("network.http.http3.enable", false);        // QUIC/HTTP3 bypasses proxies
user_pref("network.http.altsvc.enabled", false);
user_pref("network.http.altsvc.oe", false);
user_pref("network.http.speculative-parallel-limit", 0);
user_pref("network.preconnect", false);
user_pref("network.predictor.enabled", false);
user_pref("network.predictor.enable-prefetch", false);
user_pref("browser.urlbar.speculativeConnect.enabled", false);
user_pref("browser.places.speculativeConnect.enabled", false);
user_pref("network.prefetch-next", false);
user_pref("network.captive-portal-service.enabled", false);
user_pref("network.connectivity-service.enabled", false);

// --- No WebRTC, geolocation or local-address leaks -------------------------
user_pref("media.peerconnection.enabled", false);
user_pref("media.peerconnection.ice.no_host", true);
user_pref("media.peerconnection.ice.proxy_only_if_behind_proxy", true);
user_pref("media.peerconnection.ice.default_address_only", true);
user_pref("media.navigator.enabled", false);
user_pref("geo.enabled", false);
user_pref("geo.provider.network.url", "");
user_pref("permissions.default.geo", 2);
user_pref("permissions.default.desktop-notification", 2);
user_pref("permissions.default.camera", 2);
user_pref("permissions.default.microphone", 2);

// --- Telemetry, studies, safe-browsing lookups, background fetches ----------
user_pref("toolkit.telemetry.enabled", false);
user_pref("toolkit.telemetry.unified", false);
user_pref("toolkit.telemetry.archive.enabled", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("datareporting.healthreport.uploadEnabled", false);
user_pref("app.shield.optoutstudies.enabled", false);
user_pref("app.normandy.enabled", false);
user_pref("browser.discovery.enabled", false);
user_pref("browser.safebrowsing.malware.enabled", false);
user_pref("browser.safebrowsing.phishing.enabled", false);
user_pref("browser.safebrowsing.downloads.enabled", false);
user_pref("browser.safebrowsing.downloads.remote.enabled", false);
user_pref("browser.safebrowsing.update.enabled", false);
user_pref("browser.safebrowsing.blockedURIs.enabled", false);
user_pref("browser.region.network.url", "");
user_pref("browser.region.update.enabled", false);
user_pref("browser.tabs.crashReporting.sendReport", false);
user_pref("breakpad.reportURL", "");
user_pref("app.update.auto", false);
user_pref("app.update.enabled", false);
user_pref("extensions.update.enabled", false);
user_pref("extensions.blocklist.enabled", false);
user_pref("extensions.pocket.enabled", false);
user_pref("dom.push.enabled", false);
user_pref("dom.push.connection.enabled", false);
user_pref("browser.newtabpage.activity-stream.feeds.telemetry", false);
user_pref("browser.newtabpage.activity-stream.telemetry", false);
user_pref("browser.newtabpage.activity-stream.feeds.snippets", false);
user_pref("browser.newtabpage.activity-stream.feeds.section.topstories", false);
user_pref("browser.newtabpage.activity-stream.showSponsored", false);
user_pref("browser.newtabpage.activity-stream.showSponsoredTopSites", false);

// --- Search is I2P Search only ---------------------------------------------
// Policies install I2P Search and hide every clearnet engine.  Disable search
// suggestions so a half-typed query is never sent anywhere.
user_pref("browser.search.suggest.enabled", false);
user_pref("browser.search.suggest.enabled.private", false);
user_pref("browser.urlbar.suggest.searches", false);
user_pref("browser.urlbar.suggest.quicksuggest.nonsponsored", false);
user_pref("browser.urlbar.suggest.quicksuggest.sponsored", false);
user_pref("browser.search.separatePrivateDefault", false);
user_pref("keyword.enabled", false);                  // .i2p names are URLs
user_pref("browser.fixup.alternate.enabled", false);

// --- Homepage / new tab -----------------------------------------------------
// I2P Search is the home page; the new tab page keeps LibreWolf's minimal
// search box, whose searches go to I2P Search (the only remaining engine).
user_pref("browser.startup.page", 1);
user_pref("browser.startup.homepage", "http://6tsr6ywacpcbec7ladmoenskxljz5lkkw6y2bsfplaiyb2whawmq.b32.i2p/");
user_pref("browser.newtabpage.enabled", true);
user_pref("browser.newtabpage.activity-stream.showSearch", true);

// --- Keep no destination history on the live session -----------------------
user_pref("browser.privatebrowsing.autostart", true);
user_pref("browser.cache.disk.enable", false);
user_pref("browser.cache.disk_cache_ssl", false);
user_pref("browser.cache.offline.enable", false);

// --- Eepsites are plain HTTP ------------------------------------------------
// LibreWolf enables HTTPS-Only by default, which rewrites http://site.i2p to
// https://site.i2p and breaks every eepsite.
user_pref("dom.security.https_only_mode", false);
user_pref("dom.security.https_only_mode_send_http_background_request", false);

// --- Fingerprinting and engine hardening -----------------------------------
user_pref("privacy.resistFingerprinting", true);
user_pref("privacy.trackingprotection.enabled", true);
user_pref("privacy.trackingprotection.socialtracking.enabled", true);
user_pref("webgl.disabled", true);
user_pref("javascript.enabled", true);
user_pref("network.IDN_show_punycode", true);
