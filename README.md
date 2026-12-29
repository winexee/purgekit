# PurgeKit

> **TR:** Hızlı, güvenli ve modern Linux sistem temizleyici — tek pencereli GTK 4 / Libadwaita arayüzü ve sıfır dış bağımlılıklı Rust çekirdeğiyle.  
> **EN:** Fast, safe, and modern Linux system cleaner — built with a single GTK 4 / Libadwaita window and a zero-dependency Rust core.

- **Repo:** https://github.com/winexee/purgekit
- **İndirilebilir Sürümler / Releases:** https://github.com/winexee/purgekit/releases
- **Güvenlik Politikası / Security:** [SECURITY.md](SECURITY.md) | **Değişiklik Günlüğü / Changelog:** [CHANGELOG.md](CHANGELOG.md)

---

## Desteklenen Dağıtımlar & Kurulum / Supported Distros & Installation (v1.0.3)

Hazır `.deb` paketleri ve `SHA256SUMS.txt` doğrulama dosyası [GitHub Releases](https://github.com/winexee/purgekit/releases) sayfasında yayınlanır:

| Dağıtım / Distribution | Paket Adı / Package | Kurulum Komutu / Install Command |
| :--- | :--- | :--- |
| **Ubuntu 24.04 LTS+** | `purgekit_1.0.3-ubuntu_amd64.deb` | `sudo apt install ./purgekit_1.0.3-ubuntu_amd64.deb` |
| **Debian 12 (Bookworm)** | `purgekit_1.0.3-debian12_amd64.deb` | `sudo apt install ./purgekit_1.0.3-debian12_amd64.deb` |
| **Debian 13 (Trixie)** | `purgekit_1.0.3-debian13_amd64.deb` | `sudo apt install ./purgekit_1.0.3-debian13_amd64.deb` |
| **Pardus 23** | `purgekit_1.0.3-pardus_amd64.deb` | `sudo apt install ./purgekit_1.0.3-pardus_amd64.deb` |

Kurulumdan sonra uygulamayı normal kullanıcı olarak başlatın:

```bash
purgekit
```

---

## Özellikler / Features

- **Tek Uygulama & Fail-Closed `pkexec` Yardımcı:**
  - Menüde yalnızca tek `PurgeKit` girişi bulunur; arayüz her zaman normal kullanıcıyla açılır (`root` olarak çalışmayı reddeder).
  - Sistem geneli temizlik ve salt-okunur S.M.A.R.T. okumaları yalnızca onayınızla fail-closed `purgekit-helper` üzerinden yapılır.
- **Sertleştirilmiş Rust Çekirdeği (`purgekit-core` + `purgekit-helper`):**
  - `O_NOFOLLOW` + `(st_dev, st_ino)` TOCTOU doğrulaması, sembolik link takibini engelleme, hardlink (`st_nlink > 1`) ve mount sınırı (`st_dev`) korumaları, kritik sistem dizinleri koruması, `/proc` üzerinden açık uygulama algılama.
- **Temizlik Kategorileri:**
  - **Ortak Temizlik:** Firefox / Chrome / Chromium / Brave / Edge önbellekleri (`Güvenli`), tarayıcı oturum/çerezleri (varsayılan kapalı, `Dikkat`), küçük resimler (`normal`/`large`/`x-large`/`fail`), Flatpak uygulama önbellekleri, yazı tipi/shader önbellekleri, kırık `.desktop` kısayolları & boş `~/.cache` dizinleri.
  - **Sistem ve Paketler (Yönetici):** `apt` & `pacman` önbellekleri, `journald` (7 günden eski günlükler), kullanılmayan Flatpak runtime'ları, devre dışı Snap revizyonları, 24 saatten eski `/tmp` & `/var/tmp` dosyaları, Snap/PackageKit artıkları.
  - **Geliştirici Önbellekleri:** `cargo`, `pip`, `npm`, `yarn`, `pnpm`.
- **Çöp Kutusu Yöneticisi (FreeDesktop Trash):**
  - Çöp kutusundaki öğeleri listeleme, isim çakışmasını güvenle çözerek tekli/çoklu geri yükleme, bozuk `.trashinfo` kayıtlarını güvenle yönetme, seçilenleri kalıcı silme ve onaylı çöp boşaltma.
- **İptal Edilebilir Büyük Dosya Analizörü:**
  - `$HOME` içinde gerçek zamanlı tarama ilerlemesi, iptal butonu, hardlink çift sayımını önleme, erişilemeyen dosya sayımı, tür filtresi, boyut/tarih sıralaması, ad arama, çoklu seçim ve Çöp Kutusuna taşıma.
- **Disk Sağlığı (S.M.A.R.T.) & Yerel Geçmiş:**
  - Normal kullanıcıyla `lsblk` disk listesi, `pkexec purgekit-helper disk-health <device>` ile sıcaklık, NVMe kalan ömür/yedek blok, SATA yeniden atanan/bekleyen sektörler ve önceki ölçümlerle yerel karşılaştırma (kesin arıza tahmini değildir).
- **Bakım Merkezi & Sıkı Dağıtım Eşleşmeli Güncelleyici:**
  - Genel Bakış'ta renkli Ev Dizini Kullanımı çubuğu, son tarama/temizlik özeti ve yerel JSON geçmiş dışa aktarma (telemetri yok).
  - Hakkında sayfasında sürüm notları, manuel GitHub Releases kontrolü, `/etc/os-release` ile birebir dağıtım eşleşmeli ve SHA-256 doğrulamalı `.deb` güncelleyici.
- **GTK 4.8.3 / Libadwaita 1.2.2 Uyumlu Arayüz:**
  - Sabit yan yana sol menü, açık/koyu tema ve tam TR/EN dil desteği.

---

## Geliştirme ve Doğrulama / Development & Verification

```bash
# Rust lint & birim testleri
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace

# Release derleme
cargo build --release --workspace

# Python sözdizimi & güvenlik testleri
python3 -m py_compile gui/purgekit_gui.py gui/purgekit_app/*.py tests/test_purgekit_python.py
python3 -m unittest discover -s tests -v

# Yerel .deb paketi üret
./scripts/build-deb.sh
```

## Lisans / License

GPL-3.0-or-later
