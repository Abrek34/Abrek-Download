# Sürüm Notları

## 1.19.2 — 2026-12-19

### “Firefox'u hazır aç” otomatik token eşleştirmesi düzeltmesi

- **Kök neden:** 1.19.1'de arayüzden başlatılan “Firefox'u hazır aç” akışı API
  token'ını `app.config` üzerinden okumaya çalışıyordu; uygulamada yapılandırma
  nesnesinin adı `app.cfg`. Token boş kaldığı için otomatik eşleştirme sessizce
  atlanıyor ve yeni açılan geçici Firefox eklentisi 403 alıyordu.
- **Düzeltme:** Arayüz artık token'ı `app.cfg` üzerinden okuyup
  `launch_firefox_ready` çağrısına aktarıyor. Boş/eksik token durumunda
  `_pair_extension_token_safe` sessiz kalmak yerine token değerini içermeyen
  uyarı günlüğü yazıyor.
- **Testler:** Arayüzün `app.cfg` içindeki token'ı başlatma çağrısına aktardığını
  doğrulayan regresyon testi ve boş/geçersiz token günlüklemesi testi eklendi.

## 1.19.1 — 2026-12-19

### Firefox eklentisi eşleştirme ve indirme geri bildirimi düzeltmeleri

- **Kök neden:** 1.19.0'da yerel API token zorunlu oldu; “Firefox'u hazır aç”
  geçici profille yeni eklenti kurduğunda eklentinin `storage.local` ayarlarında
  `apiToken` yoktu. Eklentinin tüm API istekleri 403 alıyor, sayfa üstündeki
  indirme düğmeleri de yanıtı sessizce yuttuğu için kullanıcı hiçbir tepki
  görmüyordu.
- **Otomatik eşleştirme:** `launch_firefox_ready` artık geçerli API token'ı
  yeni açılan Firefox'un geçici eklentisine WebDriver üzerinden yazar. İşlem
  kullanıcının sekmesini değiştirmemek için ayrı bir sekmede yapılır ve sekme
  kapanır; zaten açık bir Firefox oturumu varsa (“hazır aç”) eşleştirme orada
  da yenilenir. Token günlüklere veya `firefox-ready.json` durumuna yazılmaz.
- **Eklenti arayüzü:** Ayarlar’dan kopyalanan erişim anahtarı için ayrı
  “Kaydet” düğmesi ve Enter desteği eklendi; anahtar girerken sayfa sürekli
  yeniden çizilmez, odak kaybı olmaz. Sağlık denetimi “Eşleştirme gerekli”,
  “Anahtar geçersiz” ve “Uygulama kapalı” durumlarını ayırır; 403 dışındaki
  sunucu hatalarında ayrıntı gösterilir.
- **Sayfa içi geri bildirim:** Sayfadaki “Videoyu indir”/“İndir” düğmeleri
  artık kuyruğa ekleme, zaten kuyrukta olma, eşleştirme gerekli ve ulaşılamadı
  sonuçlarını toast ile bildirir; hata yanıtını sessizce yutmaz.
- **Sürüm ve paket:** Chrome/Firefox eklentileri 1.2.5 sürümüne yükseltildi,
  `dist/Abrek-Download-firefox.xpi` yeniden üretildi. Yeni regresyon testleri
  WebDriver eşleştirme akışını, sekme geri yüklemeyi, hata temizliğini ve
  eklentinin 403/yanıt davranışını kapsar.

## 1.19.0 — 2026-12-19

### Denetim raporu düzeltmeleri: SSRF sınırı, güvenli başlık aktarımı ve tedarik zinciri

- **SSRF ve ağ sınırı (P0-A):** Doğrudan indirici, HLS/DASH ayrıştırıcıları,
  `yt-dlp` ve `ffmpeg` yedekleri tüm hedefleri `core/netguard.py` üzerinden
  doğrular; her yönlendirme adımı yeniden denetlenir ve DNS yanıtı bağlantı
  boyunca sabitlenir. Alt süreçler için `core/guard_proxy.py` loopback
  HTTP/CONNECT proxy'si eklendi: hedef host doğrulanır, sabit çözülen IP'ye
  bağlanılır, isteğe bağlı upstream HTTP/SOCKS proxy zinciri kurulur,
  `CONNECT` yanıtıyla erken gelen baytlar korunur ve hassas başlıklar
  (Referer/Cookie) argv'ye girmeden enjekte edilir. HTTPS'te başlık
  enjeksiyonu gerektiğinde `openssl` ile geçici CA/leaf sertifikası üretilir
  ve ffmpeg'e yalnızca `-ca_file` verilir. `safe_subprocess_env` proxy
  ortam değişkenlerini temizler. `core/sniff.py` ayrıştırıcıları ile
  `manager` yedek adayları özel/loopback adresleri reddeder; `ffmpeg`
  girdilerine `-protocol_whitelist http,https,tcp,tls,crypto,httpproxy`
  eklendi.
- **Kırıcı değişiklik — eski boş API token'ı (P0-B):** Eski ayar dosyalarında
  erişim anahtarı boş veya geçersizse uygulama açılışta güvenli rastgele bir
  anahtar üretip `config.json` dosyasına kaydeder; boş token artık erişim
  açmaz. Tokensiz yerel API kullanan otomasyonların `X-Abrek-Token` başlığına
  güncel anahtarı eklemesi ve tarayıcı eklentisinin yeni anahtarla
  eşleştirilmesi gerekir. Ayrıntılar README'deki “Erişim anahtarı
  (eşleştirme)” bölümündedir.
- **API köprüsü ve eklenti güvenliği (P0-B, P1-7, P2-6):** Yerel API
  yalnızca izinli `Host`/`Origin` değerlerini kabul eder; CORS başlıkları
  daraltılır, `/api/health` yalnızca `token_required`/`token_ok` döndürür; özel
  GET uçları ve yazma işlemleri token ister, boş/eski token yapılandırması
  fail-closed davranır. Eklenti
  popup'ındaki token alanı `type="password"` + göster/gizle oldu; background
  ve popup özel/loopback adresleri yakalamadan önce eler, `autoSend`
  kapalıyken bekleyen kayıtları kendiliğinden göndermez. Chrome/Firefox
  eklentileri 1.2.4 sürümüyle eşitlendi ve `dist/Abrek-Download-firefox.xpi`
  yeniden üretildi.
- **Gizli bilgilerin süreç argümanlarından çıkarılması (P1-5, P1-6):**
  `yt-dlp` çağrılarında Referer gibi hassas başlıklar argv yerine 0600
  izinli geçici `--config-locations` dosyasıyla verilir; çerez yalnızca dosya
  yolu olarak aktarılır, kullanıcı proxy kimlik bilgileri yalnızca guard
  proxy içinde kalır. Uzak YouTube bileşenleri (`--remote-components`)
  varsayılan olarak kapalıdır; yalnızca ayarlardan açıkça izin verilip SSL
  doğrulaması açıkken kullanılır. `ffmpeg` komutlarındaki başlık/proxy
  değerleri de günlüklerde maskelenir.
- **Bütünlük doğrulaması (P1-2, P2-1):** Doğrudan indirici sunucunun
  `Content-MD5`, `ETag`, `Content-Length` ve `Content-Range` değerlerini
  parça ve yanıt düzeyinde doğrular; yarım/uyumsuz parçalar
  `TransientDownloadError` ile yeniden denenir, birleştirme sonunda boyut +
  MD5 + SHA-256 denetlenir ve uyuşmazlıkta geçici/yarım dosyalar temizlenir.
  Ağ/akış hataları `urllib3` istisnalarından `DownloadError` türevlerine
  eşlenir; işçi ve tek parça indirme hata yolları bu eşlemeyi kullanır.
- **Günlük ve dosya izinleri (P1-3, P2-4):** Günlük dizini 0700, dosyaları
  0600 izinle oluşturulur; tüm günlük çıktısı URL kullanıcı bilgisi, hassas
  sorgu parametreleri, yol belirteçleri ve satır içi/quotelanmış
  `Authorization`, `Cookie`, `X-Abrek-Token`, `X-API-Key` başlıklarını
  maskeleyen ortak formatter'dan geçer. `redact_url`/`redact_text`
  genişletildi; yönetici hata mesajları redakte edilerek göreve ve günlüğe
  yazılır. Çerez dosyası okuma symlink, düzenli olmayan dosya, 0/aşırı boyut,
  grup/diğer yazılabilir izin ve yabancı sahiplik durumlarında reddedilir;
  dünya tarafından okunabilir çerez dosyası için yol veya içerik sızdırmayan
  bir kez uyarı günlüğü üretilir.
- **Çerez politikası (P1-1):** `requests.Session` tabanlı istemciler
  `StrictCookieSession` kullanır; host-only çerezler alt alan adlarına
  gönderilmez ve her istek/yönlendirmede çerez başlığı sıkı politikayla
  yeniden hesaplanır. `direct`, `sniff`, `fallback` ve `manager` ortak
  yükleyiciyi paylaşır.
- **Kurulum arayüzü süreç yönetimi (P1-4):** `install_gui.py` alt süreci
  yeni oturumda başlatır; pencere kapatılırken süreç grubuna `SIGTERM`,
  gerekirse `SIGKILL` gönderilir ve çıktı akışı kapatılır; torun süreçler
  öksüz kalmaz.
- **Tedarik zinciri (P1-8, P2-3):** `requirements.txt` doğrudan bağımlılıkları
  tam sürümle sabitler; `requirements.lock` tüm doğrudan/dolaylı paketleri
  sürüm + SHA-256 hash ile kilitler. `deps.sh`, `guncelle.sh`,
  `manager.update_ytdlp` ve CI yalnızca kilit dosyasını `--require-hashes
  --only-binary=:all: --no-deps` ile kullanır; eksik/symlink/bozuk kilit
  reddedilir. Geckodriver arşivleri platforma göre sabit SHA-256 ile
  doğrulanır; XPI paketleme symlink, gizli dosya, `__pycache__` ve kaynak
  dizini dışına çıkan yolları atlar.
- **Sağlamlaştırma ve test kapsamı (P2-2, P2-5, P2-7, P2-8):**
  `ui/theme.py` modül yüklemesinde `globals()` kullanmadan açık palet
  atamalarına geçti; tema okuma hataları daraltıldı. Test paketi 620 teste
  çıkarıldı: SSRF/yönlendirme/guard proxy, HTTPS MITM + gerçek `ffmpeg`
  `-ca_file` indirmesi, çerez politikası ve dosya izinleri, bütünlük/parça
  hataları, günlük redaksiyonu, kurulum süreç grupları, uzak bileşen
  etkileşimi, yt-dlp argv sızıntıları, eklenti JS davranışları (Deno),
  CLI/örnek kilidi/API hata yolları, resume/worker/merge akışları ve kilitli
  bağımlılık kurulumu regresyon testleriyle doğrulandı. Ölçülen kapsam
  `app.py` ~%29, `core/direct.py` ~%74, `core/ytdlp.py` ~%90 ve genel ~%60'a
  yükseldi. Yerel CI iş akışı kilitli bağımlılık kurulumu ve JavaScript
  denetimlerini içerir.

## 1.18.1 — 2026-12-18

### Eksik sistem araçlarının otomatik kurulumu, ortak `deps.sh` ve sağlamlaştırılmış kurulum akışı

- **Ortak bağımlılık betiği (`deps.sh`):** Tüm Python modül listesi
  (`yt_dlp`, `requests`, `socks`, `imageio_ffmpeg`, `PIL`, `pystray`, `six`,
  `Xlib`, `brotli`, `mutagen`, `Cryptodome`, `websockets`, `yt_dlp_ejs`),
  eksik modül denetimi (`abrek_python_deps_check`), pip ile kurulum/güncelleme
  (`abrek_install_python_requirements`, ek pip seçenekleri aktarılabilir) ve
  `curl` → `wget` → Python `urllib` sıralı indirme yardımcısı
  (`abrek_download_file`) tek yerde toplandı. `install.sh`, `install-gui.sh`,
  `baslat.sh` ve `guncelle.sh` bu ortak yardımcıları kullanır;
  `core/installer.py` içindeki `REQUIRED_PYTHON_MODULES` listesiyle paritesi
  testle sabitlendi.
- **Sistem araçları denetimi ve paket eşlemesi:** `core/installer.py` içine
  `system_tools` denetimi eklendi: `curl`, CA sertifikaları (`SSL_CERT_FILE`
  ve yaygın dağıtım yolları), `xdg-utils` (`xdg-open`), `xdg-user-dirs`,
  `libnotify` (`notify-send`) ve PyGObject/Gio. Eksik araçlar `pacman`,
  `apt-get`, `dnf` ve `zypper` için dağıtıma uygun paket adlarına eşlenir
  (`python-gobject`/`python3-gi`/`python3-gobject`, `libnotify`/`libnotify-bin`/
  `libnotify-tools`); eksiklik `missing_system_packages` ve
  `dependencies_ready` hesabına yansır, kurulum sonrası araçlar yeniden
  doğrulanır. `install_gui.py` denetim sırasına `system_tools` eklendi;
  kurulum arayüzü metinleri Türkçe/İngilizce güncellendi.
- **Sağlamlaştırılmış kurulum akışı:** `install.sh --bootstrap` yalnızca
  kurulum arayüzü ön hazırlığını (eksik sistem araçları + `.venv` + Tkinter +
  Python paketleri) çalıştırır; `--prepare` tüm bağımlılıkları kurar. Eksik
  Python/Tkinter birlikte algılanıp kurulur; paket kurulumu sonrası her araç
  doğrulanır. Deno resmî `dl.deno.land` zip arşivinden `abrek_download_file`
  ile indirilip Python `zipfile` ile `~/.deno/bin/deno` altına çıkarılır ve
  `~/.local/bin/deno` bağlantısı oluşturulur; artık `unzip`/`7z` gerekmez.
  Sürüm dosyası okuma satırı satır sonu olmayan/CRLF yanıtlarında da güvenli
  hale getirildi, deno kurulumu `deno --version` ile doğrulanır.
- **Kurulum arayüzü başlatıcı ve CLI kipleri:** `install-gui.sh` artık root
  çalıştırmaz; `deps.sh` üzerinden bozuk `.venv` onarımı ve Python paket
  kurulumu yapar, eksik sistem araçları/Tkinter/Python için
  `install.sh --bootstrap` çağırır. Grafik oturum yoksa kullanıcı olarak
  `install.sh --all --prepare` terminal kurulumuna geçer. `install_gui.py`
  Tkinter/temayı yalnızca arayüz açılırken yükler; `--detect`, `--help` ve
  `--version` kipleri Tkinter veya `.venv` olmadan da çalışır. `kurulum.sh`
  doğrudan `install-gui.sh`'e devreder. `install_gui.py` pencere en küçük
  boyutu artırıldı ve yardım çıktısı genişletildi.
- **Bağımlılık tanımları ve belgeler:** `requirements.txt` içinde
  `yt-dlp[default]>=2026.10.26` kullanılır. README sürümü 1.18.1'e, kurulum
  bölümü yeni sistem araçları, `deps.sh`, `--bootstrap` ve doğrulama
  komutlarına göre güncellendi; CI `bash -n` listesine `deps.sh` eklendi.
- **Güvenlik sağlamlaştırması:** Tüm HTTP istekleri `core/netguard.py`
  içindeki `open_safe`/`safe_get` üzerinden yapılır; yönlendirmeler otomatik
  izlenmez, her adım `validate_url(resolve=True)` ile doğrulanır ve özel ağa
  yönlendiren zincirler engellenir. DASH/MPD XML ayrıştırmasında DTD ve
  ENTITY bildirimleri reddedilir. Geckodriver sabit sürüme (v0.37.1) ve sürüm
  çıktısı denetimine bağlanır; deno arşivi SHA-256 doğrulanır; tar/zip
  arşivlerinde üye sayısı, açılmış boyut ve yol geçişi sınırları uygulanır.
  XPI paketlerinde `META-INF/manifest.mf` ile eşleşmeli `.sf`/`.rsa` imza
  çifti, eklenti kimliği, yinelenen üye ve boyut sınırları denetlenir. JS
  çalışma zamanı kurulumu artık `curl | sh` yerine `install.sh --prepare`
  çağırır. `core/direct.py`, `core/fallback.py` ve `core/ytdlp.py` kullanıcı
  metinleri Türkçe/İngilizce yerelleştirmeye taşındı; `probe._probe_with_ytdlp`
  düzeltildi.
- **Python 3.11 ve başsız kurulum:** Uygulama en az Python 3.11 ister; `deps.sh`
  ve `install.sh` eski sürümleri anlaşılır bir hatayla reddeder, CI matrisine
  Python 3.11 eklendi. `install_gui.py` grafik oturum yokken dağıtım/pencere
  hatası yerine yerelleştirilmiş bir hata mesajıyla çıkar; `installer_strings.py`
  içinde `cli.*` anahtarları Türkçe/İngilizce eklendi.
- **Testler:** Toplam 476 test (SSRF yönlendirme/güvenli hedef zincirleri,
  DTD/ENTITY reddi, XPI imza/arşiv sınırları, deno/geckodriver sabit sürüm
  doğrulaması, `_probe_with_ytdlp`, Python 3.11 kabulü/3.10 reddi ve başsız
  `install_gui.py` çıktısı dahil). Dil dosyaları (572 anahtar) ve kurulum
  arayüzü metinleri (92 anahtar) TR/EN parite testinden geçer.

## 1.18.0 — 2026-12-18

### Güvenli eşleştirme, sessiz video politikası, ölçülmüş adaptif motor ve CI

- **İlk kurulumda otomatik erişim anahtarı:** Ayar dosyası henüz yokken
  uygulama ilk açıldığında `secrets.token_urlsafe(24)` ile rastgele bir API
  token'ı üretip `config.json` dosyasına kaydeder. Eski ayar dosyalarında
  token boşsa geriye uyumluluk için boş bırakılır; kullanıcı Ayarlar'daki
  **Yeni anahtar üret** / **Kopyala** düğmeleriyle güvenli varsayılana
  geçebilir. `Config.ensure_api_token()` ve en az 8 karakterlik
  `API_TOKEN_MIN_LENGTH` denetimi eklendi.
- **Eşleştirme deneyimi:** Popup'taki yanıltıcı **Erişim tokeni zorunlu kıl**
  onay kutusu kaldırıldı (yalnızca kaydediliyordu, istek başlığını veya
  doğrulamayı etkilemiyordu). Eklenti popup'ı ve arka planı token'ı
  `X-Abrek-Token` başlığıyla gönderir; `GET /api/health` yalnızca
  `token_required` ve `token_ok` durumunu döndürür, token'ın kendisini asla
  sızdırmaz. Token eklemez veya yanlışsa popup **Eşleştirme gerekli**
  uyarısı verir, Güvenlik alanını vurgular; HTTP 403 yanıtı da aynı yönlendirmeyi
  gösterir. İkinci örnek bağlantı kuyruğu (`queue_url_via_api`) artık yapılandırılmış
  token'ı başlığa ekler; böylece token korumalı yeni kurulumlarda da çalışır.
- **Sessiz video politikası:** Yeni `allow_silent_video` ayarı (varsayılan
  kapalı) Ayarlar'a eklendi. Açıkken yalnızca görüntüsü olan video çıktılarında
  ses akışı zorunluluğu kaldırılır ve günlüğe bilgilendirme yazılır. Yalnızca ses
  kalitesi seçilen görevler ses akışı olmadan tamamlanmaz; sayfa/HLS/DASH
  çıktılarında görüntü akışı yine zorunludur. Yedek ffmpeg indirici tek akışlı
  indirmelerde bu ayarı dikkate alır; ayrı görüntü+ses birleştirme ve ses
  indirme yolları ses akışı istemeye devam eder.
- **Adaptif motor ölçümü ve kalibrasyon:** Kontrollü loopback HTTP Range
  sunucusuyla 1 GiB dosya üzerinde bağlantı/gecikme/hız ölçümü yapan
  `tools/benchmark_adaptive.py` eklendi. Bağlantı başına 800 Mbit/s sınırla
  0 ms gecikmede 1/4/8 bağlantı ~800/~2870/~5100 Mbit/s, 600 ms gecikmede
  ~719/~2050/~3000 Mbit/s verdi; mevcut bağlantı eşikleri korundu. Ölçüm ayrıca
  `_adaptive_chunk_size()` sonucunun `iter_content` çağrısında yalnızca bir kez
  hesaplandığı için parça boyutunun yanıt boyunca 128 KiB'de kaldığını gösterdi.
  Yeni `_iter_content()` ham akışı her okumada güncel hızla 128/256/512 KiB
  arasında yeniden seçer; testte ve 1 GiB ölçümünde 128 → 512 KiB geçişi
  doğrulandı.
- **Tepsi yedekleri için test edilebilir seçim:** pystray arka uç adı/menü
  yeteneği (`_pystray_backend_name`, `_pystray_has_menu`) ve "kapatınca tepsiye
  gizle" kararı (`should_hide_to_tray`) ayrı yardımcılara çıkarıldı. Birim
  testleri varsayılan içe aktarmanın başarısını, `gtk` → `xorg` düşüşünü,
  `PYSTRAY_BACKEND`/`GDK_BACKEND` değişkenlerinin geri yüklenmesini, `DISPLAY`
  yokken X11 arka uçlarının denenmemesini, menüsüz `xorg` tepsisinde güvenli
  kapanmayı ve yerel SNI başarısızlığında pystray'e düşülmesini kapsar.
- **Eklenti manifest sözleşmesi:** Chrome ve Firefox paketlerindeki ortak
  dosyaların bayt düzeyinde aynı olduğu ve `manifest.json` farklarının yalnızca
  Chrome `background.service_worker` + `minimum_chrome_version` ile Firefox
  `background.scripts` + `browser_specific_settings.gecko` alanlarından
  oluştuğu testle sabitlendi.
- **CI:** `.github/workflows/ci.yml` Python 3.13 ve 3.14 matrisiyle tüm test
  paketini, çerez/eklenti sözleşme testlerini, `compileall` ve betiklerde
  `bash -n` kontrollerini; Deno kurulumuyla eklenti JavaScript denetimini
  çalıştırır.
- **Testler:** Toplam 437 test (önceki 398'e ek olarak token otomatik üretimi/
  eşleştirme, sessiz video kabulü ve yedek politikası, adaptif parça boyutu,
  tepsi yedek seçimi, manifest sözleşmesi ve ikinci örnek token başlığı
  testleri). Yeni dil anahtarları Türkçe/İngilizce parite testine eklendi.

## 1.17.0 — 2026-12-18

### Güvenlik, akıllı indirme motoru, DASH algılama ve istatistik merkezi

- **SSRF koruması:** Yeni `core/netguard.py` modülü indirme, yakalama ve sayfa
  tarama adreslerini denetler. `localhost`, loopback, özel ağ (10/8, 172.16/12,
  192.168/16), link-local, CGNAT, metadata hostları ve DNS üzerinden bu
  adreslere çözülen sunucular varsayılan olarak engellenir. Bilinçli LAN/NAS
  indirmeleri için Ayarlar'da **Yerel ağ indirmelerine izin ver** seçeneği
  eklendi (varsayılan kapalı). Yönlendirme (redirect) sonrası hedefler de
  denetlenir; engellenen görevler kalıcı hata alır ve otomatik yeniden
  denenmez.
- **Yerel API sağlamlaştırması:** `X-Abrek-Token` karşılaştırması
  `hmac.compare_digest` ile sabit zamanlı yapılıyor. İstemci başına token
  kovası tabanlı hız sınırı eklendi (aşımda HTTP 429). Negatif
  `Content-Length` değerleri reddediliyor, gövde boyutu ve JSON türü
  denetleniyor.
- **Günlük gizliliği:** URL içindeki kullanıcı bilgileri ve `token`, `sig`,
  `expires`, `key`, `auth`, `session`, `hdnts`, `access_token` gibi hassas
  sorgu parametreleri günlüklerde, görev hata metinlerinde ve görev günlük
  kuyruğunda `***` ile maskeleniyor. Hassas başlık satırları da maskelenir.
- **Adaptif indirme motoru:** Bağlantı sayısı dosya boyutu, ölçülen probe
  gecikmesi ve gözlenen hıza göre seçilir (`adaptive_connection_count`).
  Yeniden deneme beklemeleri üstel geri çekilme + jitter kullanır ve sunucunun
  `Retry-After` değerine saygılıdır. 429/503 yanıtlarında tüm parçacıklar ortak
  bekleme süresine uyar. Hız sınırı artık eşzamanlı doğrudan indirmeler
  arasında paylaştırılır (`SharedRateLimiter`), böylece toplam hız ayarı aşılmaz.
- **Birleştirme bütünlüğü:** Parçalar birleştirildikten sonra boyut beklenenle
  karşılaştırılmadan önce parça klasörü silinmiyor; boyut uyuşmazsa bozuk hedef
  dosya ve eski `.sha256` yan dosyası kaldırılıyor, parçalar yeniden deneme için
  korunuyor. Başarılı birleştirmede çıktı `fsync` + atomik `os.replace` ile
  yazılıyor.
- **DASH MPD ayrıştırma:** `parse_dash_manifest` / `fetch_dash_candidates`
  MPD içindeki `BaseURL` tabanlı video ve ses temsillerini kalite tercihine
  göre eşleştirir; `ContentProtection` (DRM) içeren manifestler atlanır. DASH
  adayları yedek indirme akışına bağlandı. Sayfa taramasında reklam, analitik,
  izleme ve altyazı adresleri ayıklanır; uzantısı gerçekten medya olan reklam
  CDN adresleri düşük puanla korunur.
- **Görev önceliği:** `DownloadTask.priority` (`high`/`normal`/`low`) eklendi.
  Zamanlayıcı kuyruğu önceliğe göre sıralar; görev kartındaki "⋯" menüsünden
  ve `POST /api/tasks/<id>/priority` ucu ile değiştirilebilir. `POST
  /api/download` isteğe bağlı `priority` alanını kabul eder.
- **Kalıcı istatistik deposu:** `core/stats.py` günlük/haftalık/aylık indirme
  miktarlarını, tamamlanan/hata sayılarını, başarı oranını ve en yüksek hızı
  `stats.json` dosyasında tutar. İndirilenler sayfasında bugünkü miktar, en
  yüksek hız, başarı oranı ve son ~1 dakikalık canlı hız grafiği gösterilir.
- **Türüne göre klasörleme:** İsteğe bağlı **Dosyaları türüne göre klasörle**
  ayarı tamamlanan dosyaları `Video`, `Audio`, `Images`, `Documents`, `Other`
  alt klasörlerine taşır; çakışmalarda benzersiz ad üretir ve `.sha256` yan
  dosyasını birlikte taşır. Yalnızca indirme klasörünün doğrudan içindeki
  dosyalara dokunur.
- **Sistem tepsisi ve arka plan modu:** Linux'ta önce yerel D-Bus
  **StatusNotifierItem + DBusMenu** köprüsü (`core/tray.py`) kullanılır;
  KDE Plasma ve GNOME'da Wayland/X11 üzerinde menülü çalışır. Gio veya
  oturum veriyolu yoksa `pystray` yedeği devreye girer; Ayatana AppIndicator
  paketi olmayan masaüstlerinde önce menülü `gtk` arka ucu, o da olmazsa
  yalnızca tıklamayla pencereyi gösteren `xorg` arka ucu denenir. `pystray`
  ve `Pillow` bağımlılıkları `requirements.txt` ile kurulum denetimlerine
  eklendi. Yeni **Pencereyi kapatınca sistem tepsisinde çalışmaya devam et**
  ayarı açıkken kapatma düğmesi pencereyi gizler, indirmeler arka planda
  sürer; tepsi menüsünde Göster, Klasörü aç, Tüm indirmeleri duraklat/sürdür
  ve Çıkış bulunur. Varsayılan kapalıdır; böylece kapatınca duraklatma
  davranışı korunur. `Ctrl+Q` ve tepsideki Çıkış her durumda uygulamayı
  kapatır. Tepsi menüsü sunulamıyorsa pencere normal kapanır.
- **Çerez sağlamlaştırması:** Host-only çerezlerin alt alan adlarına
  sızmaması için `DomainStrictNonDomain` politikası uygulandı; yol, `Secure`,
  süre ve domain eşleşmeleri için regresyon testleri eklendi.
- **Eklenti ve kurulum:** Eklenti (1.2.3) ve kurulum akışı yeniden denetlendi;
  eklenti DOM çıktılarında `textContent` kullanıyor, API token başlığını
  gönderiyor, bekleyen yakalama kuyruğu ve alarm ile yeniden deneme çalışıyor.
  `pystray` ve `Pillow` bağımlılıkları `requirements.txt` ile `install.sh` ve
  `core/installer.py` ortam denetimlerine eklendi; kurulum testleri buna göre
  güncellendi. Mevcut ayarlar, geçmiş ve eklenti davranışı korunuyor.
- **Testler:** Toplam 398 test (90 yeni test: netguard, redaksiyon, API hız
  sınırı/token/gövde/öncelik, adaptif bağlantı, jitter, paylaşımlı limiter,
  birleştirme bütünlüğü, DASH, junk filtre, istatistik deposu, öncelik,
  klasörleme, StatusNotifierItem/DBusMenu tepsi köprüsü ve çerez
  regresyonları).

## 1.16.5 — 2026-12-18

### Süresi dolan CDN/DASH adreslerinde sayfa yedeği

- **Sayfadan yt-dlp kurtarması:** Yakalanan imzalı CDN adresi (ör.
  `vd*.okcdn.ru/.../dash4_*.mpd`) HTTP 400/403 döndürdüğünde uygulama artık
  aynı görevin video sayfasını (`izlefilm.net/film/...` gibi) `yt-dlp` ile
  çözmeyi dener. Böylece `ok.ru/videoembed` gibi iframe'ler ve site
  çıkarıcıları üzerinden video indirilebilir; işlem başarılı olursa görev
  sayfa kaynağına geçirilir ve anlamlı başlık korunur.
- **Sahte `video.mov` adayı düzeltildi:** Sayfa tarayıcısı
  `<meta property="og:type" content="video.movie">` içindeki `.movie`
  sözcüğünden `video.mov` adresi üretmiyor; sayfa taraması yalnızca gerçek
  medya bağlantılarını deniyor.
- **Testler:** Sayfa yedeği, sayfa yedeği başarısız olunca taramaya devam ve
  `video.movie` sahte adayı testleri eklendi (toplam 308 test).

## 1.16.4 — 2026-12-18

### Tarayıcı eklentisi: tek "Videoyu indir" düğmesi ve video olmayan yakalamaların ayıklanması

- **Tek anlaşılır indirme düğmesi:** Eklenti penceresindeki sayfa düğmesi ve
  video üzerindeki menü artık **Videoyu indir** düğmesiyle en iyi video
  kaynağını (öncelikle ana HLS listesi) otomatik seçiyor. Kalite seçimi tek
  açılır listede; varsayılan **En iyi kalite (video + ses)**. Video üzerindeki
  menüde her bağlantı için 7 ayrı kalite düğmesi yerine tek kalite listesi +
  birincil düğme var.
- **Yanlış seçenekler ayıklandı:** Altyazı listeleri (`sublist_*.txt`, `.vtt`,
  `.srt` vb.) ve oynatıcı embed sayfaları (`/video/embed/...`) artık ne
  eklentide ne de uygulamanın yakalananlar listesinde video olarak
  görünüyor. Önceden ilk sıradaki altyazı/embed bağlantısı seçilince oluşan
  404 hataları bu yüzden ortadan kalkıyor.
- **Sıralama ve etiketler:** Ana HLS listesi **ANA VİDEO** olarak işaretlenip
  listenin başına alınıyor; eklenti listesinde sayfa bağlantısı, gerçek medya
  varsa gösterilmiyor. Eski sürümden kaydedilmiş video olmayan yakalamalar
  gerek uygulama gerekse eklenti tarafında süzülüyor.
- **Eklenti penceresi sadeleşti:** Her kartta yalnızca belirgin **İndir /
  Videoyu indir** düğmesi ve küçük **Bağlantıyı kopyala** bağlantısı var.
  Kafa karıştıran kart başına **Gönder** ve alttaki **Tümünü gönder**
  düğmeleri kaldırıldı; yakalananlar zaten otomatik olarak uygulamaya
  gönderiliyor.
- **Eski hatalı kayıtlar temizleniyor:** Eski eklentiden kuyrukta kalan
  altyazı/embed görevleri ve yakalamaları uygulama açılışında atılıyor; API
  üzerinden gelen video olmayan indirme istekleri de kuyruğa eklenmiyor.
- **Eklenti sürümü:** 1.2.3 (Firefox ve Chrome paketleri aynı).
- **Testler:** Altyazı/embed filtresi, eski kayıt temizliği, API koruması ve
  yeni düğme sözleşmesi testleri eklendi/güncellendi (toplam 305 test).

## 1.16.3 — 2026-12-18

### Hazır Firefox'a reklam engelleyicileri

- **AdGuard AdBlocker ve uBlock Origin otomatik kurulur:**
  **Eklenti → Firefox'u hazır aç** düğmesi artık Abrek eklentisiyle birlikte
  resmî AMO imzalı AdGuard AdBlocker ve uBlock Origin eklentilerini de aynı
  Firefox oturumuna geçici olarak yükler. XPI'ler `addons.mozilla.org`
  üzerinden indirilir, eklenti kimliği ve imzası doğrulanır ve
  `~/.local/state/videoavci/firefox-addons` altında önbelleğe alınır (7 gün).
- **Çevrimdışı/eksik eklenti davranışı:** Güncelleme indirilemezse geçerli
  önbellek kullanılır; bir engelleyici yine kurulamazsa tarayıcı diğer
  eklentilerle açılmaya devam eder ve durum arayüzde bildirilir.
- **Açık oturumu yükseltme:** 1.16.2 veya öncesinden açık kalmış hazır Firefox
  oturumuna düğmeye basıldığında eksik reklam engelleyicileri tarayıcıyı
  kapatmadan yüklenir; sonraki basışlarda yalnızca pencere öne getirilir.
- **Testler:** Reklam engelleyici indirme/doğrulama/önbellek, oturuma kurulum,
  kısmi kurulum ve açık oturumu yükseltme senaryoları eklendi (toplam 301 test).

## 1.16.2 — 2026-12-18

### Standart dışı HLS yayınları ve hata mesajları düzeltmeleri

- **HLS indirme düzeltildi:** `/m3u/<uzun-belirteç>` gibi `.m3u8` uzantısı
  olmayan ve `text/plain` içerik türüyle sunulan HLS listeleri artık
  indirilebiliyor. `ffmpeg` yedeği bu listelerde HLS demuxer'ını açıkça
  zorluyor ve uzantısız parça adreslerine izin veriyor
  (`-f hls -extension_picky 0 -allowed_segment_extensions ALL`).
- **WAF/404 düzeltmesi:** `yt-dlp` medya listelerini HTML `Accept` başlığıyla
  isteyince bazı CDN'ler 404 döndürüyordu; HLS/DASH/doğrudan medya
  görevlerinde `Accept: */*` gönderiliyor. HLS master listesi okumaları da
  aynı başlığı kullanıyor.
- **Okunur dosya adı ve başlık:** Generic HLS adreslerinde `yt-dlp`'nin URL
  belirtecini video başlığı sanması engellendi; yakalanan anlamlı başlık
  korunuyor ve indirilen dosya adına yansıtılıyor.
- **Doğru hata önerisi:** `ffmpeg` kurulu olduğu hâlde hata günlüğünde
  “FFmpeg” geçtiği için “ffmpeg eksik, kurulum çalıştırın” denmesi
  düzeltildi. Hata mesajlarındaki çok uzun URL ve belirteçler kısaltılarak
  bildirim ve ayrıntı ekranı okunur hâle getirildi.
- **Kuyruk durumu artık kalıcı:** Tamamlanan/hatalı görevler, ilerleme ve
  toplu eklenen bağlantılar kuyruk dosyasına gerçekten yazılıyor. Önceden
  bekleyen “değişti” işareti eksik olduğu için uygulama yeniden açıldığında
  tamamlanmış indirmeler yeniden kuyruğa dönebiliyordu; artık tamamlanan
  görev `completed` olarak kaydediliyor.
- **Testler:** Standart dışı HLS girdisi, `Accept` başlığı, başlık koruma,
  hata kısaltma, hata önerisi ve kuyruk kalıcılığı için testler eklendi
  (toplam 292 test).

## 1.16.1 — 2026-12-18

### Kurulum betiği ve sistem paketleri düzeltmeleri

- **Eksik Tkinter artık gerçekten kuruluyor:** `install.sh --prepare` ve kurulum
  arayüzü, sistem Tkinter'ını yerel Tk yedeğinden (`~/.local/opt/tk`)
  bağımsız olarak denetler. Yerel yedek varken eksik `tk` paketi atlanmaz;
  sistem paketi yöneticisiyle (pacman/apt/dnf/zypper) kurulur.
- **Sudo/pkexec yetkisi:** Kurulum önce önbellekteki `sudo` yetkisini dener,
  terminalde `sudo` parola sorar, masaüstü/GUI kurulumunda `pkexec` (polkit)
  penceresi açar. Komutlar tam yol ile çalıştırılır.
- **Bayat pacman kilidi:** `/var/lib/pacman/db.lck` kalmış ve çalışan paket
  yöneticisi yoksa kilit, kurulumla aynı yetki isteminde otomatik temizlenir.
- **Yanlış başarı yok:** Sistem paketi kurulumu iptal edilir veya başarısız
  olursa `install.sh` artık sıfır olmayan kodla çıkar ve gereken `sudo`
  komutunu yazar; “Tüm bağımlılıklar hazır” demez. Kurulum arayüzü de hatayı
  gösterir.
- **Testler:** Sistem Tkinter denetimi, yerel Tk yedeği uyarısı, başarılı/başarısız
  kurulum akışı ve bayat pacman kilidi temizliği için testler eklendi
  (toplam 282 test).

## 1.16.0 — 2026-12-18

### Firefox'u tek düğmeyle eklenti hazır açma

- **Yeni düğme:** **Eklenti → Firefox** kartına **Firefox'u hazır aç** düğmesi
  eklendi. Düğme, Firefox'u Abrek Download eklentisi yüklenmiş olarak açar;
  kullanıcının `about:debugging` sayfasında gezmesi veya eklentiyi elle
  yüklemesi gerekmez.
- **Geçici eklenti yükleme:** Arka planda geckodriver WebDriver API'si
  kullanılır; `dist/Abrek-Download-firefox.xpi` oluşturulup Firefox'a geçici
  eklenti olarak yüklenir ve yeni sekme açılır. Eklenti `videoavci@local`
  kimliğiyle çalışır.
- **Tekrar tıklama güvenliği:** Firefox zaten bu yolla açıksa ikinci tıklama
  yeni pencere/süreç başlatmaz; mevcut oturumu öne getirir ve durumu bildirir.
  Eski veya bozuk oturum kayıtları otomatik temizlenir.
- **Kullanıcı düzeyinde geçici çözüm:** Geckodriver sistemde yoksa
  `~/.local/state/videoavci/bin/geckodriver` altına otomatik indirilir;
  yönetici izni gerekmez. Sistemdeki geckodriver veya `ABREK_GECKODRIVER`
  ortam değişkeni önceliklidir.
- **Kuruluma dahil:** `./install.sh --prepare` ve kurulum arayüzündeki
  **Kur** işlemi artık geckodriver'ı da kurar; kurulum arayüzünde yeni bir
  denetim satırı gösterilir. İndirme başarısız olursa uygulama düğmeye
  basıldığında yeniden dener.
- **Anlaşılır hata ve temizlik:** Geçersiz/bozuk Firefox çalıştırılabilir
  dosyaları elenir; oturum açılamazsa geçici WebDriver oturumu ve geckodriver
  süreci temizlenir. Başarısızlıkta kullanıcıya Türkçe/İngilizce açıklayıcı
  ileti gösterilir.
- **Arayüz geri bildirimi:** İşlem sırasında düğme durumu ve metni canlı
  güncellenir (“Firefox hazırlanıyor…”); başarıda bildirim gösterilir.
- **Testler:** Geckodriver keşfi/doğrulaması, mimariye göre indirme adresi,
  XPI paketleme, WebDriver oturum kurulumu, hata temizliği, arayüz sözleşmesi
  ve dil anahtarları için yeni testler eklendi.

## 1.15.0 — 2026-12-17

### Kurulumda tüm bağımlılıklar otomatik kurulur

- **Tek tıkla tam kurulum:** Kurulum arayüzünde **Kur** düğmesine basıldığında
  eksik sistem paketleri (ffmpeg, ffprobe, Tkinter, Python/sanal ortam
  bileşenleri), Python paketleri (`yt-dlp`, `requests[socks]`,
  `imageio-ffmpeg`) ve JavaScript çalışma zamanı (deno) otomatik kurulur.
  Sistem paketleri için terminalde `sudo`, masaüstü kurulumunda `pkexec`
  (polkit) kullanılır; root ise doğrudan çalışır.
- **Paket yöneticisi desteği:** `pacman`, `apt-get`, `dnf` ve `zypper`
  dağıtımlarına uygun ffmpeg/Tkinter/Python paket adları eşlenir. Ubuntu için
  `python3-venv`, Fedora/openSUSE için pip desteği de eksikse kurulur.
- **Kurulum betiği:** `./install.sh` artık varsayılan olarak tüm bağımlılıkları
  kurar ve uygulama menüsü kısayolunu ekler. `--prepare` (veya `--deps`)
  yalnızca bağımlılıkları kurar/onarır; `--all --prepare` tüm bağımlılıklarla
  birlikte menü ve masaüstü kısayollarını oluşturur. `--menu`, `--desktop`,
  `--all` kısayol-only davranışını korur.
- **Denetim düzeltmeleri:** `.venv` denetimi artık `imageio-ffmpeg` paketini de
  doğrular. Sistemde ffmpeg/ffprobe yoksa gömülü ffmpeg çalışsa bile sistem
  paketi kurulum için önerilir; Tkinter, Python veya sanal ortam eksiklikleri
  de paket listesine eklenir.
- **Güvenilir yedek:** Yönetici izni verilemezse veya paket kurulumu
  başarısız olursa kurulum çökmek yerine gömülü `imageio-ffmpeg` ve mevcut
  yerel Tk yedeğiyle devam eder; sonuçta ffmpeg hâlâ kullanılamıyorsa
  anlaşılır hata verilir. Deno indirmesi 240 saniye zaman aşımıyla korunur ve
  isteğe bağlıdır.
- **Anlaşılır ffmpeg mesajları:** “Ses ve görüntüyü birleştirmek için ffmpeg
  gerekli” mesajı artık `./install.sh --prepare` ile otomatik kurulumu
  öneriyor; README kurulum ve bağımlılık bölümü güncellendi.
- **Temiz yakalama listesi:** Eklenti artık reklam/analitik izleme isteklerini
  (Cloudflare `/cdn-cgi/rum`, `play.google.com/log`, `google-analytics`,
  `doubleclick`, YouTube `/api/stats` ve `/ptracking` vb.) yakalamıyor; daraltılmış
  yol eşleşmesi sayesinde `cdn-cgi` veya `play.google.com` video sanılmıyor.
  Sunucu da eski eklentilerden gelen bu tür adresleri sessizce yok sayar.
- **Testler:** Paket adı eşleme (Arch/Ubuntu/Fedora), `imageio-ffmpeg` denetimi,
  yalnızca gömülü ffmpeg varken sistem ffmpeg önerisi, kurulum yardımı, izleme
  adresi filtresi ve sunucu yakalama koruması için yeni testler eklendi
  (toplam 262 test).


## 1.14.0 — 2026-12-17

### Her sitede sesli video ve gömülü ffmpeg

- **Gömülü ffmpeg/ffprobe bulucu:** `core/binaries.py`, sistemdeki ffmpeg ve
  ffprobe'u arar; bulamazsa `imageio-ffmpeg` paketindeki statik ffmpeg'i
  kullanır. ffprobe yoksa akış bilgisi `ffmpeg -i` çıktısından çıkarılır.
- **yt-dlp'ye ffmpeg yolu:** `yt-dlp` komutuna bulunan ffmpeg
  `--ffmpeg-location` ile iletilir; sistemde ffmpeg olmasa bile birleştirme
  çalışır.
- **FFmpeg yedek indiricisi:** `core/fallback.py`, birincil indirme başarısız
  olunca veya sessiz/eksik dosya üretince ayrı görüntü ve ses adreslerini
  (HLS/DASH/doğrudan) `ffmpeg -c copy` ile tek dosyada birleştirir. MP4
  olmazsa MKV dener; ses kalitesinde MP3/M4A üretir. İlerleme, duraklatma,
  iptal ve geçici dosya temizliği desteklenir.
- **Sayfa kaynağı taraması:** `core/sniff.py`, HTML ve JavaScript içindeki
  kaçışlı/göreli medya ve manifest adreslerini bulur, iframe'leri sınırlı
  sayıda izler, reklam/önizleme bağlantılarını puanlayarak eler ve HLS master
  listelerindeki ayrı ses/görüntü varyantlarını eşleştirir.
- **Otomatik kurtarma zinciri:** Yönetici, birincil hatadan sonra sırasıyla
  ana adres + ses eşi, sayfa taraması ve HLS ses/görüntü çiftlerini dener.
  DRM, disk alanı ve izin hatalarında boşuna yedek denenmez; duraklatma ve
  iptal korunur; başarısız dosyalar silinir. Hâlâ başarısızsa asıl hata
  korunarak otomatik yeniden deneme sınıflandırması bozulmaz.
- **Bağımlılık ve kurulum:** `requirements.txt` ve başlatma/kurulum betikleri
  `imageio-ffmpeg` ekler; kurulum denetimi gömülü ffmpeg'i tanır.
- **Ses kalitesi kurtarma düzeltmeleri:** Ses indirmelerinde HLS master
  listesindeki ayrı ses varyantı artık doğrudan seçiliyor; görüntü varyantı
  üzerinden boşuna ses aranmıyor. Genel adlı (`playlist.m3u8`) ses
  listeleri ses akışı olarak sınıflandırılıyor.
- **Yarım dosya temizliği:** Ayrı video+ses indirmesinde ikinci akış
  başarısız olursa tamamlanmış ilk dosya da siliniyor; indirme klasöründe
  sahipsiz dosya kalmıyor.
- **Güvenlik:** FFmpeg komut günlüklerinde çerez ve başlık değerleri
  gizleniyor; çerez dosyasındaki bilgiler yalnızca ilgili alan adına
  gönderiliyor.
- **Testler:** ffmpeg bulucu, ffprobe/ffmpeg sondası, HTML/JS tarama, HLS
  master ayrıştırma, ffmpeg yedek indiricisi (gerçek ffmpeg ile ayrı sesli
  HLS dahil), yönetici kurtarma zinciri ve yt-dlp ffmpeg argümanı için yeni
  testler eklendi (toplam 252 test).

## 1.13.0 — 2026-12-17

### Sade ve anlaşılır arayüz

- **İlk açılış rehberi:** Uygulama ilk kez açıldığında üç adımlı kısa bir
  karşılama penceresi gösterilir. “Hemen başla” ile kapatılır, “Eklentiyi kur”
  ile doğrudan eklenti kurulumuna gidilir. Bir daha gösterilmez.
- **Yardım düğmesi:** Üst çubuktaki “Yardım” düğmesi üç kolay indirme yolunu
  anlatan kısa rehberi açar.
- **Sade indirme sayfası:** Bağlantı alanı, yanında “Yapıştır” düğmesi, kalite
  seçimi ve tek belirgin “Videoyu indir” düğmesi. Sıralama, toplu duraklatma,
  sorunluları yeniden deneme ve listeyi temizleme işlemleri “Daha fazla”
  menüsünde toplandı; filtreler ve arama görünür kaldı.
- **Anlaşılır görev kartları:** Tamamlanan videoda “Oynat” ve “Klasörü aç”;
  sorunlu videoda “Yeniden dene” ve “Ne oldu?”; diğer işlemler “⋯” menüsünde.
- **Tarayıcı bağlantısı kartı:** Kenar çubuğunda teknik adres yerine
  “Bağlı / Bağlı değil” durumu ve tıklanınca eklenti kurulumunu açan dostça
  bir kart.
- **Boş sayfa yönlendirmeleri:** İndirilenler ve Yakalanan Videolar sayfaları
  boşken üç adımlı küçük kartlarla ne yapılacağını gösterir.
- **Yakalanan Videolar:** Ham bağlantı satırı kartlardan kaldırıldı; korumalı
  videolarda “İndirilemez” ve kısa bir açıklama görünür.
- **Eklenti sayfası:** Teknik sağlık adresi kaldırıldı, yerine kısa bir test
  açıklaması geldi.
- **Ayarlar:** “Temel ayarlar” bölümünde yalnızca indirme klasörü, varsayılan
  kalite, bildirimler, pano takibi, görünüm ve dil bulunur. Hız profili, eş
  zamanlılık, proxy, çerezler, erişim anahtarı, yeniden deneme, altyazı, SSL,
  kapanma davranışı ve bakım araçları “Gelişmiş ayarları göster” altına
  alındı; açık/kapalı durumu hatırlanır.
- **Anlaşılır hata önerileri:** “Ne oldu?” penceresinde “Ne yapabilirsiniz?”
  bölümü, hataya göre (403, 404, 429, DRM, disk, ffmpeg, ağ, özel video)
  Türkçe/İngilizce sade öneriler sunar ve ayrıntıları tek tıkla kopyalar.
- **Açık tema düzeltmeleri:** Kenar çubuğu, menüler, bildirimler ve uyarı
  şeritlerindeki sabit koyu renkler tema paletine taşındı; açık tema artık
  tutarlı görünür.

## 1.12.1 — 2026-11-05 (test)

### Video yakalama ve ses/görüntü birleştirme

- **Ayrı ses/görüntü akışları otomatik birleştirilir:** HLS/DASH/Direct akışları
  aynı sayfada yakalandığında `SES (sadece)` ve `GÖRÜNTÜ (sessiz)` akışları
  tek dosyada birleştirilir. İndirme seçimi ses-only yapılsa bile görüntü
  akışı otomatik bulunur ve birleştirilir.
- **Net yakalama etiketleri:** Ses-only akışlar `SES (SADECE)`, görüntü-only
  akışlar `GÖRÜNTÜ ... · sessiz`, ses+görüntü içeren akışlar `SES + GÖRÜNTÜ`
  olarak gösterilir; eski `sesli/sessiz` etiketleri daha açık hâle getirildi.
- **Doğrudan dosya birleştirme:** Direct `.mp4` + `.m4a` gibi ayrı dosyalar da
  ffmpeg ile tek dosyada birleştirilir.
- **Daha güvenilir eşleştirme:** yt-dlp'nin HLS medya listelerinde ses ve
  görüntüyü yanlış raporlaması durumunda uygulamanın kendi probe etiketleri
  kullanılır.

## 1.12.0 — 2026-11-05

### Ağ ve oturum desteği

- **Proxy desteği:** `proxy` ayarı eklendi. `http://`, `https://` ve `socks5://`
  adresleri hem `yt-dlp` hem de yerleşik doğrudan indirici/probe oturumlarında
  kullanılır. Şemasız yazılan adreslere otomatik olarak `http://` eklenir.
  SOCKS için `requests[socks]` bağımlılığı eklendi.
- **`cookies.txt` dosyası:** Tarayıcı çerezleri okunamadığında (ör. yeni Chrome
  sürümlerinde uygulama bağlantılı şifreleme) Netscape biçimli bir çerez dosyası
  seçilebilir. Dosya seçiliyse tarayıcı çerez kaynağına göre önceliklidir;
  dosya kaybolursa sessizce tarayıcı seçeneğine dönülür.

### Kuyruk ve kalıcılık

- **Geçmiş sınırı:** Kuyrukta tutulan tamamlanmış/hatalı görev sayısı
  ayarlanabilir (varsayılan 200, `0` = sınırsız). İndirilen dosyalar silinmez;
  yalnızca kuyruk kaydı düşer, böylece `queue.json` sınırsız büyümez.
- **Diskteki günlük kırpma:** Görev günlüğünün yalnızca son 2000 karakteri
  diske yazılır; tam günlük bellekte kalır. Sık kaydedilen kuyruk dosyası
  küçülür.

## 1.11.3 — 2026-11-05

### Ses ve görüntü birlikte indirme

- **Son dosya doğrulaması:** İndirme tamamlandıktan sonra dosya ffprobe ile
  kontrol edilir. Video görevlerinde ses veya görüntü akışı eksikse görev
  `completed` yerine `error` durumuna alınır; eksik dosya başarılı sayılmaz.
- **Doğrudan bağlantılar:** Yalnızca ses içeren dosyalar (MP3, M4A vb.)
  geçerli kabul edilir; sesi olmayan video dosyaları reddedilir.
- **HLS/DASH birleştirme:** Video ve ses akışları birleştirilemezse video-only
  dosya sessizce korunmaz. Önce gerçekten ses+görüntü içeren birleşik akış
  denenir; böyle bir akış yoksa görev açık bir `merge_failed` hatasıyla
  sonlandırılır.
- **Format seçimi:** yt-dlp birleşik yedek formatları artık ses ve görüntü
  akışlarının ikisini de gerektirir; sesi olmayan video-only biçimlere
  düşülmesi engellenir. Codec bilgisi bilinmeyen kaynaklar (ör. arşiv
  siteleri) yine kabul edilir.
- **Kapak resmi ayrımı:** MP3/M4A kapak resmi içeren dosyalardaki
  `attached_pic` görüntü akışı video olarak sayılmaz.

### Testler

- Yerel dosya akış sondası, son dosya doğrulaması, birleşik akış arama ve
  format seçici için yeni birim testleri eklendi.
- Gerçek ağ smoke testleri çalıştırıldı: doğrudan muxed MP4, archive.org tam
  film, DASH, HLS ve yalnızca ses. Tüm sonuçlarda beklenen ses+görüntü
  akışları ffprobe ile doğrulandı; sesi olmayan Big Buck Bunny 1 MB örneği
  artık hata olarak işaretleniyor.
- Toplam otomatik test sayısı 167 (167/167 başarılı).


## 1.11.2 — 2026-11-05

### Yapılandırma ve kalıcılık

- **XDG uyumlu yollar:** Ayarlar, kuyruk, yakalananlar, parça dosyaları ve
  günlükler artık `XDG_CONFIG_HOME`, `XDG_DATA_HOME` ve `XDG_STATE_HOME`
  değişkenlerine uyar; değişken yoksa eski `~/.config`, `~/.local/share` ve
  `~/.local/state` yolları kullanılır.
- **İndirilenler klasörü:** `user-dirs.dirs` içindeki `XDG_DOWNLOAD_DIR`
  algılanır; yoksa `~/Downloads` ve `~/İndirilenler` sırasıyla denenir.
  Varsayılan `VideoAvci` dizini yalnızca gerçekten kullanılacağı zaman
  oluşturulur.
- **Ayar doğrulama:** Bozuk JSON, yanlış türler, aralık dışı değerler ve
  `1e999` gibi sonsuz sayılar uygulamayı çökertmez. `Config.update()` değerleri
  kaydetmeden önce normalize eder.
- **Görev/yakalama yükleme:** Eski veya bozuk kuyruk kayıtlarındaki sayısal
  alanlar, bilinmeyen durum/kalite değerleri ve `tab_id=0` güvenli biçimde
  işlenir.

### İndirme ve yakalama

- **Dosya adı düzeltmesi:** `.php`, `.aspx` veya `.bin` gibi medya dışı
  uzantılar MIME türüne göre değiştirilir; MIME bilinmiyorsa makul bir medya
  uzantısı seçilir.
- **Oynatma listesi:** Yalnızca bilinen yol ve sorgu kalıpları liste olarak
  algılanır. yt-dlp'nin döndürdüğü çıplak YouTube kimlikleri geçerli izleme
  adreslerine çevrilir; doğrulanamayan kimlikler atlanır.
- **Ses/video birleştirme:** `sadece ses` kalitesindeki HLS/DASH görevleri
  gereksiz ses akışı indirip birleştirmeye çalışmaz. DRM korumalı yakalamalar
  ses/ortak akış adayı olarak kullanılmaz.
- **Pano algılama:** Sabit site listesi yerine tüm geçerli HTTP(S) adresleri
  kabul edilir.
- **Ses çıkarma:** `ffmpeg` kurulu değilse işlem başlamadan yerelleştirilmiş
  bir hata gösterilir.

### Tarayıcı eklentisi

- Bekleyen yakalamaların yeniden gönderimi, uygulamada yakalama duraklatılmışsa
  atlanır ve sıra korunur.
- Ağ yakalama `object` ve `sub_frame` isteklerini de kapsar.
- Chrome ve Firefox varlıkları eşitlendi; manifestler yalnızca tarayıcıya özgü
  alanlarda farklıdır. Eklenti sürümü `1.2.2` oldu.

### Testler

- XDG yolları, bozuk ayar/kuyruk verileri, dosya adı yedeği, oynatma listesi
  algılama, ses/video birleştirme kararı ve eklenti duraklatma davranışı için
  testler eklendi. Toplam test sayısı 148'e çıktı.

> **Test durumu:** Bu sürüm manuel/GUI ve gerçek ağ indirme testinden
> geçirilmedi. Yalnızca otomatik birim testleri (148/148) başarıyla tamamlandı.

## 1.11.1 — 2026-11-04

### Kurulum

- **Otomatik JavaScript çalışma zamanı kurulumu:** deno/node eksikse kurulum
  arayüzü artık sistem paket yansısına (mirror) güvenmeden kullanıcı düzeyinde
  `deno` kurar (`~/.deno/bin`, `~/.local/bin` bağlantısı). Kurulum programı
  eksik bağımlılığı kendisi tamamlar.

## 1.11.0 — 2026-11-04

### Hata sınıflandırması

- **Tipli hatalar:** `core/errors.py` ile `DownloadError`, `TransientDownloadError`,
  `PermanentDownloadError`, `DrmProtectedError`, `DiskSpaceError` vb. eklendi.
  Otomatik yeniden deneme artık hata mesajındaki kelimeler yerine `ErrorKind`
  alanına göre karar verir; yalnızca yt-dlp alt süreci çıktısı deterministik
  metin eşlemesiyle sınıflandırılır. `retry_after` değeri yeniden deneme
  gecikmesine yansıtılır (üst sınır 300 sn).

### Yerleşik medya analizi

- **Harici araçlar yalnızca yedek:** `core/probe.py` HLS, DASH, ISO BMFF (MP4),
  MPEG-TS ve WebM/Matroska için saf Python ayrıştırıcıları içerir. ffprobe ve
  yt-dlp yalnızca yerel analiz eksik kaldığında kullanılır. HLS `SAMPLE-AES` ve
  DASH `ContentProtection`, MP4 `pssh` ve WebM `ContentEncryption` algılanır.

### Tarayıcı eklentisi

- **Sözleşme testleri:** Chrome/Firefox manifestleri, ikonlar, kalite seçenekleri,
  API uç noktaları ve ortak varlıklar için `tests/test_extension.py` eklendi.

### DRM

- **Algılama ve engelleme:** Yakalamalara `drm` alanı eklendi; DRM korumalı
  içerikler için indirme düğmesi devre dışı bırakılır ve açık bir mesaj gösterilir.
  DRM korumasını aşmak yasal ve teknik olarak mümkün değildir; bu nedenle
  bypass uygulanmaz.

### Diğer

- Sürüm `1.11.0` olarak güncellendi.

## 1.10.0 — 2026-11-04

### Dayanıklılık ve indirme motoru

- **Otomatik yeniden deneme:** Ağ, zaman aşımı, HTTP 408/425/429 ve 5xx gibi
  geçici hatalarda görev üstel geri çekilmeyle (15/30/60/120 sn) yeniden
  kuyruğa alınır. Varsayılan olarak 2 denemedir; Ayarlar'dan 0-5 arasında
  değiştirilebilir. DRM, 404, 403, özel video ve desteklenmeyen URL gibi kalıcı
  hatalar otomatik denenmez.
- **Doğrudan indiricide akıllı yeniden deneme:** Parça ve tek akış indirmeleri
  `Retry-After` başlığına ve üstel geri çekilmeye uyar; kalıcı HTTP hatalarında
  boşuna beklenmez. Duraklat/iptal sinyalleri bekleme sırasında da dikkate
  alınır.
- **Disk alanı güvenliği:** İndirme başlamadan ve parçalar birleştirilmeden önce
  boş alan denetlenir. Yer yetersizse yarım dosya bırakmak yerine anlaşılır bir
  hata verilir.
- **yt-dlp son dosya çözümlemesi:** `after_move` çıktısı ve video kimliği
  kullanılır; eşzamanlı indirmelerde başka görevin dosyası seçilmez. Parça
  eşzamanlılığı ayarlardaki bağlantı sayısına bağlandı.
- **Kuyruk temizleme yarışı:** Tümünü temizle işlemi aktif görevlerin
  sayaçlarını erken sıfırlamaz; çalışan iş parçacıkları kendi temizliğini
  yapana kadar eşzamanlılık sınırı korunur.

### Yakalama analizi

- Her yakalama için ayrı iş parçacığı açmak yerine 2 işçili sınırlı kuyruk
  kullanılır. Analiz zaman damgası kalıcıdır (`probed_at`) ve 24 saat içinde
  aynı yakalama yeniden incelenmez; başarısız analizler de tekrar tekrar
  denenmez.

### Arayüz ve API

- **Toplu bağlantı ekleme:** İndirilenler sayfasına çok satırlı bağlantı
  penceresi eklendi; eklenen, zaten kuyrukta olan ve geçersiz adresler
  özetlenir. Tek kayıtla toplu kuyruk ekleme yapılır.
- Ayarlar sayfasına otomatik yeniden deneme ve deneme sayısı denetimleri
  eklendi.
- Yerel API'ye `GET /api/tasks/<id>`, `GET /api/stats` ve
  `POST /api/captures/<id>/download` uçları; Chrome özel ağ erişimi için
  `Access-Control-Allow-Private-Network` desteği eklendi.
- Tarayıcı eklentisi kalite menüsüne 2160p/1440p/480p seçenekleri eklendi;
  eklenti sürümü 1.2.1 oldu.

### Testler

- `parse_retry_after`, `free_space`, `is_transient_error`,
  `capture_needs_probe`, otomatik yeniden deneme, toplu ekleme, kuyruk
  temizleme, yeni API uçları ve yt-dlp son dosya seçimi için birim testleri
  eklendi. Toplam test sayısı 91'e çıktı.

## 1.9.0 — 2026-11-03

### Kritik düzeltmeler

- **`_probe_av` çalışmıyordu:** `pathlib` içe aktarılmadan `pathlib.PurePath`
  kullanıldığı için her çağrı sessizce `(False, False)` dönüyordu; ses-only HLS
  akışları hiç bulunamıyordu. Artık `yt-dlp` modülü ve YouTube ek argümanlarıyla
  çalışır, çıktıyı güvenli biçimde ayrıştırır.
- **Ses akışı yanlış indiriliyordu:** `_find_matching_audio` rastgele bir aday
  döndürebiliyor, `_download_one` ses URL'sini normal kalite seçicisiyle
  indiriyordu. Artık yalnızca gerçekten ses-only akış seçilir ve `audio_only`
  modunda yeniden kodlama yapılmadan indirilir.
- **Başarısız birleştirme videoyu siliyordu:** ffmpeg hatasında kaynak video
  siliniyordu. Artık kaynaklar korunur, MP4 başarısızsa MKV denenir ve
  birleştirme yine başarısız olursa video tek başına teslim edilir.
- **Bellek koruması:** ffprobe için indirilen ilk HLS parçası 4 MB ile
  sınırlandırıldı; büyük/bozuk parçalar belleği şişiremez.

### Tarayıcı eklentisi

- Sayfa/video yakalamaları tanımsız `postJson` ve `pushPending` çağrıları
  yüzünden hiç gönderilmiyordu; `postCapture` ve `addPending` ile düzeltildi.
- `handleDetection` içindeki tanımsız `contentRange` değişkeni giderildi.
- Instagram filtre regex'i düzeltildi; artık `instagram.com` doğru eşleşiyor.
- Geçersiz `merge` kalite değeri kaldırıldı; 2160p/1440p seçenekleri eklendi.
- Eklenti sürümü 1.2.0'a yükseltildi (Chrome ve Firefox).

### Yerel köprü ve güvenlik

- `Origin: null` istekleri artık reddediliyor; sandbox iframe/file kaynaklı
  isteklere karşı koruma sağlandı.
- Güvenlik başlıkları eklendi (`X-Frame-Options`, `Referrer-Policy`, CSP).
- `allow_reuse_address` sunucu kurulmadan önce etkinleştirildi.
- Görev denetimi için `POST /api/tasks/<id>/pause|resume|cancel|retry` uçları
  eklendi.

### Arayüz ve kullanım

- Yakalananlar sayfasına yakalamayı duraklat/sürdür düğmesi ve bağlantı kopyalama
  eklendi.
- İndirilenler sayfasına "Klasörü aç" düğmesi eklendi.
- Tema/dil değişikliğinde yeniden başlatma uyarısı gösteriliyor.
- Ayarlardaki varsayılan kalite, indirme sayfasındaki seçimle eşitleniyor.
- `--help` ve `--version` komut satırı seçenekleri eklendi.
- Üst düzeydeki kullanılmayan/eski `config.py` ve `manager.py` kopyaları
  kaldırıldı; sürüm 1.9.0'a yükseltildi.

## 1.8.13 — 2026-11-02

### Yeni özellikler

- **Ses + görüntü birleştirme:** film sitelerinde (vidmixi vb.) video-only ve
  audio-only HLS akışları ayrı yakalanıyordu; indirme sırasında eşleşen ses
  akışı otomatik bulunur, her ikisi indirilir ve ffmpeg ile tek dosyada
  birleştirilir.

## 1.8.15 — 2026-11-02

### Bug fixes & performans iyileştirmeleri

- **`_find_matching_audio`**: Yakalamaların ses/video ayrımı `_probe_av` ile
  kontrol edilir; ses‑only döne kadar iter. Eski kod tek URL ile döndürdü; artık
  doğru eşleşme sağlar.
- **`_merge_av`**: `ffmpeg -c copy` hata verirse `RuntimeError` fırlatıp
  video‑only dosyayı geri döndürür; uygulama çökmez.
- **`_download_one`**: `task.url` her zaman `finally` bloğu ile orijinaline geri
  yüklenir; exception'lar URL'u bozar.
- **`_probe_av`**: `yt-dlp` binary yol bulma mekanizması birkaç seçenekçe denenir
  (.venv, proje kökü, PATH); daha sağlam bulunur.
- **`_schedule_probe`**: Aynı yakalama için 24 saat içinde tekrar probe yapmayı
  engeller; needless overhead önlenir.

### Minor

- `_probe_av` çıktısından son satır JSON parse'i yapılır (yt-dlp bazen birden
  fazla satır çıktı verir).
- `_find_matching_audio` hiçbiri sesli değilse None döner; calling code bunu
  normal indirme yolunaiter.

## 1.8.12 — 2026-11-02

### Düzeltmeler

- **Film sitelerinde indirme hatası:** ⬇ menüsü ilk yakalamayı (sayfa
  bağlantısı) hemen gösteriyordu; gerçek video bağlantısı (m3u8) birkaç saniye
  sonra yakalanıyordu. Menü artık birkaç saniye bekleyip medya bağlantısını
  önceliklendiriyor; medya bağlantısı varsa sayfa bağlantısı ikinci planda
  kalıyor.

## 1.8.11 — 2026-11-02

### Düzeltmeler

- **Film sitelerinde indirme hatası:** yakalanan medya URL'si yt-dlp tarafından
  desteklenmeyen bir sayfa bağlantısı olabiliyordu. Ağ yakalama daha esnek
  hale getirildi (octet-stream, uzantısız media URL'leri de yakalanır); böylece
  gerçek video bağlantısı (mp4/m3u8) yakalanıp doğrudan indirilebilir.

## 1.8.10 — 2026-11-02

### Düzeltmeler

- **Film sitelerinde ⬇ tıklayınca "yakalanamadı":** sayfa yakalaması yalnızca
  ilk yüklemede tetikleniyordu; video sonradan yüklendiğinde yakalama
  eklenmiyordu. Şimdi video elementi göründüğünde sayfa yakalaması yeniden
  tetiklenir; iframe içindeki oynatıcılar da üst sayfa URL'si ile yakalanır.

## 1.8.9 — 2026-11-02

### Yeni özellikler

- **Genel site desteği:** Ağırlıklı olarak `<video>` içeren sayfalarda (film
  siteleri vb.) sayfa bağlantısı da yakalama olarak eklenir; böylece film
  sitelerinde ⬇ düğmesi tıklandığında "Yakalanan medya yok" yerine sayfa
  yakalaması listelenir ve yt-dlp ile indirilebilir.

## 1.8.8 — 2026-11-02

### Düzeltmeler

- **İndir düğmesi kayboluyordu:** eklenti yeniden yüklendiğinde DOM'daki eski
  işaretleyici kalıyor ve buton enjekte edilmiyordu. Buton eksikse yeniden
  saracak şekilde düzeltildi.

## 1.8.7 — 2026-11-02

### Düzeltmeler

- **Yakalama yeniden çalışmıyor:** eklentinin `onBeforeRequest` dinleyicisi
  `requestHeaders` extraInfoSpec değeri Firefox'ta geçersiz olduğundan hiç
  kaydedilmiyordu (tüm yakalama sessizce bozuluyordu). Geçersiz parametre
  kaldırıldı; yakalama yeniden çalışıyor (test edildi).

## 1.8.6 — 2026-11-02

### Düzeltmeler

- **Yakalama çalışmıyordu:** `handleDetection` içinde `pageUrl` değişkeni
  tanımlanmadan önce kullanılıyordu (temporal dead zone) ve yakalama sessizce
  başarısız oluyordu. Değişken kullanımı doğru sıraya alındı; Instagram ve
  diğer sitelerde yakalama yeniden çalışıyor.

## 1.8.5 — 2026-11-02

### Düzeltmeler

- **Instagram yakalama:** aralık (range) istekleri ve varyantlar artık
  engellemiyor; Instagram Reels videoları yakalanabiliyor. Aynı video için
  yinelenen yakalama engelleniyor.
- **Yakalamayı duraklat:** Ayarlar sayfasına "Video yakalamayı duraklat"
  seçeneği eklendi. Etkinken tarayıcı eklentisi yeni yakalama göndermez;
  `/api/health` üzerinden durum yayınlanır ve eklenti bu duruma uyar.

## 1.8.4 — 2026-11-02

### Düzeltmeler

- **Arayüz iyileştirmeleri:** sol üstteki play üçgeni yerine program simgesi
  kullanılıyor; "Abrek Download" başlığının yarım görünmesi (sidebar genişliği
  ve metin sarma) düzeltildi; yüksek DPI ekranlarda yazı ölçeği otomatik
  ayarlanıyor; pencere varsayılan/min boyutları iyileştirildi.

## 1.8.3 — 2026-11-02

### Yeni özellikler

- **GUI kurulum sihirbazı çalıştırılabilir hale getirildi:** `install-gui.sh`
  betiği eklendi. Grafik oturum yoksa veya Tkinter eksikse terminal kurulumuna
  (`install.sh`) düşer; `install_gui.py` çalıştırılabilir yapıldı.

## 1.8.2 — 2026-11-02

### Yeni özellikler

- **Kuyruğu toplu temizleme:** İndirilenler sayfasına "Tümünü temizle" düğmesi
  eklendi. Onay sonrası tüm görevler (aktif olanlar dahil) listeden kaldırılır;
  indirilen dosyalar silinmez. Yanlışlıkla "tümünü indir" yapıldığında oluşan
  yüzlerce görevi tek tıkla temizlemeyi sağlar.

## 1.8.1 — 2026-11-02

### Düzeltmeler

- **Instagram Reels yakalama taşması:** tek bir Reels sayfasında onlarca
  varyant/prefetch medya isteği yakalanıp "Yakalananlar" listesini dolduruyordu.
  Arka plan artık aynı Instagram tekil medya sayfası için ikinci yakalamayı
  engelliyor; prefetch istekleri ve küçük yanıtlar eleniyor. İçerik betiği
  Instagram'da performance kayıtlarını taramıyor ve sayfa değişince yerel
  "görüldü" listesini sıfırlıyor. Uygulama tarafında da aynı sayfa için
  yinelenen yakalama engellendi.

## 1.8.0 — 2026-11-01

### Yeni özellikler

- **Firefox kurulum yardımcısı:** `./firefox-eklenti.sh` betiği
  `dist/Abrek-Download-firefox.xpi` dosyasını oluşturur, Firefox'ta
  `about:debugging` sayfasını ve eklenti klasörünü açar. Kalıcı kurulum için
  AMO imza adımlarını gösterir.
- Eklenti sayfasına **Firefox kurulum yardımcısını aç** düğmesi eklendi.
- **Hata bildirimleri:** başarısız indirmeler için (aynı görevde bir kez)
  masaüstü bildirimi gösterilir. Yeniden denemeden sonra tekrar bildirilir.
- **Oynatma listesi kontrolü arka planda:** uzun listelerde arayüz donmaz;
  düğme "Liste denetleniyor…" durumuna geçer.

### Düzeltmeler

- **Firefox "bozuk" hatası:** imzasız XPI `about:addons` ile kurulmaya
  çalışıldığında Firefox'un verdiği yanıltıcı "eklenti bozuk" hatası
  açıklandı. Yardımcı artık geçici kurulumda `manifest.json` öneriyor ve
  AMO'dan indirilen imzalı XPI için `--signed` seçeneği sunuyor.
- **Firefox video menüsü:** eklentinin "Yükleniyor…" durumunda takılmasına yol
  açan `sendMessage` geri çağırma kullanımı Promise tabanlı çağrıya çevrildi.
  Chrome ve Firefox eklentileri 1.1.0 sürümüne yükseltildi.
- **Güvenli yerel köprü:** API artık yalnızca `127.0.0.1` ve `localhost` Host
  başlıklarını kabul ediyor; kontrol paneli değerleri HTML olarak kaçırılıyor.
- **Devam eden indirmeler:** `Accept-Encoding: identity` kullanılıyor; sunucu
  ETag/Last-Modified değerleri saklanıp değiştiğinde eski yarım parçalar
  birleştirilmiyor, indirme sıfırdan başlatılıyor.
- **Yetim parçalar:** kuyrukta karşılığı olmayan `parts/` klasörleri açılışta
  temizleniyor; görev kaldırıldığında parçaları da siliniyor.
- **Bitiş eylemi:** kapandıktan sonra kapanış/suspend eylemi yalnızca bir kez
  uygulanıyor; duraklatılmış görevler de eylem öncesi bekleniyor.
- **Bozuk sanal ortam onarımı:** `baslat.sh`, `guncelle.sh` ve
  `install.sh --prepare` çalışmayan `.venv` ortamını yeniden oluşturuyor.
- Görev kartları yalnızca değişen alanları yeniden çiziyor; gereksiz Tk
  güncellemeleri azaltıldı.

### Testler

- Host doğrulama, parça planlama, yetim parça temizliği ve bitiş eylemi için
  15 yeni test eklendi (toplam 53 test).

## 1.7.0 — 2026-11-01

### Yeni özellikler

- **Kurulum arayüzü:** `./kurulum.sh` ile ortam denetimi, eksik bileşen
  listesi ve uygulama menüsü/masaüstü kısayolu oluşturma işlemleri tek
  pencereden yönetiliyor.
- `install.sh` artık `--menu`, `--desktop`, `--all`, `--prepare`,
  `--uninstall` seçeneklerini destekliyor. Masaüstü kısayolu ve kaldırma
  işlemleri betik üzerinden de yapılabiliyor.
- `core/installer.py` ile ortam denetimi ve komut üretimi test edilebilir
  hale getirildi; 11 yeni birim/entegrasyon testi eklendi.

## 1.6.1 — 2026-11-01

### Düzeltmeler

- **YouTube indirmeleri:** yt-dlp'nin JS challenge desteği için `deno`
  çalışma zamanı ve `--remote-components ejs:github` bileşeni kullanılıyor.
  Bu sayede varsayılan istemcilerde "This video is not available" hatası
  alınan videolar indirilebiliyor.
- YouTube bağlantıları artık önce doğrudan indirme denenmeden yt-dlp ile
  işleniyor; gereksiz hata ve gecikme önleniyor.
- Başlatma betiği eksik JavaScript çalışma zamanı için uyarı veriyor.

## 1.6.0 — 2026-11-01

### Yeni özellikler

- **Hatalıları yeniden dene:** İndirilenler sayfasından başarısız görevlerin
  tümünü tek düğmeyle kuyruğa geri alın.
- **Tümünü indir:** Yakalananlar sayfasındaki videoların tümünü tek tıkla
  indirme kuyruğuna ekleyin.
- **Bağlantıyı kopyala:** Görev ayrıntıları penceresinden kaynak adresini
  panoya kopyalayın; pencereyi `Esc` ile kapatın.
- **Komut satırından indirme:** `./baslat.sh "URL"` ile uygulamayı açıp
  bağlantıyı kuyruğa ekleyin; uygulama zaten açıksa bağlantı çalışan pencereye
  gönderilir.

### Düzeltmeler

- Arama kutusu ile durum filtresi birlikte kullanıldığında liste artık doğru
  sonuç veriyor.
- Uygulama açılışında tamamlanan görevler için yinelenen bildirim
  gösterilmiyor.
- Pano izleyici aynı video bağlantısını tekrar yakalayabiliyor.
- `.php` gibi medya olmayan uzantılar yerine sunucunun bildirdiği MIME türüne
  göre `.mp4`/`.mp3` uzantısı seçiliyor.
- Kurulum betiği `Exec` ve `Icon` yollarını projenin taşındığı konuma göre
  yeniden yazıyor.
- Başlatma betiği eksik `ffmpeg`/`ffprobe` için uyarı veriyor.

### İyileştirmeler

- Kalite, durum ve yakalama etiketleri Türkçe/İngilizce olarak yerelleştirildi.
- yt-dlp sürümü paket metadatasından hızlıca okunuyor.
- İndirme durumu geri çağrıları kararlı anahtarlar ve yerelleştirilmiş ayrıntı
  metni kullanıyor.
- 25 birim testi eklendi.

## 1.5.1

- Tarayıcı eklentisiyle video yakalama, çok parçalı indirme motoru, kalıcı
  kuyruk, tema ve dil desteği.
