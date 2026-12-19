# Abrek Download

Linux için, tarayıcı eklentisiyle çalışan bir video indirici. İnternette gezinirken
oynatılan videoları otomatik yakalar; YouTube gibi sitelerde `yt-dlp`, doğrudan
medya dosyalarında çok parçalı indirme motoru kullanır.

Masaüstünde `Abrek-Download-main` klasöründe çalışır. Sürüm: **1.19.2**.

## Özellikler

- **Kolay kullanım:** İlk açılışta üç adımlı karşılama rehberi, üstte tek
  belirgin “Video indir” alanı, sadeleştirilmiş filtreler ve “Daha fazla”
  menüsü. Gelişmiş ayarlar varsayılan olarak gizlidir; isteyen tek tıkla açar.
- **Anlaşılır hata mesajları:** Teknik hata yerine ne olup bittiğini ve ne
  yapabileceğinizi sade bir dille anlatan öneriler.
- **Tarayıcı eklentisi:** Brave/Chrome ve Firefox için video yakalama.
- **Otomatik algılama:** `<video>` etiketleri, ağ istekleri, HLS (`.m3u8`) ve
  DASH (`.mpd`) yayınları.
- **İki indirme motoru:** `yt-dlp` site videoları için, çok parçalı doğrudan
  indirici medya dosyaları için.
- **Akıllı indirme motoru:** Bağlantı sayısı dosya boyutu, ölçülen sunucu
  gecikmesi ve hıza göre uyarlanır; okuma parça boyutu (128/256/512 KiB)
  indirme sırasında hız yeniden ölçülerek güncellenir. Yeniden denemeler
  jitter'li üstel geri çekilmeyle yapılır. HTTP 429/503 yanıtlarında
  parçacıklar ortak bekleme süresine uyar; hız sınırı eşzamanlı indirmeler
  arasında paylaştırılır. Birleştirme atomik doğrulanır, boyut
  uyuşmazlığında bozuk hedef dosya bırakılmaz.
- **Gelişmiş medya algılama:** DASH MPD manifestlerindeki ayrı video ve ses
  temsilleri (`BaseURL`) kaliteye göre eşleştirilir, DRM korumalı yayınlar
  atlanır; reklam/analitik/altyazı bağlantıları sayfa taramasından ayıklanır.
- **Güvenlik:** İndirme adresleri SSRF'ye karşı denetlenir (localhost, özel
  ağ, link-local ve metadata hedefleri varsayılan olarak engellenir; bilinçli
  LAN/NAS indirmeleri için Ayarlar'dan izin verilebilir). Her yönlendirme
  adımı tek tek doğrulanır ve özel ağa yönlendiren zincirler engellenir.
  XML manifestlerinde DTD/ENTITY bildirimleri reddedilir; geckodriver sabit
  sürüme, platforma özel SHA-256 arşiv özetine ve sürüm çıktısı denetimine,
  deno SHA-256 doğrulamasına tabidir; indirilen arşivlerde üye sayısı, boyut ve
  yol güvenliği sınırları uygulanır; XPI paketlerinde eklenti kimliği ve imza
  dosyası çifti doğrulanır. Alt süreçler (yt-dlp/ffmpeg) loopback guard proxy
  üzerinden hedefleri doğrulanarak ve hassas başlıkları komut satırına
  yazmadan çalıştırılır. Yerel API erişim anahtarı yeni ve eski kurulumlarda
  otomatik üretilir, sabit zamanlı karşılaştırılır ve sağlık yanıtında
  anahtarın kendisi asla döndürülmez. İstemci başına hız sınırı uygulanır;
  günlük dosyaları 0600 izinle yazılır ve günlük/hata metinlerindeki imzalı URL
  parametreleri ile hassas başlıklar maskelenir.
- **Öncelikli kuyruk ve istatistikler:** Görevlere yüksek/normal/düşük öncelik
  verilebilir (arayüz menüsü ve `POST /api/tasks/<id>/priority`). Günlük,
  haftalık ve aylık indirme miktarları, tamamlanma/hata sayıları, başarı oranı
  ve en yüksek hız kalıcı olarak kaydedilir; indirilenler sayfasında canlı hız
  grafiği gösterilir.
- **Dosya yönetimi:** İsteğe bağlı **Dosyaları türüne göre klasörle** ayarı
  tamamlanan dosyaları Video, Audio, Images, Documents ve Other alt
  klasörlerine taşır; SHA-256 yan dosyası da birlikte taşınır.
- **Her sitede sesli video:** Bir site `yt-dlp` ile indirilemezse veya dosya
  sessiz kalırsa uygulama otomatik olarak yedek zinciri devreye sokar:
  önce `ffmpeg` ile ayrı görüntü/ses akışlarını tek dosyada birleştirir,
  gerekirse sayfanın HTML/JS kaynağından HLS/DASH/doğrudan medya bağlantılarını
  bulur ve HLS master listelerindeki ayrı ses parçalarını eşleştirir.
- **Sessiz video kabulü (isteğe bağlı):** Varsayılan olarak video çıktılarında
  hem görüntü hem ses akışı doğrulanır; sesi olmayan dosya tamamlanmış sayılmaz.
  Ekran kaydı gibi bilinçli sessiz videolar için **Ayarlar → Sessiz videoları
  kabul et** açılabilir. Bu seçenek yalnızca görüntüsü olan çıktılarda ses
  zorunluluğunu kaldırır; yalnızca ses kalitesi seçilen görevler yine ses ister
  ve görüntü akışı hiçbir zaman opsiyonel olmaz.
- **Kendi ffmpeg'iyle gelir:** Sistemde `ffmpeg` yoksa `imageio-ffmpeg` paketiyle
  gelen gömülü ffmpeg kullanılır; `yt-dlp`'ye de bu yol iletilir. Böylece ek
  kurulum yapmadan ses/video birleştirme çalışır.
- **Duraklat / devam et / iptal / yeniden dene.** Hatalı indirmeleri tek
  düğmeyle topluca yeniden deneyin.
- **Otomatik yeniden deneme:** ağ, zaman aşımı ve HTTP 429/5xx gibi geçici
  hatalarda görev artan bekleme süresiyle kendiliğinden yeniden denenir.
  DRM, 404 ve özel video gibi kalıcı hatalar boşuna tekrarlanmaz.
- **Kuyruk:** aynı anda birden fazla indirme, hız ve ETA gösterimi.
- **Kalıcı kuyruk:** uygulama kapanıp açıldığında yarım indirmeler kaldığı
  yerden devam eder.
- **Kalite seçimi:** en iyi, 4K, 2K, 1080p, 720p, 480p veya sadece ses.
- **Toplu işlem:** yakalanan videoların tümünü veya yapıştırdığınız birden çok
  bağlantıyı tek seferde kuyruğa ekleyin.
- **Disk güvenliği:** indirme ve birleştirme öncesinde boş alan denetlenir;
  yer yetersizse yarım dosya bırakmak yerine anlaşılır hata verilir.
- **Yakalama denetimi:** tarayıcı yakalamasını uygulamadan duraklatın/sürdürün,
  yakalanan bağlantıyı kopyalayın ve indirme klasörünü tek tıkla açın.
- **Ayrıntılar:** hata günlüğünü görüntüleyin, bağlantıyı kopyalayın.
- **Sistem tepsisi ve arka plan:** Pencere kapatıldığında uygulamanın sistem
  tepsisine gizlenip indirmelere devam etmesi isteğe bağlıdır (varsayılan
  kapalı; Ayarlar → “Pencereyi kapatınca sistem tepsisinde çalışmaya devam
  et”). Tepsi menüsünden pencereyi gösterme, indirme klasörünü açma, tüm
  indirmeleri duraklatma/sürdürme ve tamamen çıkma yapılabilir. Kapatma
  seçeneği kapalıyken pencereyi kapatmak önceki gibi indirmeleri duraklatır.
- **Koyu/açık tema ve Türkçe/İngilizce arayüz**, masaüstü bildirimleri ve
  uygulama menüsü kısayolu.
- **Firefox'u hazır aç:** Eklenti sekmesindeki tek düğmeyle Firefox, Abrek
  eklentisi ve resmî imzalı **AdGuard AdBlocker** ile **uBlock Origin**
  reklam engelleyicileri yüklenmiş olarak açılır; `about:debugging` adımları
  gerekmez. Gerekirse geckodriver kullanıcı düzeyinde otomatik indirilir.
  Düğmeye tekrar basmak yeni pencere açmak yerine açık Firefox penceresini
  öne getirir.
- **Dayanıklı indirme:** sunucu ETag/Last-Modified değişimini algılayarak eski
  yarım parçaları birleştirmez; yetim parça klasörlerini temizler.
- **Güvenli yerel köprü:** yalnızca `127.0.0.1`/`localhost` Host başlığını kabul
  eder, `Origin: null` isteklerini reddeder ve kontrol paneli HTML'ini kaçırır.

## Hızlı başlatma

```bash
cd ~/Desktop/Abrek-Download-main   # projenin bulunduğu yolu yazın
./baslat.sh
```

Komut satırından doğrudan indirme başlatabilirsiniz:

```bash
./baslat.sh "https://www.youtube.com/watch?v=..."
```

Uygulama kapalıysa açılır ve bağlantı kuyruğa eklenir; açıksa bağlantı çalışan
pencereye gönderilir. Kalite olarak ayarlardaki varsayılan değer kullanılır.

Kullanım ve sürüm bilgisi:

```bash
./baslat.sh --help
./baslat.sh --version
```

Yerel köprü üzerinden çalışan görevler `POST /api/tasks/<id>/pause`,
`resume`, `cancel`, `retry` ve `priority` (`{"priority": "high|normal|low"}`)
uçlarıyla denetlenebilir. `GET /api/tasks/<id>`, `GET /api/stats` ve
`POST /api/captures/<id>/download` uçları görev ayrıntısı, özet sayaçlar ve
yakalanan videoyu doğrudan kuyruğa ekleme sağlar.

İlk çalıştırmada `.venv` sanal ortamı oluşturulur; `yt-dlp`, `requests`,
gömülü ffmpeg içeren `imageio-ffmpeg` ve sistem tepsisi için `pystray` ile
`Pillow` kurulur. Linux'ta menülü tepsi için önce Gio tabanlı yerel
StatusNotifierItem köprüsü kullanılır; sistem tepsisi kütüphanesi bir masaüstünde
yüklenemezse uygulama tepsisiz olarak normal çalışır. Video birleştirme ve ses çıkarma
sistemdeki `ffmpeg`/`ffprobe` yoksa gömülü ffmpeg ile yapılır; sistemde
`ffmpeg` ve `ffprobe` varsa öncelikle onlar kullanılır. YouTube'un JS
doğrulaması için `deno` (veya node) kurulur. Firefox'u hazır aç düğmesi için
geckodriver gerekir; sistemde yoksa kullanıcı düzeyinde indirilir. Bu
bağımlılıkların tamamı kurulum arayüzü veya `./install.sh --prepare`
tarafından otomatik kurulur. Kurulum eksik sistem araçlarını da tamamlar:
`curl`, CA sertifikaları, `xdg-utils` (`xdg-open`), `xdg-user-dirs`,
`libnotify` (`notify-send`), PyGObject/Gio ve dağıtıma uygun paket adlarıyla
`ffmpeg`, Tkinter, Python/sanal ortam bileşenleri. Paket yöneticisi olarak
`pacman`, `apt-get`, `dnf` ve `zypper` desteklenir. `deno` resmî sürüm
arşivinden curl, wget veya Python sıralamasıyla indirilip Python `zipfile`
ile kurulur; `unzip`/`7z` gerekmez. Elle kurmak isterseniz Arch/CachyOS için
`sudo pacman -S python python-tk ffmpeg curl ca-certificates xdg-utils xdg-user-dirs libnotify python-gobject deno` yeterlidir.

Uygulama açıldıktan sonra pencereyi kapatmak varsayılan olarak indirmeleri
duraklatır; bir sonraki açılışta kaldığı yerden devam eder. Ayarlar'daki
**Pencereyi kapatınca sistem tepsisinde çalışmaya devam et** seçeneği açıksa
pencere gizlenir ve indirmeler arka planda sürmektedir; uygulamayı tamamen
kapatmak için tepsi menüsündeki **Çıkış** veya `Ctrl+Q` kullanılır. Tepsi
menüsü sunulamıyorsa pencere normal kapanır.

### Kurulum ve bağımlılıklar

En kolay yol grafik kurulum sihirbazıdır:

```bash
cd ~/Desktop/Abrek-Download-main
./install-gui.sh
```

(`./kurulum.sh` da aynı arayüzü açar.) Sihirbaz ortamı denetler (Python,
Tkinter, `.venv`, Python paketleri (`yt-dlp[default]` / `requests[socks]` /
`imageio-ffmpeg` / `pystray` / `Pillow`), sistem araçları (`curl`, CA
sertifikaları, `xdg-utils`, `xdg-user-dirs`, `libnotify`, PyGObject/Gio),
ffmpeg, ffprobe, deno, geckodriver). **Kur** düğmesine basıldığında eksik olan
tüm sistem paketleri, Python paketleri, JavaScript çalışma zamanı ve
geckodriver otomatik kurulur. Sistem paketleri için gerekirse polkit
(`pkexec`) veya terminalde `sudo` ile yönetici izni istenir. Eksik Tkinter,
uygulama yalnızca yerel Tk yedeğiyle çalışıyor olsa bile sistemdeki `tk`
paketi kurularak giderilir. Pacman kilit dosyası yarım kalmış bir işlemden bayatlamışsa ve
çalışan paket yöneticisi yoksa kilit otomatik temizlenir. Kurulum ayrıca
uygulama menüsüne ve masaüstüne kısayol ekler.

`./install-gui.sh --detect` ortam raporunu JSON olarak yazdırır; bu tanılama
kipi paket kurmaz veya `.venv` oluşturmaz. Grafik oturum yoksa betik Terminal
kurulumuna (`install.sh --all --prepare`) kullanıcı olarak geçer; yönetici
izni yalnızca paket kurulumu sırasında istenir.

Terminalden aynı işlemleri yapmak için:

```bash
./install.sh                    # tüm bağımlılıkları kur + uygulama menüsü kısayolu
./install.sh --all --prepare    # tüm bağımlılıklar + menü + masaüstü kısayolu
./install.sh --prepare          # yalnızca bağımlılıkları kur / onar
./install.sh --bootstrap        # yalnızca kurulum arayüzü ön hazırlığı
```

Yalnızca kısayol oluşturmak isterseniz `--menu`, `--desktop` veya `--all`
seçeneklerini `--prepare` olmadan kullanabilirsiniz. Kurulum sırasında yönetici
izni verilemezse eksik sistem paketleri için kurulum hata verir ve gereken
`sudo` komutunu gösterir; uygulama yine de gömülü `imageio-ffmpeg` ve varsa
yerel Tk yedeğiyle açılabilir. Tüm özellikler için kurulumu yönetici izni
vererek tamamlayın. Güncelleme için `./guncelle.sh` veya kurulum arayüzündeki
**Güncelle** düğmesi kullanılabilir.

## Tarayıcı eklentisi kurulumu

Uygulama açıkken **Eklenti** sekmesinde adımlar ve eklenti klasörünün yolu
görünür. Klasörü oradan açabilir veya aşağıdaki yolları kullanabilirsiniz:

- Brave / Chrome: `extension/chrome`
- Firefox: `extension/firefox`

### Brave / Chrome

1. Adres çubuğuna `brave://extensions` (Chrome'da `chrome://extensions`) yazın.
2. Sağ üstten **Geliştirici modu**nu açın.
3. **Paketlenmemiş öğe yükle** düğmesine tıklayın.
4. `extension/chrome` klasörünü seçin.
5. Eklenti simgesini araç çubuğuna sabitleyin.

Eklenti, `http://127.0.0.1:8765` adresindeki yerel köprü üzerinden uygulamaya
bağlanır. Uygulama kapalıysa yakalanan videolar eklentide bekletilir ve uygulama
açılınca gönderilir.

### Firefox

En kolay yol uygulamadaki **Eklenti → Firefox'u hazır aç** düğmesidir. Abrek,
geckodriver sistemde yoksa kullanıcı düzeyinde indirir, Firefox'u geçici bir
profille açar ve Abrek eklentisinin yanına resmî AMO imzalı **AdGuard
AdBlocker** ve **uBlock Origin** eklentilerini de yükler. Reklam engelleyici
XPI'leri `~/.local/state/videoavci/firefox-addons` altında önbelleğe alınır;
biri indirilemezse tarayıcı diğer eklentilerle açılır ve durum bildirilir.
`about:debugging` adımlarıyla uğraşmanız gerekmez. Düğmeye tekrar
bastığınızda açık pencere öne getirilir; Firefox'u kapatırsanız geçici
eklentiler de kaldırılır ve bir sonraki oturumda düğmeye yeniden basmanız
yeterlidir.

Eklentinin açılır penceresinde veya video üzerindeki menüde **Videoyu indir**
düğmesine basın; eklenti en iyi video kaynağını otomatik seçer. Kalite
listesindeki varsayılan **En iyi kalite (video + ses)** seçeneği videoyu sesiyle
birlikte indirir. Altyazı listeleri ve embed sayfaları video listesinde
gösterilmez.

Manuel kurulum (alternatif) için proje klasöründe şu betiği çalıştırabilirsiniz:

```bash
./firefox-eklenti.sh
```

Betik `dist/Abrek-Download-firefox.xpi` dosyasını oluşturur, Firefox'ta
`about:debugging#/runtime/this-firefox` sayfasını ve eklenti klasörünü açar.
Ardından:

1. **Geçici Eklenti Yükle** düğmesine tıklayın.
2. `extension/firefox/manifest.json` dosyasını seçin. (manifest.json seçildiğinde
   Firefox klasörün tamamını yükler.) Alternatif olarak
   `dist/Abrek-Download-firefox.xpi` dosyasını seçebilirsiniz.
3. Eklenti simgesini araç çubuğuna sabitleyin.

> **Önemli:** İmzasız XPI dosyasını `about:addons` → **Dosyadan eklenti yükle**
> ile veya çift tıklayarak kurmayın. Firefox bunu *"eklenti bozuk göründüğü
> için yüklenemedi"* diye reddeder. Bu bir paketleme hatası değil, Mozilla'nın
> imza zorunluluğudur. Geçici kurulum için yukarıdaki `about:debugging` yolunu
> kullanın.

Manuel adımları uygulamadaki **Eklenti → Firefox kurulumunu başlat**
düğmesiyle de başlatabilirsiniz. Yalnızca XPI dosyasını üretmek için:

```bash
./firefox-eklenti.sh --xpi
```

Firefox geçici eklentileri tarayıcı yeniden başlatılınca kaldırır; her oturumda
yukarıdaki 1-2. adımı tekrarlamak gerekir. İmzasız bir eklenti Firefox'un
sürüm/beta kanallarında kalıcı olarak kurulamaz. Kalıcı kurulum için ücretsiz
AMO imzası kullanın:

1. <https://addons.mozilla.org/developers/> adresine girin.
2. **Submit a New Add-on → On your own** seçin.
3. `dist/Abrek-Download-firefox.xpi` dosyasını yükleyin.
4. AMO'nun ürettiği imzalı XPI dosyasını indirip
   `dist/Abrek-Download-firefox-signed.xpi` olarak kaydedin.
5. Şu komutla kurun:

```bash
./firefox-eklenti.sh --signed
```

Alternatif olarak Firefox Developer Edition, Nightly veya ESR kullanıp
`about:config` içinde `xpinstall.signatures.required` ayarını `false` yapabilirsiniz.

## Kullanım

1. Uygulamayı açın; sol alttaki **Yerel köprü** göstergesi yeşil olmalı.
2. Tarayıcıda bir video oynatın. Eklenti simgesindeki sayaç artar.
3. Abrek Download'daki **Yakalananlar** sekmesinde videoyu görüp **İndir**'e basın.
4. Alternatif olarak **İndirilenler** sekmesindeki bağlantı alanına bir video
   sayfası veya medya adresi yapıştırıp kalite seçerek indirebilirsiniz.
   **Toplu bağlantı** düğmesiyle her satıra bir adres yazarak birçok indirmeyi
   tek seferde kuyruğa ekleyebilirsiniz.

İndirilen dosyalar varsayılan olarak sistemin İndirilenler klasörü altındaki
`VideoAvci` dizinine kaydedilir. Yol, `user-dirs.dirs` içindeki
`XDG_DOWNLOAD_DIR` ayarından algılanır; genellikle `~/İndirilenler/VideoAvci`
veya `~/Downloads/VideoAvci` olur. **Ayarlar** sekmesinden değiştirilebilir.

### Klavye kısayolları

- `Ctrl+N`: bağlantı alanına git
- `F5`: listeyi yenile
- `Ctrl+Q`: uygulamayı kapat

## Ayarlar

- İndirme klasörü
- Aynı anda indirme sayısı (1-5)
- Doğrudan indirmelerde bağlantı/parça sayısı (1-8)
- Varsayılan kalite
- Hız sınırı (KB/s, `0` = sınırsız)
- Proxy (HTTP/HTTPS/SOCKS; boş = doğrudan bağlantı)
- Giriş gerektiren siteler için çerez kaynağı (Brave, Firefox, Chrome, Chromium)
- `cookies.txt` dosyası (tarayıcı çerezleri okunamadığında; dosya seçiliyse
  tarayıcı seçeneği yok sayılır)
- Erişim anahtarı (yeni kurulumlarda otomatik üretilir; kopyalama ve yeniden
  üretme düğmeleri vardır. Aynı anahtar tarayıcı eklentisinin popup'ındaki
  **Güvenlik** alanına yapıştırılır)
- Otomatik devam, geçici hatalarda otomatik yeniden deneme ve deneme sayısı
- Kuyruk geçmişi sınırı (tamamlanmış/hatalı görev sayısı; `0` = sınırsız)
- Masaüstü bildirimleri
- Pencereyi kapatınca sistem tepsisinde çalışmaya devam etme
- Sessiz videoları kabul et (ses akışı olmayan, görüntüsü olan çıktılar;
  varsayılan kapalı)
- yt-dlp güncelleme

Çerez kullanırken tarayıcının kapalı olması gerekir; aksi halde çerez veritabanı
kilitli olabilir. Chrome'un yeni sürümlerinde tarayıcı çerezleri okunamazsa
tarayıcı eklentisiyle dışa aktardığınız Netscape biçimli `cookies.txt` dosyasını
seçebilirsiniz.

### Erişim anahtarı (eşleştirme)

Yerel köprü (`127.0.0.1:8765`) yalnızca bu makineden gelen istekleri kabul
eder. Ek bir koruma olarak **erişim anahtarı** (API token) kullanılır:

1. **Yeni kurulumlarda** ilk açılışta güvenli, rastgele bir anahtar otomatik
   üretilip `config.json` dosyasına kaydedilir. **Ayarlar → Erişim anahtarı**
   alanında görünür; **Kopyala** düğmesiyle panoya alınabilir, **Yeni anahtar
   üret** ile değiştirilebilir.
2. **Eski ayar dosyalarında** anahtar boş veya geçersizse uygulama açılışta
   güvenli rastgele bir anahtar üretip `config.json` dosyasına kaydeder; boş
   token artık API'yi açmaz. **Bu, tokensiz yerel API kullanan eski
   otomasyonlar için bilinçli kırıcı bir değişikliktir:** otomasyonlarınızda
   isteklerinize `X-Abrek-Token` başlığıyla Ayarlar → Erişim anahtarı'ndaki
   değeri ekleyin ve eklentiyi yeni anahtarla eşleştirin. Ayarlar'daki
   **Yeni anahtar üret** düğmesiyle anahtarı istediğiniz zaman
   değiştirebilirsiniz.
3. Tarayıcı eklentisinin popup'ında **Güvenlik** alanına aynı anahtarı
   yapıştırın. Ayrı bir onay kutusu yoktur; anahtar alanı boş bırakılırsa
   eklenti token göndermez. Anahtar uyuşmazsa popup **Eşleştirme gerekli**
   uyarısı verir ve HTTP 403 hatası Güvenlik alanını öne çıkarır.
4. Anahtar zorunludur: yazma işlemleri (`/api/download`, `/api/captures`,
   `DELETE`), özel GET uçları (`/api/tasks`, `/api/tasks/<id>`,
   `/api/captures`, `/api/stats`) ve komut satırından ikinci örnek bağlantı
   kuyruğu `X-Abrek-Token` başlığıyla gönderilir. `GET /api/health` yalnızca
   `token_required` ve `token_ok` durumlarını döndürür; anahtarın kendisini
   asla döndürmez.

Anahtar yalnızca aynı makinedeki yerel köprü ve eklenti arasında
paylaşılmalıdır; hiçbir yerde paylaşılmamalı veya ağ üzerinden gönderilmemelidir.

## Veri yolları

Ayarlar, veri ve durum yolları XDG ortam değişkenlerine uyar; indirme klasörü
`user-dirs.dirs` içindeki `XDG_DOWNLOAD_DIR` ayarından alınır. Parantez içinde
varsayılan değerler gösterilmiştir.

| Amaç | Yol |
| --- | --- |
| Ayarlar | `$XDG_CONFIG_HOME/videoavci/config.json` (`~/.config/...`) |
| Kuyruk | `$XDG_DATA_HOME/videoavci/queue.json` (`~/.local/share/...`) |
| Yakalananlar | `$XDG_DATA_HOME/videoavci/captures.json` (`~/.local/share/...`) |
| Parça dosyaları | `$XDG_DATA_HOME/videoavci/parts/` (`~/.local/share/...`) |
| Günlükler | `$XDG_STATE_HOME/videoavci/logs/app.log` (`~/.local/state/...`) |
| Varsayılan indirmeler | `XDG_DOWNLOAD_DIR/VideoAvci` (`~/İndirilenler/...` veya `~/Downloads/...`) |

## Sorun giderme

### "Yerel köprü başlatılamadı" uyarısı

`8765` portu başka bir uygulama tarafından kullanılıyor olabilir. Şununla
kontrol edin:

```bash
ss -ltnp | grep 8765
```

Portu kullanan uygulamayı kapatıp Abrek Download'daki **Yeniden dene** düğmesine
basın. Uygulama ikinci kez açılmaya çalışılırsa mevcut pencereyi kullanmanız
gerektiğini belirten bir uyarı görürsünüz.

### Firefox "eklenti bozuk göründüğü için yüklenemedi" hatası

Bu hata, imzasız XPI dosyasının `about:addons` → **Dosyadan eklenti yükle**
ile kurulmaya çalışılmasından kaynaklanır. Firefox sürüm/beta kanalları
imzasız eklentileri kalıcı olarak kabul etmez; XPI'nin kendisi bozuk değildir.
Önce **Eklenti → Firefox'u hazır aç** düğmesini deneyin; bu düğme eklentiyi
`about:addons` ekranına uğramadan geçici olarak yükler. Elle yüklemek için:

1. `about:debugging#/runtime/this-firefox` sayfasını açın.
2. **Geçici eklenti yükle** düğmesine basın.
3. `extension/firefox/manifest.json` dosyasını seçin.

Kalıcı kurulum için AMO imzası gerekir; ayrıntılar için
[Firefox](#firefox) bölümüne bakın.

### Eklenti videoyu yakalamıyor

- Uygulamanın açık ve köprü göstergesinin yeşil olduğundan emin olun.
- Eklentinin **Geliştirici modu** ile yüklendiğini kontrol edin.
- Sayfayı yenileyip videoyu tekrar oynatın.
- **Eklenti** sekmesindeki **Bağlantıyı test et** düğmesini kullanın.
- Bazı siteler videoyu DRM (Widevine) ile korur; bu içerikler indirilemez.

### İndirme hatası

Görev kartındaki **Ayrıntı** düğmesi hata mesajını ve yt-dlp günlüğünü gösterir.
Site desteği için `yt-dlp`'yi güncelleyin:

```bash
./guncelle.sh
```

veya **Ayarlar → Bakım → Güncelle**.

### YouTube "This video is not available" hatası

- `yt-dlp`'nin güncel olduğundan emin olun: `./guncelle.sh`
- YouTube'un JS doğrulaması için `deno` kurun:

  ```bash
  sudo pacman -S deno
  ```

- Uygulama YouTube bağlantılarında `--remote-components ejs:github` kullanır;
  ilk denemede GitHub'dan küçük bir çözücü bileşen indirilir. İnternet
  bağlantınızın açık olduğundan emin olun.
- Bazı videolar bölge, yaş veya telif kısıtlaması nedeniyle gerçekten
  kullanılamıyor olabilir. Bu durumda tarayıcıda videoyu açıp erişilebildiğini
  kontrol edin.

### "Permission denied" hatası

Zip dosyası bazı araçlarla çıkarıldığında betiklerin çalıştırma izni
kaybolabilir. Proje klasöründe şunu çalıştırın:

```bash
chmod +x baslat.sh guncelle.sh install.sh firefox-eklenti.sh
```

### Tkinter bulunamadı

Arch/CachyOS:

```bash
sudo pacman -S tk
```

## Proje yapısı

```
Abrek-Download-main/
├── app.py                 # Tkinter ana pencere ve sayfa yönetimi
├── baslat.sh              # Uygulamayı başlatır
├── guncelle.sh            # Bağımlılıkları günceller
├── deps.sh                # Ortak Python modül denetimi, pip ve indirme yardımcıları
├── install.sh             # Tüm bağımlılıkları ve kısayolları kurar
├── firefox-eklenti.sh     # Firefox XPI + kurulum yardımcısı
├── install-gui.sh         # GUI kurulum sihirbazını başlatır (install_gui.py)
├── kurulum.sh             # Kurulum arayüzünü başlatır
├── install_gui.py         # Tkinter kurulum arayüzü
├── installer_strings.py   # Kurulum arayüzü metinleri
├── CHANGELOG.md           # Sürüm notları
├── core/
│   ├── config.py          # Yollar ve ayarlar
│   ├── manager.py         # Kuyruk, görevler, yakalananlar
│   ├── direct.py          # Çok parçalı indirme motoru
│   ├── ytdlp.py           # yt-dlp sarmalayıcısı
│   ├── binaries.py        # ffmpeg/ffprobe bulucu (sistem + gömülü)
│   ├── fallback.py        # ffmpeg yedek indirici (ses + görüntü)
│   ├── sniff.py           # HTML/JS medya bağlantısı tarayıcı (HLS/DASH)
│   ├── probe.py           # Medya başlık/akış denetimi
│   ├── netguard.py        # SSRF / özel ağ adresi koruması
│   ├── stats.py           # Kalıcı indirme istatistikleri
│   ├── server.py          # 127.0.0.1:8765 yerel API
│   ├── models.py          # DownloadTask / Capture
│   └── utils.py           # Yardımcılar ve URL maskeleme
├── extension/
│   ├── chrome/            # Brave / Chrome MV3 eklentisi
│   └── firefox/           # Firefox MV3 eklentisi (yalnızca manifest.json farklı)
├── tools/
│   └── benchmark_adaptive.py  # 1 GiB+ kontrollü hız/bağlantı ölçüm aracı
├── .github/workflows/
│   └── ci.yml             # Python 3.11 / 3.13 / 3.14 test matrisi
├── ui/                    # Arayüz bileşenleri ve sayfalar
├── tests/                 # Birim testleri
└── assets/                # Simgeler
```

## Geliştirme ve testler

Sanal ortam hazır olduktan sonra testleri çalıştırın:

```bash
./.venv/bin/python -m unittest discover -s tests -v
```

Kod değişikliklerinden sonra ayrıca sözdizimi ve betik kontrolleri yapılabilir:

```bash
python3 -m compileall -q app.py core ui tests tools install_gui.py installer_strings.py
bash -n install.sh deps.sh baslat.sh guncelle.sh firefox-eklenti.sh kurulum.sh install-gui.sh
deno check extension/chrome/background.js extension/chrome/content.js extension/chrome/popup.js \
  extension/firefox/background.js extension/firefox/content.js extension/firefox/popup.js
```

### Sürekli tümleştirme (CI)

`.github/workflows/ci.yml` her gönderim ve çekme isteğinde **Python 3.11**,
**Python 3.13** ve **Python 3.14** matrisinde tüm birim testlerini, çerez ve
eklenti sözleşme testlerini, `compileall` denetimini, betiklerde `bash -n`
kontrolünü ve Deno ile eklenti JavaScript sözdizimi denetimini çalıştırır.
Uygulama en az Python 3.11 gerektirir (`yt-dlp` gereksinimi); kurulum betikleri
ve kurulum arayüzü eski sürümlerde anlaşılır bir hata verir.

### Eklenti manifest sözleşmesi

Chrome/Brave ve Firefox paketlerindeki `background.js`, `content.js`,
`popup.html`, `popup.js`, `popup.css` ve simge dosyaları birebir aynıdır; bunu
`tests/test_extension.py` bayt düzeyinde doğrular. `manifest.json` içindeki
farklar bilinçli olarak sınırlıdır:

- Chrome: `"background": {"service_worker": "background.js"}` ve
  `"minimum_chrome_version": "102"`.
- Firefox: `"background": {"scripts": ["background.js"]}` ve
  `"browser_specific_settings": {"gecko": {"id": "videoavci@local",
  "strict_min_version": "115.0"}}`.

Bu iki anahtar dışındaki tüm manifest alanları ortak ve aynı olmalıdır; test
farklılık listesini kesin olarak sabitler.

### Sistem tepsisi yedekleri

Tepsi başlatma önce Gio tabanlı yerel StatusNotifierItem köprüsünü dener;
başarısız olursa `pystray` arka uçlarına (`appindicator`/varsayılan, ardından
menülü `gtk`, en son menüsüz `xorg`) düşer. Birim testleri bu sırayı,
`PYSTRAY_BACKEND`/`GDK_BACKEND` ortam değişkenlerinin geri yüklenmesini,
`DISPLAY` yokken X11 arka uçlarının denenmemesini ve menü sunamayan `xorg`
tepisinde "kapatınca tepsiye gizle" davranışının güvenli kapatmaya dönmesini
kapsar. GNOME, XFCE ve saf X11 masaüstlerinde canlı tepsi tıklama testi bu
geliştirme ortamında yapılmamıştır; bu ortamlar için doğrulama birim testleri
ve KDE Plasma/Wayland üzerindeki canlı SNI testiyle sınırlıdır.

### Adaptif motor ölçümü

`tools/benchmark_adaptive.py` sentetik bir dosyayı HTTP Range ile sunan yerel
bir sunucu başlatır, gecikme ve bağlantı başına hız sınırı uygular ve gerçek
`DirectDownloader` ile indirir:

```bash
.venv/bin/python tools/benchmark_adaptive.py --size-mib 1024 \
  --connections 1,2,4,8 --cap-mbps 800 --latency-ms 0
.venv/bin/python tools/benchmark_adaptive.py --size-mib 1024 \
  --connections 1,4,8 --cap-mbps 800 --latency-ms 600
```

1 GiB dosyada ölçülen değerler (bağlantı başına 800 Mbit/s sınır):

| Gecikme | 1 bağlantı | 4 bağlantı | 8 bağlantı |
| --- | --- | --- | --- |
| 0 ms | ~800 Mbit/s | ~2870 Mbit/s | ~5100 Mbit/s |
| 600 ms | ~719 Mbit/s | ~2050 Mbit/s | ~3000 Mbit/s |

Ölçüm, bağlantı sayısının hem düşük hem yüksek gecikmede ölçeklendiğini
gösterdi; bu nedenle `adaptive_connection_count` eşikleri (dosya başına ~1 MiB,
yüksek gecikme >= 0,5 sn, düşük hız < 256 KiB/s) korundu. Buna karşılık
ölçüm, okuma parça boyutunun yanıt boyunca 128 KiB'de takıldığını ortaya
çıkardı; `_iter_content` artık ham akışı her okumada güncel hızla yeniden
hesaplanan 128/256/512 KiB parçalarla okuyor (testte ve ölçümde 128 → 512 KiB
geçişi doğrulandı). Sonuçlar yerel loopback ortamına aittir; gerçek internet
koşullarında sunucu tarafı hız sınırları farklılık gösterebilir.

## Yasal not

Abrek Download yalnızca indirme hakkınız olan içerikler için kullanılmalıdır.
Telif hakkıyla korunan içerikleri izinsiz indirmek yasal sorunlara yol
açabilir. DRM korumalı yayınlar (Netflix, Disney+, vb.) desteklenmez.
