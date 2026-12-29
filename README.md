# PurgeKit

> **TR:** Hızlı, güvenli ve modern Linux sistem temizleyici — BleachBit'in güvenli alternatifi, Wise Disk Cleaner sadeliğinde tek pencereli GTK 4 / Libadwaita deneyimi.  
> **EN:** Fast, safe, and modern Linux system cleaner — a secure alternative to BleachBit with Wise Disk Cleaner-level clarity in a single GTK 4 / Libadwaita window.

- **Repo:** https://github.com/winexee/purgekit
- **İndirilebilir Sürümler / Releases:** https://github.com/winexee/purgekit/releases

---

## İndirilebilir Paketler / Downloadable Releases (v1.0.1)

Tüm hazır `.deb` paketleri ve `SHA256SUMS.txt` doğrulama dosyası [GitHub Releases](https://github.com/winexee/purgekit/releases) sayfasında yayınlanır:

| Dağıtım / Distribution | Paket Adı / Package | Kurulum Komutu / Install Command |
| :--- | :--- | :--- |
| **Ubuntu 24.04 LTS / 24.10+** | `purgekit_1.0.1-ubuntu_amd64.deb` | `sudo apt install ./purgekit_1.0.1-ubuntu_amd64.deb` |
| **Pardus 23** | `purgekit_1.0.1-pardus_amd64.deb` | `sudo apt install ./purgekit_1.0.1-pardus_amd64.deb` |
| **Debian 12 (Bookworm)** | `purgekit_1.0.1-debian12_amd64.deb` | `sudo apt install ./purgekit_1.0.1-debian12_amd64.deb` |
| **Debian 13 (Trixie)** | `purgekit_1.0.1-debian13_amd64.deb` | `sudo apt install ./purgekit_1.0.1-debian13_amd64.deb` |

Kurulumdan sonra uygulamayı normal kullanıcı olarak başlatın:

```bash
purgekit
```

---

## Özellikler / Features (v1.0.1)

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
- **Disk Sağlığı (S.M.A.R.T.):**
  - Fiziksel diskleri normal kullanıcıyla `lsblk` üzerinden listeler; `purgekit-helper disk-health <device>` (yalnızca `/dev/sdX` ve `/dev/nvmeXnY` izinli) ile sıcaklık, kalan NVMe ömrü, çalışma saati, yedek blok ve SATA sektör sağlığını gösterir.
- **Güvenli Silme Modu:**
  - Kullanıcı öğeleri için varsayılan **Çöp Kutusuna Taşı (FreeDesktop `.trashinfo` ile geri alınabilir)** veya **Kalıcı Sil** seçimi.
- **Modern Sol Menülü Arayüz & Güvenli Güncelleyici:**
  - GTK 4.8.3 / Libadwaita 1.2.2 uyumlu `Adw.Leaflet` sol menü (Genel Bakış, Temizlik kategorileri, Büyük Dosyalar, Disk Sağlığı, Hakkında), renkli **Ev Dizini Kullanımı** çubuğu, açık/koyu tema ve TR/EN dil desteği.
  - **Hakkında** sayfasında sürüm notları, manuel GitHub Releases güncelleme kontrolü ve **SHA-256 doğrulamalı** `.deb` kurulum akışı.

---

## Geliştirme ve Derleme / Development & Build

```bash
# 1. Clippy ve Rust birim testleri / Clippy & Rust unit tests
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace

# 2. Release ikililerini derle / Build release binaries
cargo build --release --workspace

# 3. Python GTK4 arayüz sözdizimi kontrolü / Syntax check
python3 -m py_compile gui/purgekit_gui.py gui/purgekit_app/*.py

# 4. Yerel .deb paketi üret / Build local .deb package
./scripts/build-deb.sh
# İsteğe bağlı dağıtım etiketi ile / With optional distro tag:
DISTRO_TAG=ubuntu ./scripts/build-deb.sh

# 5. Normal kullanıcı olarak çalıştır / Run locally
python3 gui/purgekit_gui.py
```

## Lisans / License

GPL-3.0-or-later
