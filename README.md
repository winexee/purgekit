# PurgeKit

> **TR:** Hızlı, güvenli ve modern Linux sistem temizleyici — BleachBit'in güvenli alternatifi, Wise Disk Cleaner sadeliğinde tek pencereli GTK 4 / Libadwaita deneyimi.  
> **EN:** Fast, safe, and modern Linux system cleaner — a secure alternative to BleachBit with Wise Disk Cleaner-level clarity in a single GTK 4 / Libadwaita window.

Repo: [https://github.com/winexee/purgekit](https://github.com/winexee/purgekit)

---

## Özellikler / Features (v1.0.0)

- **Tek Uygulama, Güvenli Yetkilendirme (Single App + Fail-Closed `pkexec`):**
  - Menüde yalnızca tek bir `PurgeKit` girişi vardır; GTK arayüzü **her zaman normal kullanıcıyla** açılır (`root` olarak çalışmayı reddeder).
  - Kilitli sistem öğeleri seçilip **Temizle**ye basıldığında yalnızca tek seferlik şifre soran, dışarıdan yol kabul etmeyen (allowlist) `purgekit-helper` üzerinden temizlenir.
- **Sıfır Dış Bağımlılıklı Rust Çekirdek (`purgekit-core` + `purgekit-helper`):**
  - Sembolik link (`symlink`) takibi kapalı, `..` (path traversal) ve kritik sistem dizinlerine karşı korumalı dosya motoru.
  - `/proc` üzerinden açık tarayıcı/uygulama algılama (veri bozulmasını önler).
  - Önce güvenli **Tara (dry-run)**, ardından kullanıcı onaylı temizlik ve **Sonuç Özeti** penceresi.
- **Geniş Temizlik Kataloğu:**
  - **Ortak Temizlik:** Firefox / Chromium / Chrome / Brave / Edge önbellekleri (`Güvenli`), tarayıcı oturum & çerezleri (varsayılan kapalı, `Dikkat`), küçük resimler (`normal`/`large`/`x-large`/`fail`), Flatpak uygulama önbellekleri (`~/.var/app/*/cache`), yazı tipi/shader önbellekleri, kırık `.desktop` kısayolları & boş `~/.cache` dizinleri, Çöp Kutusu.
  - **Sistem ve Paketler (Yönetici):** `apt` & `pacman` önbelleği, `journald` (7 günden eski günlükler), kullanılmayan Flatpak runtime'ları (`flatpak uninstall --unused`), devre dışı Snap revizyonları (`snap remove --revision`), 24 saatten eski `/tmp` & `/var/tmp` dosyaları, Snap/PackageKit artıkları.
  - **Geliştirici Önbellekleri:** `cargo`, `pip`, `npm`, `yarn` / `pnpm`.
- **Büyük Dosyalar / Disk Analizörü:**
  - `$HOME` içinde sembolik linkleri takip etmeden 50 MB / 100 MB / 250 MB / 500 MB+ büyük dosyaları ve en çok yer kaplayan klasörleri listeler; **Klasörde Aç** ve **Çöp Kutusuna Taşı** eylemleri sunar.
- **Güvenli Silme Modu:**
  - Kullanıcı öğeleri için varsayılan **Çöp Kutusuna Taşı (geri alınabilir)** veya **Kalıcı Sil** seçimi.
- **Modern & Uyumlu Arayüz:**
  - GTK 4.8.3 / Libadwaita 1.2.2 uyumlu (Ubuntu 24.04+, Debian 12/13, Pardus 23).
  - Açık/koyu tema, TR/EN dil geçişi, **Önerilenleri Seç / Tümünü Seç** kısayolları, SVG uygulama ikonu ve **Hakkında** penceresi.

---

## Kurulum / Installation (.deb)

```bash
# GitHub Releases veya Actions çıktısından .deb paketini indirin / Download .deb
sudo apt install ./purgekit_1.0.0_amd64.deb

# Normal kullanıcı olarak başlatın / Launch as normal user
purgekit
```

## Geliştirme ve Derleme / Development & Build

```bash
# 1. Rust birim testleri / Run Rust unit tests
cargo test --workspace

# 2. Release ikililerini derle / Build release binaries
cargo build --release --workspace

# 3. Python GTK4 arayüz sözdizimi kontrolü / Syntax check
python3 -m py_compile gui/purgekit_gui.py gui/purgekit_app/*.py

# 4. Yerel .deb paketi üret / Build local .deb package
./scripts/build-deb.sh

# 5. Normal kullanıcı olarak çalıştır / Run locally
python3 gui/purgekit_gui.py
```

## Lisans / License

GPL-3.0-or-later
