"""Tarayıcı eklentisi sözleşme testleri."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extension"


class ExtensionContractTests(unittest.TestCase):
    def _manifest(self, browser: str) -> dict:
        return json.loads((EXT / browser / "manifest.json").read_text(encoding="utf-8"))

    def test_manifests_share_core_contract(self):
        chrome = self._manifest("chrome")
        firefox = self._manifest("firefox")
        self.assertEqual(chrome["manifest_version"], 3)
        self.assertEqual(firefox["manifest_version"], 3)
        self.assertEqual(chrome["name"], firefox["name"])
        self.assertEqual(chrome["version"], firefox["version"])
        self.assertEqual(chrome["permissions"], firefox["permissions"])
        self.assertEqual(chrome["host_permissions"], firefox["host_permissions"])
        self.assertEqual(chrome["icons"], firefox["icons"])
        self.assertEqual(chrome["content_scripts"], firefox["content_scripts"])
        self.assertEqual(chrome["action"], firefox["action"])
        self.assertEqual(chrome["background"]["service_worker"], "background.js")
        self.assertEqual(firefox["background"]["scripts"], ["background.js"])

    def test_manifest_differences_are_explicitly_limited(self):
        chrome = self._manifest("chrome")
        firefox = self._manifest("firefox")
        chrome_only = set(chrome) - set(firefox)
        firefox_only = set(firefox) - set(chrome)
        self.assertEqual(chrome_only, {"minimum_chrome_version"})
        self.assertEqual(firefox_only, {"browser_specific_settings"})
        chrome_common = {
            key: value
            for key, value in chrome.items()
            if key not in {"background", "minimum_chrome_version"}
        }
        firefox_common = {
            key: value
            for key, value in firefox.items()
            if key not in {"background", "browser_specific_settings"}
        }
        self.assertEqual(chrome_common, firefox_common)
        self.assertEqual(chrome["background"], {"service_worker": "background.js"})
        self.assertEqual(firefox["background"], {"scripts": ["background.js"]})
        self.assertEqual(chrome["minimum_chrome_version"], "102")
        self.assertEqual(
            firefox["browser_specific_settings"],
            {
                "gecko": {
                    "id": "videoavci@local",
                    "strict_min_version": "115.0",
                }
            },
        )

    def test_only_manifest_differs_between_browser_packages(self):
        chrome_dir = EXT / "chrome"
        firefox_dir = EXT / "firefox"
        chrome_files = {path.name for path in chrome_dir.iterdir() if path.is_file()}
        firefox_files = {path.name for path in firefox_dir.iterdir() if path.is_file()}
        self.assertEqual(chrome_files, firefox_files)
        for name in sorted(chrome_files - {"manifest.json"}):
            with self.subTest(file=name):
                self.assertEqual(
                    (chrome_dir / name).read_bytes(),
                    (firefox_dir / name).read_bytes(),
                )

    def test_security_pairing_contract(self):
        for browser in ("chrome", "firefox"):
            base = EXT / browser
            html = (base / "popup.html").read_text(encoding="utf-8")
            popup = (base / "popup.js").read_text(encoding="utf-8")
            background = (base / "background.js").read_text(encoding="utf-8")
            self.assertIn('id="securityCard"', html)
            self.assertIn('id="apiToken"', html)
            self.assertNotIn("requireToken", html)
            self.assertNotIn("requireToken", popup)
            self.assertIn("X-Abrek-Token", popup)
            self.assertIn("X-Abrek-Token", background)
            self.assertIn("settings.apiToken", background)
            self.assertIn("health.token_required && health.token_ok === false", popup)
            self.assertIn("reportApiError", popup)
            self.assertIn("needs-pairing", popup)

    def test_assets_exist_and_icons_are_sized(self):
        expected_assets = {
            "background.js",
            "content.js",
            "popup.js",
            "popup.html",
            "popup.css",
            "manifest.json",
            "icon16.png",
            "icon32.png",
            "icon48.png",
            "icon128.png",
        }
        for browser in ("chrome", "firefox"):
            base = EXT / browser
            self.assertTrue(expected_assets.issubset({path.name for path in base.iterdir()}))
            for size, filename in (
                (16, "icon16.png"),
                (32, "icon32.png"),
                (48, "icon48.png"),
                (128, "icon128.png"),
            ):
                with (base / filename).open("rb") as handle:
                    header = handle.read(24)
                self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                width, height = struct.unpack(">II", header[16:24])
                self.assertEqual((width, height), (size, size))

    def test_quality_options_are_consistent(self):
        content = (EXT / "chrome" / "content.js").read_text(encoding="utf-8")
        popup_html = (EXT / "chrome" / "popup.html").read_text(encoding="utf-8")
        popup_js = (EXT / "chrome" / "popup.js").read_text(encoding="utf-8")
        for browser in ("chrome", "firefox"):
            self.assertEqual(
                (EXT / browser / "content.js").read_text(encoding="utf-8"),
                content,
            )
            self.assertEqual(
                (EXT / browser / "popup.html").read_text(encoding="utf-8"),
                popup_html,
            )
            self.assertEqual(
                (EXT / browser / "popup.js").read_text(encoding="utf-8"),
                popup_js,
            )
        for quality in ("best", "2160", "1440", "1080", "720", "480", "audio"):
            self.assertIn(f"['{quality}',", content)
            self.assertIn(f'value="{quality}"', popup_html)
        for quality in ("2160", "1440", "1080", "720", "480"):
            self.assertIn(f"'{quality}': '{quality}p'", popup_js)
        self.assertIn("Videoyu indir", popup_html)
        self.assertIn("En iyi kalite (video + ses)", popup_html)
        self.assertIn("Videoyu indir", popup_js)
        self.assertIn("Videoyu indir", content)
        self.assertNotIn("⚡ En İyi", content)
        for browser in ("chrome", "firefox"):
            self.assertIn(
                "isJunkCapturedUrl",
                (EXT / browser / "popup.js").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "isJunkCapturedUrl",
                (EXT / browser / "content.js").read_text(encoding="utf-8"),
            )
        # Eklenti penceresinde kafa karıştıran manuel gönderim düğmeleri yok.
        for browser in ("chrome", "firefox"):
            popup = (EXT / browser / "popup.js").read_text(encoding="utf-8")
            html = (EXT / browser / "popup.html").read_text(encoding="utf-8")
            self.assertNotIn("sendItem", popup)
            self.assertNotIn("el('sendAll')", popup)
            self.assertNotIn("Tümünü gönder", html)
            self.assertNotIn(">Gönder<", popup)

    def test_extension_filters_subtitles_and_embed_pages(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertIn("SUBTITLE_PATH", background)
            self.assertIn("isMasterPlaylist", background)
            self.assertIn("ANA VİDEO", background)
            self.assertIn("/\\/embed(?:\\/|$)/i.test(pathname)", background)
            self.assertIn("message.kind || item.kind", background)

    def test_api_contract(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertIn("http://127.0.0.1:8765", background)
            for endpoint in ("/api/health", "/api/captures", "/api/download"):
                self.assertIn(endpoint, background)
        server = (ROOT / "core" / "server.py").read_text(encoding="utf-8")
        for endpoint in (
            "/api/health",
            "/api/captures",
            "/api/tasks",
            "/api/stats",
            "/api/download",
        ):
            self.assertIn(endpoint, server)

    def test_pending_retry_respects_capture_pause(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            retry_body = background.split("async function retryPending()", 1)[1]
            retry_body = retry_body.split("async function handleDetection", 1)[0]
            self.assertIn("isCapturePaused()", retry_body)

    def test_background_ignores_analytics_and_beacons(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertIn("JUNK_URL", background)
            self.assertIn("JUNK_HOSTS", background)
            self.assertIn("cdn-cgi", background)
            self.assertIn("google-analytics", background)
            should_ignore = background.split("function shouldIgnore(url)", 1)[1]
            should_ignore = should_ignore.split("function isVideoPageUrl", 1)[0]
            self.assertIn("JUNK_URL.test(url)", should_ignore)
            self.assertIn("JUNK_HOSTS.test(host)", should_ignore)
            # Eski geniş "cdn"/"play" eşleşmesi rum/log isteklerini yakalıyordu.
            self.assertNotIn("|media|cdn|m3u8|", background)
            self.assertNotIn("|play|master|", background)

    def test_firefox_ready_button_contract(self):
        source = (ROOT / "ui" / "extension.py").read_text(encoding="utf-8")
        self.assertIn("launch_firefox_ready", source)
        self.assertIn("extension.firefox_ready", source)
        self.assertIn("firefox_ready_button", source)
        self.assertIn("open_firefox_ready", source)
        launcher = (ROOT / "core" / "firefox_ready.py").read_text(encoding="utf-8")
        self.assertIn("/moz/addon/install", launcher)
        self.assertIn("temporary", launcher)
        self.assertIn("--install-geckodriver", launcher)

    def test_firefox_ready_button_passes_app_cfg_api_token(self):
        from ui import extension as extension_ui

        token = "T" * 32
        calls = {}

        class DummyCfg:
            def get(self, key, default=None):
                return token if key == "api_token" else default

        class DummyApp:
            cfg = DummyCfg()

            def post(self, fn):
                fn()

        class DummyThread:
            def __init__(self, target=None, **kwargs):
                calls["target"] = target

            def start(self):
                calls["target"]()

        page = object.__new__(extension_ui.ExtensionPage)
        page.app = DummyApp()
        page._launching_firefox = False
        page.firefox_ready_button = None
        page._finish_firefox_ready = lambda ok, value: calls.update(
            ok=ok, value=value
        )
        with (
            mock.patch.object(extension_ui.threading, "Thread", DummyThread),
            mock.patch.object(
                extension_ui,
                "launch_firefox_ready",
                return_value="videoavci@local",
            ) as launch,
        ):
            extension_ui.ExtensionPage.open_firefox_ready(page)

        launch.assert_called_once_with(progress=mock.ANY, api_token=token)
        self.assertTrue(calls.get("ok"))
        self.assertEqual(calls.get("value"), "videoavci@local")

    def test_popup_token_field_is_masked_and_toggleable(self):
        for browser in ("chrome", "firefox"):
            html = (EXT / browser / "popup.html").read_text(encoding="utf-8")
            popup = (EXT / browser / "popup.js").read_text(encoding="utf-8")
            css = (EXT / browser / "popup.css").read_text(encoding="utf-8")
            with self.subTest(browser=browser):
                self.assertIn('id="apiToken"', html)
                self.assertIn('type="password"', html)
                self.assertRegex(html, r'id="apiToken"[^>]*autocomplete="off"')
                self.assertIn('id="toggleToken"', html)
                self.assertIn("Erişim anahtarını göster", html)
                self.assertIn("Göster</button>", html)
                self.assertNotIn('type="text" id="apiToken"', html)
                self.assertIn("tokenToggle.addEventListener('click'", popup)
                self.assertIn("input.type = reveal ? 'text' : 'password'", popup)
                self.assertIn("reveal ? 'Gizle' : 'Göster'", popup)
                self.assertIn(".token-row", css)

    def test_extension_filters_private_and_loopback_hosts(self):
        popup = (EXT / "chrome" / "popup.js").read_text(encoding="utf-8")
        background = (EXT / "chrome" / "background.js").read_text(encoding="utf-8")
        for source in (popup, background):
            self.assertIn("function isPrivateHostname(hostname)", source)
            self.assertIn("function isSafeHttpUrl(url)", source)
            self.assertIn("function isPrivateIPv4(host)", source)
            self.assertIn("169 && b === 254", source)
            self.assertIn("100 && b >= 64 && b <= 127", source)
            self.assertIn("host.endsWith('.internal')", source)
        self.assertIn("function isHttp(url) {\n  return isSafeHttpUrl(url);", popup)
        self.assertIn("if (!item || !isHttp(item.url)) continue;", popup)
        self.assertIn("!item || !isHttp(item.url)", popup.split("async function downloadItem", 1)[1])
        self.assertIn("if (!isSafeHttpUrl(url)) return true;", background)
        self.assertIn("if (!isSafeHttpUrl(pageUrl)) return;", background)
        self.assertIn("if (!entry || !isSafeHttpUrl(entry.url)) continue;", background)

    def test_auto_send_is_respected_by_pending_retry(self):
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            retry_body = background.split("async function retryPending()", 1)[1]
            retry_body = retry_body.split("async function handleDetection", 1)[0]
            with self.subTest(browser=browser):
                self.assertIn("if (await isCapturePaused()) return;", retry_body)
                self.assertIn("if (settings.autoSend === false) return;", retry_body)
                self.assertLess(
                    retry_body.index("settings.autoSend === false"),
                    retry_body.index("postCapture(entry"),
                )
            page_body = background.split(
                "async function checkAndAddVideoPage", 1
            )[1].split("function classify(", 1)[0]
            self.assertIn("settings.autoSend !== false", page_body)
            self.assertIn("if (!isSafeHttpUrl(pageUrl)) return;", page_body)

    @unittest.skipUnless(shutil.which("deno"), "Deno yok")
    def test_deno_popup_private_host_classifier(self):
        popup = (EXT / "chrome" / "popup.js").read_text(encoding="utf-8")
        start = popup.index("function isPrivateIPv4(host)")
        end = popup.index("function isHttp(url)")
        helpers = popup[start:end]
        cases = {
            "safe": [
                "https://cdn.test/video.mp4",
                "http://8.8.8.8/video.mp4",
                "https://[2001:4860:4860::8888]/video.mp4",
                "https://video.example.com/watch?v=1",
            ],
            "blocked": [
                "http://localhost:8765/api/health",
                "http://127.0.0.1:8765/",
                "http://127.0.0.2/",
                "http://10.0.0.1/",
                "http://172.16.0.1/",
                "http://192.168.1.1/",
                "http://169.254.169.254/latest/meta-data/",
                "http://100.64.0.1/",
                "http://0.0.0.0/",
                "http://[::1]/",
                "http://[fe80::1]/",
                "http://[fc00::1]/",
                "http://[::ffff:127.0.0.1]/",
                "http://metadata.google.internal/",
                "http://printer.local/",
                "http://service.internal/",
                "http://2130706433/",
                "ftp://example.com/video.mp4",
                "javascript:alert(1)",
                "not a url",
            ],
        }
        script = helpers + "\nconst cases = " + json.dumps(cases) + ";\n"
        script += (
            "for (const url of cases.safe) {\n"
            "  if (!isSafeHttpUrl(url)) { console.error('expected safe', url); Deno.exit(1); }\n"
            "}\n"
            "for (const url of cases.blocked) {\n"
            "  if (isSafeHttpUrl(url)) { console.error('expected blocked', url); Deno.exit(1); }\n"
            "}\n"
        )
        result = subprocess.run(
            [shutil.which("deno"), "eval", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("deno"), "Deno yok")
    def test_deno_background_auto_send_and_private_filters(self):
        background = (EXT / "chrome" / "background.js").read_text(encoding="utf-8")
        harness = r"""
const store = { settings: { autoSend: true, quality: 'best' }, pending: [] };
const fetchCalls = [];
let health = { token_required: false, token_ok: true, capture_paused: false };
globalThis.fetch = async (url, options = {}) => {
  fetchCalls.push({ url: String(url), options });
  if (String(url).includes('/api/health')) {
    return { ok: true, status: 200, json: async () => health };
  }
  if (String(url).includes('/api/captures')) {
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  }
  return { ok: false, status: 404, json: async () => ({}) };
};
function clone(value) { return value === undefined ? undefined : JSON.parse(JSON.stringify(value)); }
globalThis.browser = {
  runtime: {
    lastError: null,
    onMessage: { addListener() {} },
    onInstalled: { addListener() {} },
    onStartup: { addListener() {} },
    sendMessage() { return Promise.resolve(); },
  },
  storage: {
    local: {
      async get(keys) {
        if (typeof keys === 'string') return { [keys]: clone(store[keys]) };
        const out = {};
        for (const key of keys || []) out[key] = clone(store[key]);
        return out;
      },
      async set(values) { Object.assign(store, clone(values)); },
      async remove(key) { delete store[key]; },
    },
    onChanged: { addListener() {} },
  },
  tabs: {
    async get(tabId) { return { id: tabId, url: 'https://www.youtube.com/watch?v=1', title: 'Test' }; },
    onRemoved: { addListener() {} },
    onUpdated: { addListener() {} },
  },
  webRequest: {
    onBeforeRequest: { addListener() {} },
    onHeadersReceived: { addListener() {} },
  },
  action: { async setBadgeText() {}, async setBadgeBackgroundColor() {} },
  alarms: { create() {}, onAlarm: { addListener() {} } },
};
"""
        checks = r"""
function assert(condition, message) {
  if (!condition) { console.error(message); Deno.exit(1); }
}

// Arka plan betiğinin açılıştaki retryPending çağrısının bitmesini bekle.
await new Promise((resolve) => setTimeout(resolve, 50));
fetchCalls.length = 0;

assert(shouldIgnore('http://127.0.0.1:8765/video.mp4') === true, 'loopback ignored');
assert(shouldIgnore('http://192.168.1.5/video.mp4') === true, 'private ignored');
assert(shouldIgnore('http://localhost/video.mp4') === true, 'localhost ignored');
assert(shouldIgnore('https://cdn.test/video.mp4') === false, 'public allowed');

// autoSend kapalıyken bekleyenler gönderilmez.
store.settings = { autoSend: false, quality: 'best' };
store.pending = [{ url: 'https://cdn.test/a.mp4', tabId: 1 }];
fetchCalls.length = 0;
await retryPending();
assert(!fetchCalls.some((call) => call.url.includes('/api/captures')), 'autoSend off sent pending');
assert(store.pending.length === 1, 'autoSend off dropped pending');

// Açıkken yalnızca güvenli adres gönderilir; özel ağ adresi kuyruktan atılır.
store.settings = { autoSend: true, quality: 'best' };
store.pending = [
  { url: 'https://cdn.test/a.mp4', tabId: 1 },
  { url: 'http://127.0.0.1/secret', tabId: 1 },
];
fetchCalls.length = 0;
await retryPending();
const posted = fetchCalls.filter((call) => call.url.includes('/api/captures'));
assert(posted.length === 1, 'expected one safe pending capture');
assert(posted[0].options.body.includes('https://cdn.test/a.mp4'), 'safe url missing');
assert(!posted[0].options.body.includes('127.0.0.1'), 'private url leaked');
assert(store.pending.length === 0, 'unsafe pending not dropped');

// autoSend kapalıyken yeni sayfa yakalaması gönderilmez.
store.settings = { autoSend: false, quality: 'best' };
fetchCalls.length = 0;
await checkAndAddVideoPage(7, 'https://www.youtube.com/watch?v=2', 'Video');
assert(!fetchCalls.some((call) => call.url.includes('/api/captures')), 'autoSend off sent page');
const saved = JSON.parse(JSON.stringify(store['tab:7']));
assert(saved.items.length === 1 && saved.items[0].sent === false, 'page capture not saved unsent');

// Özel ağdaki sayfa sayfa yakalaması olarak kaydedilmez.
await checkAndAddVideoPage(8, 'http://127.0.0.1/private', 'Private', true);
assert(store['tab:8'] === undefined, 'private page captured');

// autoSend açıkken sayfa yakalaması gönderilir.
store.settings = { autoSend: true, quality: 'best' };
fetchCalls.length = 0;
await checkAndAddVideoPage(9, 'https://www.youtube.com/watch?v=3', 'Video');
assert(fetchCalls.some((call) => call.url.includes('/api/captures')), 'autoSend on did not send page');
"""
        script = harness + "\n" + background + "\n" + checks
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.js"
            path.write_text(script, encoding="utf-8")
            result = subprocess.run(
                [shutil.which("deno"), "run", "--quiet", str(path)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_download_feedback_and_pairing_contract(self):
        for browser in ("chrome", "firefox"):
            base = EXT / browser
            html = (base / "popup.html").read_text(encoding="utf-8")
            popup = (base / "popup.js").read_text(encoding="utf-8")
            background = (base / "background.js").read_text(encoding="utf-8")
            content = (base / "content.js").read_text(encoding="utf-8")
            with self.subTest(browser=browser):
                self.assertIn('id="saveToken"', html)
                self.assertIn("Kaydet</button>", html)
                self.assertIn("async function applyTokenInput", popup)
                self.assertIn("saveTokenButton.addEventListener", popup)
                self.assertIn("Abrek Download uygulamasına ulaşılamadı", popup)
                self.assertIn("needsPairing: status === 403", background)
                self.assertIn("error.status = response.status", background)
                self.assertIn("data && data.error ? String(data.error) : ''", popup)
                self.assertIn("function requestDownload(url, quality, kind)", content)
                self.assertEqual(content.count("requestDownload("), 3)
                self.assertIn("resp.needsPairing", content)
                self.assertIn("Abrek Download: İndirme kuyruğuna eklendi.", content)
                self.assertIn("Abrek Download’a gönderilemedi", content)
                self.assertIn("Abrek Download’a ulaşılamadı. Uygulama açık mı?", content)
                self.assertIn("eşleştirmesi gerekli", content)
                # İndir düğmeleri artık yanıtı sessizce yutmuyor.
                self.assertNotIn(
                    "type: 'download-url', url: first.url, quality, kind: first.kind || 'direct' }).catch(() => {})",
                    content,
                )
                self.assertNotIn(
                    "type: 'download-url', url: item.url, quality, kind: item.kind || 'direct' }).catch(() => {})",
                    content,
                )

    @unittest.skipUnless(shutil.which("deno"), "Deno yok")
    def test_deno_download_url_reports_pairing_and_errors(self):
        background = (EXT / "chrome" / "background.js").read_text(encoding="utf-8")
        harness = r"""
let messageListener = null;
const store = {
  settings: { autoSend: true, quality: 'best', apiToken: 'bad-token' },
  'tab:5': {
    pageUrl: 'https://film.test/watch',
    pageTitle: 'Film',
    items: [{
      url: 'https://cdn.test/v.mp4',
      kind: 'direct',
      title: 'Film',
      pageUrl: 'https://film.test/watch',
      referer: 'https://film.test/watch',
      contentType: 'video/mp4',
      size: 12345,
    }],
  },
};
const fetchCalls = [];
globalThis.fetch = async (url, options = {}) => {
  fetchCalls.push({ url: String(url), options });
  if (String(url).includes('/api/health')) {
    return { ok: true, status: 200, json: async () => ({ token_required: true, token_ok: true, capture_paused: false }) };
  }
  if (String(url).includes('/api/captures')) {
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  }
  if (String(url).includes('/api/download')) {
    return { ok: false, status: 403, json: async () => ({ ok: false, error: 'Geçersiz veya eksik erişim tokeni.' }) };
  }
  return { ok: false, status: 404, json: async () => ({}) };
};
function clone(value) { return value === undefined ? undefined : JSON.parse(JSON.stringify(value)); }
globalThis.browser = {
  runtime: {
    lastError: null,
    onMessage: { addListener(fn) { messageListener = fn; } },
    onInstalled: { addListener() {} },
    onStartup: { addListener() {} },
    sendMessage() { return Promise.resolve(); },
  },
  storage: {
    local: {
      async get(keys) {
        if (typeof keys === 'string') return { [keys]: clone(store[keys]) };
        const out = {};
        for (const key of keys || []) out[key] = clone(store[key]);
        return out;
      },
      async set(values) { Object.assign(store, clone(values)); },
      async remove(key) { delete store[key]; },
    },
    onChanged: { addListener() {} },
  },
  tabs: {
    async get(tabId) { return { id: tabId, url: 'https://film.test/watch', title: 'Film' }; },
    onRemoved: { addListener() {} },
    onUpdated: { addListener() {} },
  },
  webRequest: {
    onBeforeRequest: { addListener() {} },
    onHeadersReceived: { addListener() {} },
  },
  action: { async setBadgeText() {}, async setBadgeBackgroundColor() {} },
  alarms: { create() {}, onAlarm: { addListener() {} } },
};
"""
        checks = r"""
function assert(condition, message) {
  if (!condition) { console.error(message); Deno.exit(1); }
}
await new Promise((resolve) => setTimeout(resolve, 50));
assert(typeof messageListener === 'function', 'message listener missing');
fetchCalls.length = 0;
const response = await new Promise((resolve) => {
  const keepOpen = messageListener(
    { type: 'download-url', url: 'https://cdn.test/v.mp4', quality: '1080' },
    { tab: { id: 5, url: 'https://film.test/watch', title: 'Film' } },
    resolve,
  );
  assert(keepOpen === true, 'download-url listener must keep channel open');
});
assert(response.ok === false, '403 reported as success');
assert(response.status === 403, 'status missing');
assert(response.needsPairing === true, 'needsPairing missing');
assert(response.error.includes('erişim tokeni'), 'server error detail missing');
const download = fetchCalls.find((call) => call.url.includes('/api/download'));
assert(download, 'download request not sent');
assert(download.options.headers['X-Abrek-Token'] === 'bad-token', 'token header missing');
const body = JSON.parse(download.options.body);
assert(body.quality === '1080', 'quality missing');
assert(body.page_url === 'https://film.test/watch', 'page_url missing');
assert(body.kind === 'direct', 'kind missing');
"""
        script = harness + "\n" + background + "\n" + checks
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.js"
            path.write_text(script, encoding="utf-8")
            result = subprocess.run(
                [shutil.which("deno"), "run", "--quiet", str(path)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_dist_xpi_matches_firefox_extension_sources(self):
        xpi = ROOT / "dist" / "Abrek-Download-firefox.xpi"
        if not xpi.is_file():
            self.skipTest("dist XPI bu kopyada üretilmemiş (gitignore'lu çıktı)")
        source = EXT / "firefox"
        expected = {
            path.relative_to(source).as_posix(): path.read_bytes()
            for path in sorted(source.rglob("*"))
            if path.is_file() and not path.name.startswith(".")
        }
        import zipfile

        with zipfile.ZipFile(xpi) as archive:
            names = {item.filename for item in archive.infolist() if not item.is_dir()}
            self.assertEqual(names, set(expected))
            for name, data in expected.items():
                with self.subTest(name=name):
                    self.assertEqual(archive.read(name), data)

    def test_network_hooks_cover_object_and_iframe_requests(self):
        expected = "types: ['media', 'xmlhttprequest', 'other', 'object', 'sub_frame']"
        for browser in ("chrome", "firefox"):
            background = (EXT / browser / "background.js").read_text(encoding="utf-8")
            self.assertEqual(background.count(expected), 2)


if __name__ == "__main__":
    unittest.main()